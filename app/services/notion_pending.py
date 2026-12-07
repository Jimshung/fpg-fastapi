"""讀案件頁的品名與「想投／不投」勾選。"""
from __future__ import annotations

from app.services import notion_mail_source as source
from app.services.bid_pending import SKIP, WANT
from app.services.notion_archive_service import NotionArchiveService


async def load_case_infos(notion: NotionArchiveService, since: str) -> dict:
    """{案號: {items, want, skip}}；同案號多頁時，勾選取聯集、品名取公告日最新的。"""
    pages = await source.query_pages(notion, {"property": "報價截止日", "date": {"on_or_after": since}})
    infos: dict = {}
    for page in sorted(pages, key=lambda p: source.prop_text(p, "公告日")):
        props = page.get("properties") or {}
        case = source.prop_text(page, "標售案號")
        old = infos.get(case, {})
        infos[case] = {
            "items": source.prop_text(page, "品名規格/標售數量"),
            "want": old.get("want", False) or bool((props.get(WANT) or {}).get("checkbox")),
            "skip": old.get("skip", False) or bool((props.get(SKIP) or {}).get("checkbox")),
        }
    return infos
