from app.services.bid_record_sync import pending_cases, quote_summary, quote_time_of

CASE = {
    "id": "02-UT28K2", "cnt": "02", "col": "quoted", "state_at": "2026-12-11 17:19:40",
    "quote": {"currency": "TWD", "items": [
        {"price": "211000", "unit": "ST", "buy_qty": "5", "amount": 1055000.0}]},
}


def test_quote_time_matches_history_format():
    assert quote_time_of(CASE) == "2026/12/11 17:19:40"


def test_quote_summary():
    assert quote_summary(CASE) == "單價 211000/ST × 5　合計 1,055,000 TWD"
    assert quote_summary({"quote": {"items": [{"price": ""}]}}) == ""


def test_pending_cases_only_quoted_with_detail():
    overview = {"cmp": {"cases": [CASE, {**CASE, "col": "viewed"}, {**CASE, "quote": None}]}}
    assert pending_cases(overview) == [("cmp", CASE)]
