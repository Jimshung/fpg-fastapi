"""歷史報價累積（Notion）：台塑網只留六個月，超過就查不到，所以每天把報價資料存回 Notion。

- 每筆報價的完整資料（品項、價格、有效期限、得標日…）存成一段 JSON，放在對應案件頁的「報價資料」欄位；
- 每月「看過沒報價」的統計存在一張系統頁（標題 __歷史統計）的同一個欄位。
網站建置時把這些讀回來，和台塑網現有的六個月資料合併（現有的優先）。
"""
from __future__ import annotations

import json
import logging

from app.services import notion_mail_source as source
from app.services.notion_archive_service import NotionArchiveService

logger = logging.getLogger(__name__)

LEDGER_PROPERTY = "報價資料"
STATS_TITLE = "__歷史統計"
STATS_CASE_TYPE = "系統"
_CHUNK = 1800  # Notion 單一文字區段上限 2000 字
_MAX_CHUNKS = 90  # 一個欄位最多 100 段
ENTRY_KEYS = ("id", "cnt", "ann", "due", "due_time", "place", "state_at", "active", "quote")


def ledger_entry(q: dict, win: dict | None = None) -> dict:
    """要存的內容：網頁歷史報價需要的欄位，加上得標通知日（有的話）。"""
    entry = {k: q.get(k) for k in ENTRY_KEYS if k in q}
    if win:
        entry["win"] = win["date"]
        entry["wch"] = win.get("ch", "gen")
    return entry


def dump(data: dict) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if len(text) <= _CHUNK * _MAX_CHUNKS:
        return text
    # 超過欄位上限（極少見）：先丟備註，再截品項，並標記
    quote = dict(data.get("quote") or {})
    quote["note"] = ""
    data = {**data, "quote": quote}
    while quote.get("items") and len(json.dumps(data, ensure_ascii=False, separators=(",", ":"))) > _CHUNK * _MAX_CHUNKS:
        quote["items"] = quote["items"][: len(quote["items"]) // 2]
        data["trunc"] = True
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def to_rich_text(text: str) -> list[dict]:
    return [{"type": "text", "text": {"content": text[i : i + _CHUNK]}} for i in range(0, len(text), _CHUNK)]


def parse_json(text: str) -> dict:
    """欄位內容轉回 dict；空的或壞掉的回傳 {}。"""
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def entry_text_for(q: dict, saved: str, win: dict | None = None) -> str:
    """要寫入「報價資料」的內容；已存的得標日不會因為這次沒帶得標通知而被洗掉。"""
    entry = ledger_entry(q, win)
    old = parse_json(saved)
    if "win" not in entry and old.get("win"):
        entry["win"], entry["wch"] = old["win"], old.get("wch", "gen")
    return dump(entry)


async def load_ledger(notion: NotionArchiveService) -> tuple[list[dict], dict]:
    """回傳 (逐案報價資料, 統計)。壞掉的 JSON 略過並記一筆警告。"""
    pages = await source.query_pages(
        notion, {"property": LEDGER_PROPERTY, "rich_text": {"is_not_empty": True}}
    )
    entries: list[dict] = []
    stats: dict = {}
    for page in pages:
        try:
            data = json.loads(source.prop_text(page, LEDGER_PROPERTY))
        except ValueError:
            logger.warning("報價資料 JSON 壞掉，略過一頁")
            continue
        if source.prop_text(page, "標售案號") == STATS_TITLE:
            stats = data
        elif isinstance(data, dict) and data.get("id"):
            entries.append(data)
    return entries, stats


async def save_text(notion: NotionArchiveService, page_id: str, text: str) -> None:
    await notion.request(
        "PATCH", f"/pages/{page_id}",
        json_body={"properties": {LEDGER_PROPERTY: {"rich_text": to_rich_text(text)}}},
    )


async def ensure_stats_page(notion: NotionArchiveService) -> dict:
    data = await notion.request(
        "POST", f"/databases/{notion.database_id}/query",
        json_body={"filter": {"property": "標售案號", "title": {"equals": STATS_TITLE}}, "page_size": 1},
    )
    if data.get("results"):
        return data["results"][0]
    return await notion.request(
        "POST", "/pages",
        json_body={
            "parent": {"database_id": notion.database_id},
            "properties": {
                "標售案號": {"title": [{"type": "text", "text": {"content": STATS_TITLE}}]},
                "案件類型": {"select": {"name": STATS_CASE_TYPE}},
            },
        },
    )
