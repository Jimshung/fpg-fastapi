"""競標截止前追蹤：今天截止、已報價的競標案，從指定時間起每 N 分鐘發一次 Telegram。

python -m app.scripts.run_bid_watch --start 16:00 --every 10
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
from app.services.bid_watch import case_message, due_today, ranking_snippets, round_message
from app.services.fpg_bid_list_parser import parse_bid_list
from app.services.fpg_http_client import FpgHttpClient
from app.services.fpg_overview_parser import parse_bid_overview
from app.services.fpg_session import _bid_channels

logger = logging.getLogger(__name__)

GRACE = timedelta(minutes=5)  # 截止後再看一輪，確認結果
HARD_STOP = "19:00"  # 競標最晚延長到 18:00，保險再多留一小時


async def watched_cases(fpg: FpgHttpClient, today: str) -> list[tuple[dict, list[str]]]:
    """競標管理「已報價」清單中今天截止的案件，附報價單與排名片段。只讀，不送出任何報價。"""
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
            out.append((case, ranking_snippets(html)))
    return out


def _at(today: datetime, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":")[:2])
    return today.replace(hour=h, minute=m, second=0, microsecond=0)


def _due_at(now: datetime, due_time: str) -> datetime:
    return _at(now, due_time or "23:59")


async def one_round(args: argparse.Namespace, dues: dict[str, str]) -> datetime | None:
    """跑一輪；回傳最晚的截止時間（沒有案件回傳 None）。"""
    now = datetime.now(TAIPEI)
    async with FpgHttpClient(login_retries=args.login_retries) as fpg:
        await fpg.login()
        cases = await watched_cases(fpg, now.date().isoformat())
    logger.info("追蹤中的競標案：%s 筆", len(cases))
    parts = []
    for case, snippets in cases:
        parts.append(case_message(case, snippets, dues.get(case["id"], "")))
        dues[case["id"]] = case.get("due_time", "")
    if not args.dry_run:
        await send_telegram(round_message(now.strftime("%H:%M"), parts))
    if not cases:
        return None
    return max(_due_at(now, c.get("due_time", "")) for c, _ in cases)


async def run(args: argparse.Namespace) -> int:
    if not args.dry_run and not (settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID):
        logger.error("請設定 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID")
        return 2
    now = datetime.now(TAIPEI)
    slot = now if args.once else max(now, _at(now, args.start))
    stop = _at(now, HARD_STOP)
    dues: dict[str, str] = {}
    failures = 0
    latest: datetime | None = stop  # 第一輪成功前不知道截止時間，先當最晚
    while True:
        wait = (slot - datetime.now(TAIPEI)).total_seconds()
        if wait > 0:
            logger.info("等待 %.0f 秒到下一輪", wait)
            await asyncio.sleep(wait)
        try:
            latest = await one_round(args, dues)
            failures = 0
        except Exception as exc:  # noqa: BLE001
            failures += 1
            logger.error("這一輪失敗：%s %s", type(exc).__name__, exc if type(exc) is RuntimeError else "")
            if failures >= 3:
                return 1
        if args.once:
            return 0
        slot += timedelta(minutes=args.every)
        if latest is None or slot > latest + GRACE or slot > stop:
            logger.info("所有追蹤案已截止，結束")
            return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="競標截止前每 N 分鐘 Telegram 追蹤")
    parser.add_argument("--start", default="16:00", help="台北時間 HH:MM，第一輪的時間")
    parser.add_argument("--every", type=int, default=10, help="間隔分鐘")
    parser.add_argument("--once", action="store_true", help="立刻跑一輪就結束")
    parser.add_argument("--dry-run", action="store_true", help="不發 Telegram")
    parser.add_argument("--login-retries", type=int, default=6)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    raise SystemExit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
