"""歷史補建案件頁：欄位組裝與分類（不連網）。"""
import asyncio

from app.services.notion_history_backfill import (
    BACKFILL_CASE_TYPE,
    backfill_props,
    classify,
    find_near_duplicate,
    items_text,
    quote_summary,
)

Q = {
    "id": "02-UTFFF9", "cnt": "01", "ann": "2026-09-09", "due": "2026-09-16", "place": "嘉義二廠東棟",
    "quote": {"items": [
        {"desc": "廢鐵", "material": "M1", "qty": "100", "unit": "KG", "price": "12.5"},
        {"desc": "不報價品項", "material": "M2", "qty": "5", "unit": "ST", "price": ""},
    ]},
}


def _text(prop):
    return prop["rich_text"][0]["text"]["content"]


def test_props_have_dates_type_and_no_status():
    props = backfill_props(Q, today="2026-12-06")
    assert props["案件類型"]["select"]["name"] == BACKFILL_CASE_TYPE
    assert props["公告日"]["date"]["start"] == "2026-09-09" and props["報價截止日"]["date"]["start"] == "2026-09-16"
    assert props["標售案號"]["title"][0]["text"]["content"] == "02-UTFFF9"
    assert "狀態" not in props and "寄信時間" not in props  # 不碰狀態與寄信欄位


def test_patch_for_existing_stub_keeps_title_and_contract_fields():
    props = backfill_props(Q, with_title=False)
    assert "標售案號" not in props and "首次發現" not in props and "合約簽章" not in props


def test_items_and_summary_text():
    assert items_text(Q["quote"]) == "廢鐵｜100 KG\n不報價品項｜5 ST"
    summary = quote_summary(Q["quote"])
    assert "歷史資料補建" in summary and "廢鐵｜報價 12.5/KG" in summary and "不報價品項｜報價" not in summary
    assert items_text(None) == "" and "歷史資料補建" in quote_summary(None)


class FakeNotion:
    database_id = "db"

    def __init__(self, exact=None, near=None):
        self.exact, self.near, self.queries = exact, near, []

    async def find_page(self, tndsalno, inqcnt):
        return self.exact

    async def request(self, method, path, json_body=None, **kw):
        self.queries.append(json_body)
        return {"results": [self.near] if self.near else []}


def _page(case_type):
    return {"id": "p", "properties": {"案件類型": {"select": {"name": case_type}}}}


def test_classify_variants():
    run = asyncio.run
    assert run(classify(FakeNotion(exact=_page("一般標售")), Q))[0] == "ok"
    assert run(classify(FakeNotion(exact=_page("合約存檔")), Q))[0] == "stub"
    assert run(classify(FakeNotion(near=_page("一般標售")), Q))[0] == "near"
    assert run(classify(FakeNotion(), Q))[0] == "create"


def test_near_duplicate_query_uses_prefix_announce_date_and_count():
    fake = FakeNotion()
    asyncio.run(find_near_duplicate(fake, Q))
    conds = {c["property"]: c for c in fake.queries[0]["filter"]["and"]}
    assert conds["標售案號"]["title"]["starts_with"] == "02-UTFFF"
    assert conds["公告次數"]["rich_text"]["equals"] == "01" and conds["公告日"]["date"]["equals"] == "2026-09-09"
