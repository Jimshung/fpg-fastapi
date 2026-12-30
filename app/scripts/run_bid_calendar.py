"""已投標、未截止的案件同步到 Google 日曆；截止時間被改或案件消失時發 Telegram。

python -m app.scripts.run_bid_calendar --dry-run   # 只讀不寫，只印各類筆數
執行紀錄是公開的：不可印出案號、金額。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
from collections import Counter
from datetime import datetime, timedelta

import aiohttp

from app.core.config import settings
from app.services.bid_record_sync import record_quoted
from app.services.bid_calendar import TAIPEI, Change, diff_events, lists_complete, quoted_events
from app.services.bid_pending import keywords_for, morning_summary, pending_events, plan_pending
from app.services.bid_watch import parse_ranks, rank_changes, watch_start
from app.services import notion_mail_source as source
from app.services.fpg_http_client import FpgHttpClient
from app.services.google_calendar import GoogleCalendar
from app.services.notion_archive_service import NotionArchiveService
from app.services.notion_pending import load_case_infos
from app.services.pcc_calendar import is_pcc, pcc_event, plan_pcc, wanted_filter
from app.services.pcc_notion_archive_service import PccNotionArchiveService

logger = logging.getLogger(__name__)


async def send_telegram(text: str) -> None:
    url = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as http:
        async with http.post(url, data={"chat_id": settings.TELEGRAM_CHAT_ID, "text": text}) as res:
            if res.status != 200:
                raise RuntimeError(f"Telegram 傳送失敗 HTTP {res.status}")


def report_output(name: str, value: str) -> None:
    """寫 workflow 的 step output。只寫旗標或時間，不含案件內容。"""
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")


def report_changed(changed: bool) -> None:
    """告訴 workflow 這次日曆有沒有變動（有才需要重建網頁）。"""
    report_output("changed", "true" if changed else "false")


async def apply(calendar: GoogleCalendar, changes: list[Change]) -> None:
    for change in changes:
        # 先通知再寫日曆：通知失敗時日曆維持舊值，下一次會再偵測到
        if change.message:
            await send_telegram(change.message)
        await calendar.upsert(change.event)


async def sync_pending(key: str, calendar_id: str, overview: dict, now: datetime, dry_run: bool) -> None:
    """還沒投、但想投的案件 → 「台塑待投」日曆；08 點那次另發摘要。"""
    async with NotionArchiveService() as notion:
        if not dry_run:
            await notion.ensure_schema()  # 第一次會多「想投」「不投」兩個勾選欄
        infos = await load_case_infos(notion, (now - timedelta(days=1)).date().isoformat())
    current = pending_events(overview, infos, keywords_for(os.environ.get("BID_CATEGORIES", "")))
    complete = lists_complete(overview, ("unviewed", "viewed", "quoted"))
    async with GoogleCalendar(key, calendar_id) as calendar:
        existing = await calendar.list_events(now - timedelta(days=1))
        changes, drop = plan_pending(overview, existing, current, now, complete)
        logger.info("待投日曆：追蹤 %s 筆、移除 %s 筆、變動 %s",
                    len(current), len(drop), dict(Counter(c.kind for c in changes)))
        if dry_run:
            return
        await apply(calendar, changes)
        for event_id in drop:
            await calendar.delete(event_id)
    if now.hour == 8 and (text := morning_summary(current, now)):
        await send_telegram(text)


async def sync_pcc(key: str, calendar_id: str, now: datetime, dry_run: bool) -> None:
    """政府財物變賣在 Notion 勾「想投」的案件 → 投標日曆。"""
    async with PccNotionArchiveService() as notion:
        if not dry_run:
            await notion.ensure_schema()  # 第一次會多「想投」勾選欄
        pages = await source.query_pages(notion, wanted_filter((now - timedelta(days=1)).date().isoformat()))
    current = [pcc_event(page) for page in pages]
    async with GoogleCalendar(key, calendar_id) as calendar:
        existing = [e for e in await calendar.list_events(now - timedelta(days=1)) if is_pcc(e)]
        changes, drop = plan_pcc(existing, current, now)
        logger.info("政府標案日曆：想投 %s 筆、移除 %s 筆、變動 %s",
                    len(current), len(drop), dict(Counter(c.kind for c in changes)))
        if dry_run:
            return
        await apply(calendar, changes)
        for event_id in drop:
            await calendar.delete(event_id)


async def record_bids(fpg, overview: dict) -> None:
    """已報價的截圖與報價資料寫進 Notion。失敗只記錄，不影響日曆同步。"""
    try:
        async with NotionArchiveService() as notion:
            done, failed = await record_quoted(fpg, notion, overview)
        logger.info("投標紀錄：寫入 %s 筆、失敗 %s 筆", done, failed)
    except Exception as exc:  # noqa: BLE001
        logger.warning("投標紀錄寫入略過：%s", type(exc).__name__)


async def run(args: argparse.Namespace) -> int:
    key = os.environ.get("GOOGLE_SA_KEY", "")
    calendar_id = os.environ.get("GOOGLE_CALENDAR_ID", "")
    if not (key and calendar_id and settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID):
        logger.error("請設定 GOOGLE_SA_KEY / GOOGLE_CALENDAR_ID / TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID")
        return 2
    async with FpgHttpClient(login_retries=args.login_retries) as fpg:
        await fpg.login()
        overview = await fpg.fetch_bid_overview()
        if not args.dry_run:
            await record_bids(fpg, overview)
        ranks = {(cid, cnt): parse_ranks(html) for (key_, cid, cnt), html in fpg.quoted_html.items() if key_ == "cmp"}
    logger.info("競標已報價 %s 案，讀到單價排行 %s 案", len(ranks), sum(map(bool, ranks.values())))
    now = datetime.now(TAIPEI)
    # 快截止的已報價競標案 → 告訴 workflow 啟動截止前追蹤
    if start := watch_start(overview, now):
        logger.info("有競標案快截止，追蹤從 %s 開始", start)
        report_output("watch_start", start)
    complete = lists_complete(overview)
    async with GoogleCalendar(key, calendar_id) as calendar:
        # 政府標案的事件另外處理，混進來會被當成「從清單消失」
        existing = [e for e in await calendar.list_events(now - timedelta(days=1)) if not is_pcc(e)]
        changes = diff_events(existing, quoted_events(overview), now, complete)
        logger.info("日曆現有 %s 筆、變動 %s", len(existing), dict(Counter(c.kind for c in changes)))
        if not args.dry_run:
            await apply(calendar, changes)
            report_changed(bool(changes))
            # 截止當天的排行檢查；排行不算日曆變動，不觸發網頁重建
            await apply(calendar, rank_changes(existing, overview, ranks, now))
    pending_id = os.environ.get("GOOGLE_PENDING_CALENDAR_ID", "")
    if pending_id:
        await sync_pending(key, pending_id, overview, now, args.dry_run)
    if settings.PCC_NOTION_DATABASE_ID:
        await sync_pcc(key, calendar_id, now, args.dry_run)
    if not complete:
        logger.error("清單筆數和首頁數字對不起來，這次沒有檢查案件是否消失")
        return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="投標截止時間 → Google 日曆")
    parser.add_argument("--dry-run", action="store_true", help="不寫日曆、不發通知")
    parser.add_argument("--login-retries", type=int, default=6)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    try:
        code = asyncio.run(run(parser.parse_args()))
    except Exception as exc:  # noqa: BLE001
        # 只印類型與自訂訊息：其他例外內容可能帶案號或網址
        logger.error("同步失敗：%s %s", type(exc).__name__, exc if type(exc) is RuntimeError else "")
        code = 1
    raise SystemExit(code)


if __name__ == "__main__":
    main()
