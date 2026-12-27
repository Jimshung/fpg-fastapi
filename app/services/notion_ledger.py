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


_ITEM_KEYS = ("material", "desc", "price", "unit", "buy_qty", "amount")


def _number(value) -> float | str:
    """"50,000" 和 50000 視為相同；轉不成數字就原樣比。"""
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return str(value or "")


def _priced(quote: dict) -> tuple:
    """判斷有沒有改價只看幣別、品項、單價、數量；有效期限和備註改了不算。"""
    return (quote.get("currency"), tuple(
        (i.get("desc") or i.get("material"), _number(i.get("price")), _number(i.get("buy_qty")))
        for i in quote.get("items") or []
    ))


def carry_history(entry: dict, old: dict) -> dict:
    """把已存的舊價接到新內容上：改過價就記進 "past"；這次沒抓到報價單就沿用舊的。"""
    past = list(old.get("past") or [])
    saved, new = old.get("quote") or {}, entry.get("quote") or {}
    if saved.get("items"):
        if not new.get("items"):
            entry["quote"], entry["state_at"] = saved, old.get("state_at", "")
        # 存檔時截過品項的沒辦法比，不記，免得每天都多一筆
        elif not old.get("trunc") and _priced(saved) != _priced(new):
            slim = {
                "currency": saved.get("currency", ""),
                "items": [{k: i[k] for k in _ITEM_KEYS if k in i} for i in saved["items"]],
            }
            past.append({"at": old.get("state_at", ""), "quote": slim})
    if past:
        entry["past"] = past
    return entry


def dump(data: dict) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if len(text) <= _CHUNK * _MAX_CHUNKS:
        return text
    # 超過欄位上限（極少見）：先丟最舊的改價紀錄，再丟備註、截品項，並標記
    if data.get("past"):
        rest = data["past"][1:]
        data = {k: v for k, v in data.items() if k != "past"}
        return dump({**data, "past": rest} if rest else data)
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
    old = parse_json(saved)
    entry = carry_history(ledger_entry(q, win), old)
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
