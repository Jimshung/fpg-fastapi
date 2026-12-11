from datetime import datetime

from app.services.bid_calendar import TAIPEI, diff_events, lists_complete, quoted_events, quote_total

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=TAIPEI)


def _overview(due="2026-12-15", price="10", col="quoted"):
    item = {"material": "M", "desc": "D", "price": price, "unit": "KG", "buy_qty": "5", "amount": float(price) * 5}
    case = {"id": "00-AAA", "cnt": "01", "col": col, "due": due, "due_time": "17:00:00",
            "quote": {"currency": "TWD", "items": [item]}}
    return {"gen": {"cases": [case]}}


def _kinds(before, after, now=NOW, complete=True):
    changes = diff_events(quoted_events(before), quoted_events(after), now, complete)
    return [c.kind for c in changes]


def test_only_quoted_cases_and_no_expired_new_ones():
    assert quoted_events(_overview(col="viewed")) == []
    assert _kinds({}, _overview(due="2026-12-01")) == []


def test_changes():
    assert _kinds({}, _overview()) == ["new"]
    assert _kinds(_overview(), _overview()) == []
    assert _kinds(_overview(), _overview(due="2026-12-09")) == ["earlier"]
    assert _kinds(_overview(), _overview(due="2026-12-01")) == ["earlier"]
    assert _kinds(_overview(), _overview(due="2026-12-20")) == ["later"]
    assert _kinds(_overview(), _overview(price="11")) == ["price"]
    assert _kinds(_overview(), {}) == ["gone"]
    assert _kinds(_overview(), {}, complete=False) == []


def test_gone_is_reported_once_and_expiry_is_not_gone():
    [gone] = diff_events(quoted_events(_overview()), [], NOW)
    assert diff_events([gone.event], [], NOW) == []
    assert _kinds(_overview(), {}, datetime(2026, 12, 16, tzinfo=TAIPEI)) == []


def test_missing_quote_keeps_old_amount():
    after = _overview()
    after["gen"]["cases"][0]["quote"] = None
    assert _kinds(_overview(), after) == []


def test_incomplete_list():
    overview = _overview()
    overview["gen"]["suppliers"] = [{"quoted": 2}]
    assert not lists_complete(overview)


def test_total_unknown_when_amount_missing():
    assert quote_total(None) is None
    assert quote_total({"items": [{"price": "1", "amount": None}]}) is None


def test_report_changed_writes_flag(tmp_path, monkeypatch):
    from app.scripts.run_bid_calendar import report_changed

    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    report_changed(True)
    report_changed(False)
    assert out.read_text() == "changed=true\nchanged=false\n"


def test_report_changed_without_github_output(monkeypatch):
    from app.scripts.run_bid_calendar import report_changed

    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    report_changed(True)  # 本機執行不報錯


def test_four_reminders_before_deadline():
    [event] = quoted_events(_overview())
    # 事件從截止前 30 分鐘開始；提醒距截止 1 天、2 小時、1 小時、30 分鐘
    assert [o["minutes"] for o in event["reminders"]["overrides"]] == [1410, 90, 30, 0]


def test_reminder_change_updates_existing_events_silently():
    old = quoted_events(_overview())
    for e in old:  # 舊版事件只有兩個提醒
        e["reminders"] = {"useDefault": False, "overrides": [{"method": "popup", "minutes": m} for m in (1440, 120)]}
    [change] = diff_events(old, quoted_events(_overview()), NOW)
    assert (change.kind, change.message) == ("price", "")
    assert diff_events(quoted_events(_overview()), quoted_events(_overview()), NOW) == []
