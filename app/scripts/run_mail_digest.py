"""FPG 公告寄信：把 Notion 裡還沒寄過的案件（含解壓附件）寄成信。

用法:
  python -m app.scripts.run_mail_digest                       # 寄出未寄案件並標記
  python -m app.scripts.run_mail_digest --dry-run --out DIR   # 只組信，不寄、不改 Notion
  python -m app.scripts.run_mail_digest --date 2026/11/27     # 指定公告日重寄（含已寄過）

GitHub Actions 的紀錄是公開的：這裡不可印出信箱地址、信件內容或下載網址。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import smtplib
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiohttp

from app.core.config import settings
from app.services import notion_mail_source as source
from app.services.mail_digest import MailCase, build_message, pack, render, sort_cases
from app.services.notion_archive_service import NotionArchiveService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
)
logger = logging.getLogger(__name__)

TAIPEI = timezone(timedelta(hours=8))
SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465


def parse_day(raw: str) -> str:
    """YYYY/MM/DD 或 YYYY-MM-DD → YYYY-MM-DD。"""
    return datetime.strptime(raw.strip().replace("/", "-"), "%Y-%m-%d").date().isoformat()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FPG 公告案件寄信")
    parser.add_argument("--date", help="寄指定公告日的全部案件（含已寄過）")
    parser.add_argument("--since", help="啟用日；覆寫 MAIL_START_DATE")
    parser.add_argument("--dry-run", action="store_true", help="只組信，不寄、不改 Notion")
    parser.add_argument("--no-mark", action="store_true", help="寄出但不標記寄信時間")
    parser.add_argument("--out", help="--dry-run 時保留信件預覽與附件的資料夾")
    return parser.parse_args(argv)


def send_message(message, *, sender: str, password: str) -> None:
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=120) as smtp:
        smtp.login(sender, password)
        refused = smtp.send_message(message)
    if refused:
        logger.warning("有 %s 個收件人被拒收", len(refused))


async def prepare_cases(pages: list[dict], folder: Path) -> tuple[list[MailCase], int]:
    """下載附件；附件不完整的案件整案略過（下次再試）。回傳 (案件, 略過數)。"""
    cases: list[MailCase] = []
    skipped = 0
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=180)
    ) as session:
        for index, page in enumerate(pages):
            case = source.to_mail_case(page)
            try:
                case.files = await source.collect_attachments(
                    session, page, folder / f"{index:03d}"
                )
            except source.AttachmentError as exc:
                logger.error("[附件不完整，本次不寄] %s：%s", case.case_no, exc)
                skipped += 1
                continue
            if not case.files:
                case.note = "無附件"
            cases.append(case)
    return sort_cases(cases), skipped


async def run_mail_digest(args: argparse.Namespace, folder: Path) -> int:
    sender = (settings.GMAIL_ADDRESS or "").strip()
    password = (settings.GMAIL_APP_PASSWORD or "").replace(" ", "")
    recipient = (settings.MAIL_TO or "").strip()
    since = (args.since or settings.MAIL_START_DATE or "").strip()

    if not args.dry_run and not (sender and password and recipient):
        logger.error("請設定 GMAIL_ADDRESS / GMAIL_APP_PASSWORD / MAIL_TO")
        return 2
    if not args.date and not since:
        logger.error("請設定 MAIL_START_DATE（或用 --since / --date）")
        return 2
    try:
        day = parse_day(args.date) if args.date else ""
        since = parse_day(since) if since else ""
    except ValueError:
        logger.error("日期格式需為 YYYY-MM-DD 或 YYYY/MM/DD")
        return 2

    mark = not (args.dry_run or args.no_mark)
    async with NotionArchiveService() as notion:
        if mark:
            await notion.ensure_schema()
        if day:
            query = source.announce_date_filter(day)
        else:
            exists = await source.has_sent_property(notion)
            if not exists and not args.dry_run:
                if not mark:
                    await notion.ensure_schema()
                exists = True
            query = source.unsent_filter(since, has_sent_property=exists)
        pages = await source.query_pages(notion, query)
        if not pages:
            logger.info("沒有要寄的案件")
            return 0

        cases, skipped = await prepare_cases(pages, folder)
        groups = pack(cases)
        sent_at = datetime.now(TAIPEI)
        for index, group in enumerate(groups, 1):
            message = build_message(
                cases,
                group,
                index=index,
                total=len(groups),
                sender=sender or "preview@example.invalid",
                recipient=recipient or "preview@example.invalid",
                sent_at=sent_at,
            )
            logger.info(
                "第 %s/%s 封：%s 案、%s 個附件、%.2f MB",
                index,
                len(groups),
                len(group),
                sum(len(c.files) for c in group),
                len(message.as_bytes()) / 1024 / 1024,
            )
            if args.dry_run:
                body_html, _ = render(cases, group, index, len(groups))
                (folder / f"preview_{index}.html").write_text(
                    '<meta charset="utf-8">' + body_html, encoding="utf-8"
                )
                (folder / f"preview_{index}.eml").write_bytes(message.as_bytes())
                continue
            try:
                send_message(message, sender=sender, password=password)
            except (smtplib.SMTPException, OSError) as exc:
                # 例外訊息可能含信箱地址，只記類型與代碼
                logger.error(
                    "寄信失敗：%s code=%s",
                    type(exc).__name__,
                    getattr(exc, "smtp_code", "-"),
                )
                return 1
            logger.info("第 %s 封已交給 Gmail", index)
            if mark:
                # 寄一封標一封：中途失敗時，已寄出的不會重寄
                for case in group:
                    await source.mark_sent(notion, case.page_id, sent_at)

    if skipped:
        logger.error("%s 案因附件不完整沒有寄出", skipped)
        return 1
    return 0


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if args.dry_run and args.out:
        folder = Path(args.out)
        folder.mkdir(parents=True, exist_ok=True)
        raise SystemExit(asyncio.run(run_mail_digest(args, folder)))
    with tempfile.TemporaryDirectory(prefix="fpg_mail_") as tmp:
        raise SystemExit(asyncio.run(run_mail_digest(args, Path(tmp))))


if __name__ == "__main__":
    main(sys.argv[1:])
