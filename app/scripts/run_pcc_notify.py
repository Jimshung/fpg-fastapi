"""本機 Chrome 把缺案補進 Notion 後：寄 PCC 公告信，並產生一則 Telegram 摘要。

用法: python -m app.scripts.run_pcc_notify --checked 95 --digest-file telegram_digest.txt

新案 = Notion 裡還沒寄過公告信的 PCC 案件；寄出後會標記，之後不重複。
GitHub Actions 的紀錄是公開的：這裡不可印出案件內容。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from app.core.config import settings
from app.scripts import run_mail_digest as mail
from app.services import notion_mail_source as source
from app.services.bid_pending import pcc_keywords
from app.services.pcc_mail_digest import (
    PccMailCase,
    clip_name,
    sort_pcc_cases,
    split_when,
)
from app.services.pcc_notion_archive_service import PccNotionArchiveService
from app.utils.public_log import setup_logging

setup_logging()
logger = logging.getLogger(__name__)

LIST_LIMIT = 15


def build_text(
    cases: list[PccMailCase], *, checked: int, keywords: tuple[str, ...], mail_ok: bool
) -> str:
    head = f"✅ PCC Chrome 補抓完成：查 {checked} 件，"
    if not cases:
        return head + "沒有新案"
    lines = [head + f"新案 {len(cases)} 件"]
    # 命中關鍵字的排前面，其餘依截止日
    ordered = sorted(
        sort_pcc_cases(cases),
        key=lambda c: not any(k in c.name for k in keywords),
    )
    for case in ordered[:LIST_LIMIT]:
        day, time = split_when(case.deadline)
        when = f"{day[5:7]}/{day[8:10]} {time}".strip() if day else "未列"
        star = "⭐ " if any(k in case.name for k in keywords) else "・"
        lines.append(f"{star}{when} 截止｜{case.org_name}｜{clip_name(case.name)}")
    if len(cases) > LIST_LIMIT:
        lines.append(f"…另有 {len(cases) - LIST_LIMIT} 件，詳見公告信")
    lines.append("公告信已寄出" if mail_ok else "⚠️ 公告信沒有寄成功，下次會再試")
    return "\n".join(lines)


async def unsent_cases(since: str) -> list[PccMailCase]:
    async with PccNotionArchiveService() as notion:
        query = source.unsent_filter(
            since,
            has_sent_property=await source.has_sent_property(notion),
            date_property="公告日期",
        )
        pages = await source.query_pages(notion, query)
    return [source.to_pcc_mail_case(page) for page in pages]


async def run(args: argparse.Namespace) -> int:
    since = (settings.PCC_MAIL_START_DATE or "").strip()
    if not since:
        logger.error("請設定 PCC_MAIL_START_DATE")
        return 2
    since = mail.parse_day(since)
    cases = await unsent_cases(since)
    code = 0
    if cases:
        code = await mail.run_mail_digest(
            mail.parse_args(["--source", "pcc"]), Path(".")
        )
    text = build_text(
        cases,
        checked=args.checked,
        keywords=pcc_keywords(
            os.environ.get("BID_CATEGORIES", ""), os.environ.get("PCC_KEYWORDS", "")
        ),
        mail_ok=code == 0,
    )
    Path(args.digest_file).write_text(text, encoding="utf-8")
    logger.info("新案 %s 件，寄信結束碼 %s", len(cases), code)
    return code


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="PCC 補抓後通知")
    parser.add_argument("--checked", type=int, required=True, help="這次查了幾件")
    parser.add_argument("--digest-file", default="telegram_digest.txt")
    raise SystemExit(asyncio.run(run(parser.parse_args(argv))))


if __name__ == "__main__":
    main(sys.argv[1:])
