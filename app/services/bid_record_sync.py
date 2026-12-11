"""競標／標案管理清單一出現「已報價」，就把報價單截圖、報價資料、正確截止日寫進 Notion。

不用等「歷史資料」（截止後才查得到）。紀錄是公開的：log 只印筆數，不印案號、金額。
"""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path

from app.services import notion_mail_source as source
from app.services.bid_screenshot import BidScreenshotter, cookies_from_jar
from app.services.fpg_urls import fpg_base_url
from app.services.notion_bid_record import needs_record, sync_bid_record
from app.services.notion_ledger import LEDGER_PROPERTY, entry_text_for, save_text

logger = logging.getLogger(__name__)


def quote_time_of(case: dict) -> str:
    """清單的報價時間 2026-12-11 17:19:40 → 歷史資料用的 2026/12/11 17:19:40。"""
    return (case.get("state_at") or "").replace("-", "/")


def quote_summary(case: dict) -> str:
    """例：單價 211000/ST × 5　合計 1,055,000 TWD（多品項用「；」隔開）。"""
    quote = case.get("quote") or {}
    parts = []
    total = 0.0
    for item in quote.get("items") or []:
        if not item.get("price"):
            continue
        parts.append(f"單價 {item['price']}/{item.get('unit', '')} × {item.get('buy_qty', '')}")
        total += item.get("amount") or 0
    if not parts:
        return ""
    text = "；".join(parts)
    if total:
        text += f"　合計 {total:,.0f} {quote.get('currency', '')}".rstrip()
    return text


def pending_cases(overview: dict) -> list[tuple[str, dict]]:
    return [
        (key, case)
        for key, block in overview.items()
        for case in block.get("cases", [])
        if case.get("col") == "quoted" and case.get("quote") and case.get("state_at")
    ]


async def _fix_due_date(notion, page: dict, case: dict) -> None:
    """公報解析出的截止日有時不對；以清單上的為準。"""
    if not case.get("due") or source.prop_text(page, "報價截止日") == case["due"]:
        return
    await notion.request(
        "PATCH", f"/pages/{page['id']}",
        json_body={"properties": {"報價截止日": {"date": {"start": case["due"]}}}},
    )


async def _save_ledger(notion, page: dict, case: dict) -> None:
    old = source.prop_text(page, LEDGER_PROPERTY)
    text = entry_text_for(case, old)
    if text != old:
        await save_text(notion, page["id"], text)


async def record_quoted(fpg, notion, overview: dict) -> tuple[int, int]:
    """回傳 (成功筆數, 失敗筆數)。Notion 沒有案件頁的略過（歸檔會建；下一小時再補）。"""
    todo = []
    for key, case in pending_cases(overview):
        page = await notion.find_page(case["id"], case["cnt"])
        if not page:
            continue
        try:
            await _fix_due_date(notion, page, case)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("截止日更新失敗：%s", type(exc).__name__)
        if needs_record(page, quote_time_of(case)):
            todo.append((key, case, page))
    if not todo:
        return 0, 0
    done = failed = 0
    cookies = cookies_from_jar(fpg.session.cookie_jar, fpg_base_url())
    with tempfile.TemporaryDirectory(prefix="fpg_bid_") as tmp:
        async with BidScreenshotter(base_url=fpg_base_url(), cookies=cookies) as shooter:
            for key, case, page in todo:
                try:
                    html = fpg.quoted_html[(key, case["id"], case["cnt"])]
                    shot = await shooter.capture(html, Path(tmp) / f"{case['id']}-{case['cnt']}.jpg")
                    await sync_bid_record(
                        notion, page, quote_time_of(case), shot, quote_summary(case)
                    )
                    await _save_ledger(notion, page, case)
                    done += 1
                except Exception as exc:  # pylint: disable=broad-exception-caught
                    logger.warning("投標紀錄寫入失敗：%s", type(exc).__name__)
                    failed += 1
    return done, failed
