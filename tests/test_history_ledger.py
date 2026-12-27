from app.scripts.run_history_ledger import entry_text
from app.services.notion_ledger import dump, ledger_entry, parse_json, to_rich_text
from app.services.notion_mail_source import prop_text
from app.services.site_data import merge_ledger, merge_missed


def q(i, cnt="01", due="2026-01-10"):
    return {"id": i, "cnt": cnt, "ann": "2026-01-01", "due": due, "quote": {"items": []}, "extra": 1}


def test_chunks_roundtrip():
    entry = ledger_entry(q("A-1"), {"date": "2026-02-01", "ch": "gen"})
    assert "extra" not in entry and entry["win"] == "2026-02-01"
    text = dump({**entry, "pad": "字" * 5000})
    chunks = to_rich_text(text)
    assert all(len(c["text"]["content"]) <= 1800 for c in chunks)
    page = {"properties": {"報價資料": {"type": "rich_text", "rich_text": [{"plain_text": c["text"]["content"]} for c in chunks]}}}
    assert parse_json(prop_text(page, "報價資料"))["id"] == "A-1"


def test_merge_missed_live_wins_and_start_month_max():
    out = merge_missed({"2026-05": [3, 9], "2026-06": [1, 2]}, {"2026-06": [2, 1], "2026-07": [4, 4]}, "2026-06")
    assert out["2026-05"] == [3, 9] and out["2026-06"] == [2, 2] and out["2026-07"] == [4, 4]


def test_merge_ledger_keeps_old_and_live_wins():
    raw = {"history": {"from": "2026-06-08", "to": "2026-12-01", "quoted": [q("L-1", due="2026-07-01")],
                       "missed": [], "missedByMonth": {}}, "wins": []}
    entries = [dict(q("L-1", due="2020-01-01")), {**q("O-1", due="2026-03-01"), "win": "2026-03-05", "wch": "gen"}]
    out = merge_ledger(raw, entries, {"missedByMonth": {"2026-03": [1, 1]}}, "2026-12-02")
    ids = [x["id"] for x in out["history"]["quoted"]]
    assert ids == ["L-1", "O-1"]
    assert out["history"]["quoted"][0]["due"] == "2026-07-01"
    assert out["history"]["from"] == "2026-03-01"
    assert "win" not in out["history"]["quoted"][1]
    assert out["wins"][0]["id"] == "O-1" and out["history"]["missedByMonth"]["2026-03"] == [1, 1]


def test_merge_ledger_without_live_history():
    out = merge_ledger({}, [q("O-1")], {}, "2026-12-02")
    assert len(out["history"]["quoted"]) == 1


def test_entry_text_keeps_saved_win():
    saved = dump(ledger_entry(q("A-1"), {"date": "2026-02-01", "ch": "gen"}))
    assert entry_text(q("A-1"), None, saved) == saved


def quoted(price, at, cnt="01"):
    item = {"desc": "假品項", "price": price, "unit": "ST", "buy_qty": 1, "amount": None}
    return {**q("A-1", cnt), "state_at": at, "quote": {"currency": "TWD", "valid_until": "", "note": "", "items": [item]}}


def saved_after(*rounds):
    text = ""
    for entry in rounds:
        text = entry_text(entry, None, text)
    return parse_json(text)


def test_price_change_keeps_old_price():
    data = saved_after(quoted("50000", "t1"), quoted("55000", "t2"), quoted("60000", "t3"))
    assert data["quote"]["items"][0]["price"] == "60000"
    assert [(x["at"], x["quote"]["items"][0]["price"]) for x in data["past"]] == [("t1", "50000"), ("t2", "55000")]


def test_same_price_adds_no_history():
    assert "past" not in saved_after(quoted("50000", "t1"), quoted("50,000", "t2"))


def test_missing_quote_does_not_wipe_saved_one():
    data = saved_after(quoted("50000", "t1"), {**quoted("x", "t2"), "quote": None})
    assert data["quote"]["items"][0]["price"] == "50000" and data["state_at"] == "t1"
    assert "past" not in data


def test_merge_ledger_shows_old_price_before_notion_is_updated():
    raw = {"history": {"from": "2026-01-01", "to": "2026-01-02", "quoted": [quoted("55000", "t2")],
                       "missed": [], "missedByMonth": {}}}
    merged = merge_ledger(raw, [saved_after(quoted("50000", "t1"))], {}, "2026-01-02")
    assert merged["history"]["quoted"][0]["past"][0]["quote"]["items"][0]["price"] == "50000"
    assert len(merged["history"]["quoted"]) == 1
