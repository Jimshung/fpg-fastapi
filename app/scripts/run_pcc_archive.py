"""政府財物變賣 HTTP 擷取 → Notion 歸檔。

用法（日常＝公告日節奏，對齊台塑）:
  python -m app.scripts.run_pcc_archive
  python -m app.scripts.run_pcc_archive --date 2026/07/22
  python -m app.scripts.run_pcc_archive --start 2026/07/22 --end 2026/07/29
  python -m app.scripts.run_pcc_archive --days 3

低頻探測＋自動補洞（排程用）:
  python -m app.scripts.run_pcc_archive --catch-up
  # 每次回看 CATCH_UP_MAX_DAYS 天，只擷取尚未成功歸檔、或公告日已更新（更正公告）的案件

PCC 連不上或封鎖時，公告日模式會改用 openfun 備援（只新增、不覆蓋；資料可能有缺）。

歷史回填（依截止投標）:
  python -m app.scripts.run_pcc_archive --deadline-from 2026/07/29
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from app.core.config import settings
from app.services.bid_pending import pcc_keywords
from app.services.pcc_http_client import (
    DEFAULT_DEADLINE_END,
    PccHttpClient,
    PccUnreachableError,
    PccWafBlockedError,
)
from app.services.pcc_notion_archive_service import PccNotionArchiveService
from app.services.pcc_openfun_client import OpenfunError, PccOpenfunClient
from app.utils.public_log import Public, setup_logging
from app.utils.telegram_digest import (
    DEFAULT_DIGEST_PATH,
    build_pcc_digest,
    clip,
    write_digest,
)

setup_logging()
logger = logging.getLogger(__name__)

# PCC 擋程式時，真人瀏覽器（Chrome）仍查得到；Telegram 失敗訊息帶這行，提醒補件做法
CHROME_BACKUP_HINT = (
    "👉 補件：Claude 桌面版平日早上會跑「PCC 用 Chrome 抓案件補 Notion」；"
    "要馬上補就到該排程按 Run now（Chrome 要開著且已連上擴充功能）"
)


def mark_quiet() -> None:
    """PCC 抓不到（連不上或被擋）且備援沒補到：告訴 workflow 不重跑、不發通知。

    這種狀況由本機 Chrome 排程接手；到中午都沒人抓到，看門狗會提醒。
    """
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("quiet=true\n")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PCC 財物變賣 → Notion 歸檔")
    parser.add_argument(
        "--date",
        help="單一公告日 YYYY/MM/DD（預設今天；與 --deadline-from 互斥）",
    )
    parser.add_argument("--start", help="公告日起日 YYYY/MM/DD")
    parser.add_argument("--end", help="公告日迄日 YYYY/MM/DD")
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="未指定起迄時，公告日往回 N 天（含今天；例 --days 3）",
    )
    parser.add_argument(
        "--deadline-from",
        help="改依截止投標回填：起日 YYYY/MM/DD（迄日見 --deadline-to）",
    )
    parser.add_argument(
        "--deadline-to",
        help="截止投標迄日 YYYY/MM/DD（預設 2027/12/31）",
    )
    parser.add_argument(
        "--catch-up",
        action="store_true",
        help="回看近 14 天，只擷取尚未成功歸檔的案件（與日期參數互斥）",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="最多處理幾案（0=全部）",
    )
    parser.add_argument(
        "--skip-notion-view",
        action="store_true",
        help="略過調整桌面／月 view",
    )
    parser.add_argument(
        "--digest-file",
        default=str(DEFAULT_DIGEST_PATH),
        help="Telegram 速覽輸出路徑（預設 telegram_digest.txt）",
    )
    return parser.parse_args(argv)


def parse_slash_date(raw: str) -> date:
    return datetime.strptime(raw, "%Y/%m/%d").date()


def resolve_announce_range(args: argparse.Namespace) -> tuple[date, date]:
    if args.date:
        d = parse_slash_date(args.date)
        return d, d
    if args.start or args.end:
        start = parse_slash_date(args.start or args.end)
        end = parse_slash_date(args.end or args.start)
        if end < start:
            start, end = end, start
        return start, end
    today = date.today()
    if args.days is not None:
        n = max(args.days, 0)
        return today - timedelta(days=n), today
    return today, today


def resolve_catch_up_range(
    latest: date | None, today: date, *, max_days: int = 14
) -> tuple[date, date]:
    """補洞區間：固定回看 max_days 天到今天；資料庫是空的就只看今天。

    不能從 Notion 最新公告日開始：備援來源或手動補件會先寫入較新的案件，
    PCC 恢復後，之前缺的就永遠不會補到。
    """
    if latest is None:
        return today, today
    return today - timedelta(days=max_days), today


def resolve_fallback_start(start: date, latest: date | None) -> date:
    """備援區間起點：openfun 單日清單約 4MB，只從最新公告日前幾天看起。"""
    if latest is None:
        return start
    return max(start, latest - timedelta(days=FALLBACK_OVERLAP_DAYS))


def select_unarchived(bases: list, archived: dict[str, str]) -> list:
    """只留尚未成功歸檔、或公告日比 Notion 新（更正公告）的案件。"""
    return [
        b
        for b in bases
        if b.pk not in archived or (b.announce_date or "") > archived[b.pk]
    ]


def resolve_deadline_range(args: argparse.Namespace) -> tuple[date, date]:
    start = parse_slash_date(args.deadline_from)
    end = (
        parse_slash_date(args.deadline_to)
        if args.deadline_to
        else DEFAULT_DEADLINE_END
    )
    if end < start:
        start, end = end, start
    return start, end


def _emit_digest(
    *,
    path: Path,
    range_label: str,
    records,
    ok: int,
    err: int,
    elapsed_s: float,
    notes: list[str] | None = None,
) -> None:
    text = build_pcc_digest(
        range_label=range_label,
        records=records,
        ok=ok,
        err=err,
        elapsed_s=elapsed_s,
        notes=notes or (),
        keywords=pcc_keywords(
            os.environ.get("BID_CATEGORIES", ""), os.environ.get("PCC_KEYWORDS", "")
        ),
    )
    write_digest(text, path)
    logger.info("已寫入 Telegram digest → %s（%s 字）", path, len(text))

# 遭 WAF 封鎖時的結束碼（workflow 據此不再立刻重跑，等下一個排程時段）
WAF_EXIT_CODE = 3
# --catch-up 最多回推天數
CATCH_UP_MAX_DAYS = 14
# 備援：往最新公告日前多看幾天；往前多久的 Notion 案件算「已存在」；區間上限
FALLBACK_OVERLAP_DAYS = 3
FALLBACK_KNOWN_DAYS = 90
FALLBACK_MAX_DAYS = 14


async def collect_fallback(
    notion, start: date, end: date, reason: str, *, limit: int = 0
) -> tuple[list, list[str]]:
    """從 openfun 取 Notion 還沒有的案件；回傳 (紀錄, Telegram 註記)。

    只新增、不覆蓋：openfun 的更正公告欄位不全，已歸檔的案件留給 PCC 恢復後更新。
    有新案但明細全部拿不到時視為備援失敗。
    """
    known = await notion.archived_dates_since(
        start - timedelta(days=FALLBACK_KNOWN_DAYS)
    )
    async with PccOpenfunClient() as openfun:
        listed = await openfun.list_cases(start, end)
        todo = [c for c in listed if c.pk not in known]
        corrected = [c for c in listed if c.announce_date > known.get(c.pk, "9999")]
        if limit > 0:
            todo = todo[:limit]
        logger.info("openfun 備援：%s 筆，待補 %s 筆", len(listed), len(todo))
        result = await openfun.fetch_cases(todo)
    if todo and not result.records:
        raise OpenfunError(f"{len(todo)} 筆新案的明細都拿不到")

    notes = [
        "⚠️ PCC 連不上，改用 openfun 備援資料，可能有缺案",
        f"原因：{clip(reason, 80)}",
        "PCC 恢復後會自動補齊近 14 天",
        CHROME_BACKUP_HINT,
    ]
    for title, cases in (
        ("有新案但拿不到明細，請自行查看", result.unresolved),
        ("已歸檔案件有更正公告，Notion 尚未更新", corrected),
    ):
        if cases:
            notes.append(f"❗ {title}：")
            notes.extend(
                f"・{c.case_no or c.pk}｜{clip(c.assets_name, 22)}\n{c.source_url}"
                for c in cases[:5]
            )
            if len(cases) > 5:
                rest = "、".join(c.case_no or c.pk for c in cases[5:])
                notes.append(clip(f"…另有 {len(cases) - 5} 筆：{rest}", 300))
            logger.warning("%s：%s", title, [c.pk for c in cases])
    return result.records, notes


async def run_pcc_archive(args: argparse.Namespace) -> int:
    use_deadline = bool(args.deadline_from)
    if use_deadline and (args.date or args.start or args.end or args.days is not None):
        logger.error("請勿同時指定公告日參數與 --deadline-from")
        return 2
    if args.catch_up and (
        use_deadline or args.date or args.start or args.end or args.days is not None
    ):
        logger.error("--catch-up 不可與日期參數同時使用")
        return 2
    if not settings.NOTION_TOKEN or not settings.PCC_NOTION_DATABASE_ID:
        logger.error("請先設定 NOTION_TOKEN / PCC_NOTION_DATABASE_ID")
        return 2

    latest: date | None = None
    if args.catch_up:
        async with PccNotionArchiveService() as notion:
            latest = await notion.latest_announce_date()
        start, end = resolve_catch_up_range(
            latest, date.today(), max_days=CATCH_UP_MAX_DAYS
        )
        mode_label = "補洞（公告日）"
        logger.info("Notion 最新公告日：%s", latest)
    elif use_deadline:
        start, end = resolve_deadline_range(args)
        mode_label = "截止投標"
    else:
        start, end = resolve_announce_range(args)
        mode_label = "公告日"

    range_label = (
        start.isoformat()
        if start == end
        else f"{start.isoformat()}~{end.isoformat()}"
    )
    digest_path = Path(args.digest_file)
    started = datetime.now()
    logger.info("開始 PCC 歸檔（%s %s ~ %s）", mode_label, start, end)

    records = []
    pages: list = []
    notes: list[str] = []
    bases: list = []
    fallback_used = False

    async with PccHttpClient() as pcc, PccNotionArchiveService() as notion:
        try:
            if use_deadline:
                bases = await pcc.search_by_tender_deadline(start, end)
            else:
                bases = await pcc.search_by_announce_date(start, end)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, PccWafBlockedError):
                logger.error("PCC 遭 WAF 封鎖，本次不再請求：%s", Public(exc))
                headline = f"🚫 PCC 遭 WAF 封鎖（{range_label}），本次未擷取任何案件"
                exit_code = WAF_EXIT_CODE
            else:
                logger.exception("PCC 搜尋失敗")
                headline = f"❌ PCC 搜尋失敗（{range_label}），未擷取任何案件\n原因：{exc}"
                exit_code = 1
            if latest:
                # 查詢區間固定回看 14 天，不代表這 14 天都沒歸檔
                headline += f"\nNotion 目前最新公告日：{latest.isoformat()}（之前已歸檔的不受影響）"
            headline = f"{headline}\n{CHROME_BACKUP_HINT}"
            quiet = isinstance(exc, (PccUnreachableError, PccWafBlockedError))
            fb_start = min(resolve_fallback_start(start, latest), end)
            # openfun 只能依公告日逐日查，截止投標模式與長區間不適用
            if use_deadline or (end - fb_start).days > FALLBACK_MAX_DAYS:
                write_digest(headline, digest_path)
                if quiet:
                    mark_quiet()
                return exit_code
            try:
                records, notes = await collect_fallback(
                    notion, fb_start, end, str(exc), limit=args.limit
                )
            except Exception as fb_exc:  # noqa: BLE001
                logger.exception("openfun 備援也失敗")
                write_digest(f"{headline}\n備援也失敗：{fb_exc}", digest_path)
                if quiet:
                    mark_quiet()
                return exit_code
            fallback_used = True
            range_label = (
                end.isoformat()
                if fb_start == end
                else f"{fb_start.isoformat()}~{end.isoformat()}"
            )
            if records:
                await notion.ensure_schema()
                pages = await notion.upsert_many(records)
        if args.catch_up and bases:
            archived = await notion.archived_dates_since(start)
            total = len(bases)
            bases = select_unarchived(bases, archived)
            logger.info("補洞：搜尋到 %s 筆，已歸檔 %s 筆，待補 %s 筆", total, total - len(bases), len(bases))
        if args.limit and args.limit > 0:
            bases = bases[: args.limit]
        if not fallback_used:
            logger.info("待擷取案件數：%s", len(bases))

        if fallback_used:
            pass  # 備援已寫入
        elif bases:
            await notion.ensure_schema()
            if not args.skip_notion_view:
                try:
                    await notion.configure_desktop_table()
                except Exception:
                    logger.exception("調整 PCC Notion view 失敗（不中斷歸檔）")
            records = await pcc.fetch_cases(bases)
            pages = await notion.upsert_many(records)
        elif args.catch_up:
            logger.info("區間內沒有待補案件（皆已歸檔）")
        else:
            logger.warning("區間內無財物變賣案件")

    ok = sum(1 for r in records if r.status != "error")
    err = sum(1 for r in records if r.status == "error")
    elapsed = (datetime.now() - started).total_seconds()
    logger.info(
        "完成：成功 %s、失敗 %s、Notion pages %s、耗時 %.1fs",
        ok,
        err,
        sum(1 for p in pages if p),
        elapsed,
    )
    for record in records:
        flag = "OK" if record.status != "error" else "ERR"
        logger.info(
            "[%s] %s %s 機關=%s 財物=%s 公告=%s 截止=%s %s",
            flag,
            record.pk,
            record.case_no,
            record.org_name,
            (record.assets_name or "")[:40],
            record.announce_date,
            record.tender_deadline,
            record.error,
        )
    _emit_digest(
        path=digest_path,
        range_label=range_label,
        records=records,
        ok=ok,
        err=err,
        elapsed_s=elapsed,
        notes=notes,
    )
    if err and pcc.waf_blocked:
        return WAF_EXIT_CODE
    return 0 if err == 0 else 1


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    raise SystemExit(asyncio.run(run_pcc_archive(args)))


if __name__ == "__main__":
    main(sys.argv[1:])
