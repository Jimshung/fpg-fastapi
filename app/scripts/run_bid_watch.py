"""競標截止前追蹤：今天截止、已報價的競標案的單價排行。

截止前 60 分鐘起每 N 分鐘發一次 Telegram；17:00 後到 18:00（延長時段）有變動才發。

平常由投標日曆同步（每小時）偵測到快截止的案件時自動啟動，不必手動跑。

python -m app.scripts.run_bid_watch --every 10
python -m app.scripts.run_bid_watch --once --dry-run   # 立刻跑一輪，只印筆數
執行紀錄是公開的：不可印出案號、金額，內容只送 Telegram。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import datetime, timedelta

from app.core.config import settings
from app.scripts.run_bid_calendar import send_telegram
from app.services.bid_calendar import TAIPEI
from app.services.bid_watch import (
    WINDOW_MIN,
    base_deadline,
    case_message,
    due_at,
    due_today,
    parse_ranks,
    report_all,
    round_message,
    window_end,
)
from app.services.fpg_bid_list_parser import parse_bid_list
from app.services.fpg_http_client import FpgHttpClient
from app.services.fpg_overview_parser import parse_bid_overview
from app.services.fpg_session import _bid_channels

logger = logging.getLogger(__name__)

GRACE = timedelta(minutes=5)  # 截止後再看一輪，確認結果
HARD_STOP = "19:00"  # 競標最晚延長到 18:00，保險再多留一小時


async def watched_cases(fpg: FpgHttpClient, today: str) -> list[tuple[dict, list[str]]]:
    """競標管理「已報價」清單中今天截止的案件，附報價單與各品項單價排行。只讀，不送出任何報價。"""
    cfg = _bid_channels()["cmp"]
    fpg.quoted_html = {}
    suppliers = parse_bid_overview(await fpg._get(cfg.page))
    if not suppliers:
        raise RuntimeError("競標管理首頁解析不到統計表")
    out: list[tuple[dict, list[str]]] = []
    for sup in suppliers:
        code = dict(sup.codes).get("quoted")
        if not code:
            continue
        await fpg._get(cfg.page)
        page = await fpg._post_form(
            cfg.post,
            {
                "FROMJSP": cfg.from_search, "BTN": "goList", "srh_kd": "bysts",
                "srh_blocid": sup.blocid, "srh_sts": code, "srh_tndsalno": "",
                "srh_begdat": "", "srh_enddat": "", "stsradio": "ntidat",
            },
            referer=cfg.page,
        )
        for row in parse_bid_list(page):
            case = row.as_dict()
            if not due_today(case, today):
                continue
            case["quote"] = await fpg._quoted_detail(cfg, sup.blocid, row, "cmp")
            html = fpg.quoted_html.get(("cmp", row.id, row.cnt), "")
            out.append((case, parse_ranks(html)))
    return out


def _at(day: datetime, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":")[:2])
    return day.replace(hour=h, minute=m, second=0, microsecond=0)


async def one_round(args: argparse.Namespace, seen: dict[str, tuple[str, list[str]]]) -> list[datetime]:
    """跑一輪並發 Telegram。回傳還要追蹤的案件的原定截止與追蹤結束時間。"""
    now = datetime.now(TAIPEI)
    async with FpgHttpClient(login_retries=args.login_retries) as fpg:
        await fpg.login()
        cases = await watched_cases(fpg, now.date().isoformat())
    parts, upcoming, tracked = [], [], 0
    for case, ranks in cases:
        due = due_at(case, TAIPEI)
        if not due or now > window_end(due) + GRACE:
            continue
        tracked += 1
        upcoming += [base_deadline(due), window_end(due)]
        if not (args.once or now >= base_deadline(due) - timedelta(minutes=WINDOW_MIN)):
            continue
        key = f"{case['id']}/{case['cnt']}"
        previous = seen.get(key)
        seen[key] = (case.get("due_time", ""), ranks)
        if args.once or report_all(due, now) or previous != seen[key]:
            parts.append(case_message(case, ranks, *(previous or ())))
    logger.info("今天截止的已報價競標案：%s 筆，這輪發訊 %s 筆", tracked, len(parts))
    if not args.dry_run and (parts or args.once):
        await send_telegram(round_message(now.strftime("%H:%M"), parts))
    return upcoming


def on_grid(when: datetime, every: int) -> datetime:
    """對齊整點起算的每 N 分鐘，晚啟動也會剛好在 17:00、18:00 各查一次。"""
    return when.replace(minute=when.minute - when.minute % every, second=0, microsecond=0)


def next_slot(slot: datetime, every: int, upcoming: list[datetime]) -> datetime | None:
    """下一輪時間；離最近一案的發訊時段還遠就直接睡到那時（最多 30 分鐘後再看一次清單）。"""
    if not upcoming:
        return None
    step = on_grid(slot + timedelta(minutes=every), every)
    if step > max(upcoming) + GRACE:
        return None
    window = min(upcoming) - timedelta(minutes=WINDOW_MIN)
    if window > step:
        step = min(window, slot + timedelta(minutes=30))
    return step


async def run(args: argparse.Namespace) -> int:
    if not args.dry_run and not (settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID):
        logger.error("請設定 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID")
        return 2
    now = datetime.now(TAIPEI)
    slot = now if args.once else max(now, _at(now, args.start))
    stop = _at(now, HARD_STOP)
    seen: dict[str, tuple[str, list[str]]] = {}
    failures = 0
    upcoming: list[datetime] = [stop]  # 第一輪成功前不知道截止時間
    while True:
        wait = (slot - datetime.now(TAIPEI)).total_seconds()
        if wait > 0:
            logger.info("等待 %.0f 秒到下一輪", wait)
            await asyncio.sleep(wait)
        try:
            upcoming = await one_round(args, seen)
            failures = 0
        except Exception as exc:  # noqa: BLE001
            failures += 1
            logger.error("這一輪失敗：%s %s", type(exc).__name__, exc if type(exc) is RuntimeError else "")
            if failures >= 3:
                return 1
        if args.once:
            return 0
        # 失敗時不照 next_slot 睡（最長 30 分鐘），隔一個間隔就重試，才不會錯過發訊時段
        nxt = on_grid(slot + timedelta(minutes=args.every), args.every) if failures else next_slot(slot, args.every, upcoming)
        if nxt is None or nxt > stop:
            if failures:
                return 1
            logger.info("今天的競標案都已截止，結束")
            return 0
        slot = nxt


def main() -> None:
    parser = argparse.ArgumentParser(description="競標截止前每 N 分鐘 Telegram 追蹤")
    parser.add_argument("--start", default="00:00", help="台北時間 HH:MM，第一輪最早的時間；預設立刻")
    parser.add_argument("--every", type=int, default=10, help="間隔分鐘")
    parser.add_argument("--once", action="store_true", help="立刻跑一輪就結束")
    parser.add_argument("--dry-run", action="store_true", help="不發 Telegram")
    parser.add_argument("--login-retries", type=int, default=6)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    raise SystemExit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
