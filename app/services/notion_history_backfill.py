"""用台塑網「歷史資料」補建 Notion 沒有的案件頁（你報過價、但歸檔沒抓到或歸檔上線前的案子）。

歷史資料只留六個月，而公報頁查不到已截止的案件，所以這是唯一能補回來的來源；
只有案號、公告日、截止日、交貨地點和報價明細，沒有聯絡人、品質說明、附件。
案件類型標「歷史補建」，方便和一般歸檔區分；沒有「狀態」欄位值。
"""
from __future__ import annotations

import logging
from datetime import date

from app.services.notion_archive_service import rich_text
from app.services.notion_contract_record import STUB_CASE_TYPE

logger = logging.getLogger(__name__)

BACKFILL_CASE_TYPE = "歷史補建"
BACKFILL_NOTE = "※ 由台塑網歷史資料補建，缺聯絡人、品質說明與附件。"


def _item_name(item: dict) -> str:
    return (item.get("desc") or item.get("material") or "").strip()


def items_text(quote: dict | None) -> str:
    lines = []
    for item in (quote or {}).get("items") or []:
        qty = " ".join(x for x in (str(item.get("qty") or ""), str(item.get("unit") or "")) if x)
        lines.append("｜".join(x for x in (_item_name(item), qty) if x))
    return "\n".join(lines)


def quote_summary(quote: dict | None) -> str:
    lines = [BACKFILL_NOTE]
    for item in (quote or {}).get("items") or []:
        price = str(item.get("price") or "").strip()
        if price:
            unit = str(item.get("unit") or "").strip()
            lines.append(f"{_item_name(item)}｜報價 {price}{('/' + unit) if unit else ''}")
    return "\n".join(lines)


def backfill_props(q: dict, *, today: str | None = None, with_title: bool = True) -> dict:
    today = today or date.today().isoformat()
    props: dict = {
        "公告次數": {"rich_text": rich_text(q["cnt"])},
        "案件類型": {"select": {"name": BACKFILL_CASE_TYPE}},
        "品名規格/標售數量": {"rich_text": rich_text(items_text(q.get("quote")))},
        "提貨地點": {"rich_text": rich_text(q.get("place", ""))},
        "報價明細摘要": {"rich_text": rich_text(quote_summary(q.get("quote")))},
        "最後確認": {"date": {"start": today}},
    }
    if with_title:
        props["標售案號"] = {"title": [{"type": "text", "text": {"content": q["id"]}}]}
        props["首次發現"] = {"date": {"start": today}}
    if q.get("ann"):
        props["公告日"] = {"date": {"start": q["ann"]}}
    if q.get("due"):
        props["報價截止日"] = {"date": {"start": q["due"]}}
    return props


def case_type_of(page: dict) -> str:
    return ((page.get("properties") or {}).get("案件類型", {}).get("select") or {}).get("name", "")


async def find_near_duplicate(notion, q: dict) -> dict | None:
    """標題被人手改過（例如少打最後一碼）時，找得到同公告日、同公告次數、案號前綴相同的頁。"""
    if not q.get("ann") or len(q["id"]) < 5:
        return None
    data = await notion.request(
        "POST", f"/databases/{notion.database_id}/query",
        json_body={"filter": {"and": [
            {"property": "標售案號", "title": {"starts_with": q["id"][:-1]}},
            {"property": "公告次數", "rich_text": {"equals": q["cnt"]}},
            {"property": "公告日", "date": {"equals": q["ann"]}},
        ]}, "page_size": 5},
    )
    results = data.get("results") or []
    return results[0] if results else None


async def classify(notion, q: dict) -> tuple[str, dict | None]:
    """回傳 (動作, 既有頁)：ok＝已有正常頁／near＝疑似標題被改過／stub＝只有合約存檔空頁／create＝要新建。"""
    page = await notion.find_page(q["id"], q["cnt"])
    if page is not None:
        return ("stub" if case_type_of(page) == STUB_CASE_TYPE else "ok"), page
    near = await find_near_duplicate(notion, q)
    if near is not None:
        return "near", near
    return "create", None


async def backfill_case(notion, q: dict, existing: dict | None) -> dict:
    if existing is not None:  # 合約存檔空頁：補欄位，不動標題、合約簽章與本文
        return await notion.request(
            "PATCH", f"/pages/{existing['id']}",
            json_body={"properties": backfill_props(q, with_title=False)},
        )
    return await notion.request(
        "POST", "/pages",
        json_body={"parent": {"database_id": notion.database_id}, "properties": backfill_props(q)},
    )
