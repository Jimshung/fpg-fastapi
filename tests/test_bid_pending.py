from datetime import datetime

from app.services.bid_calendar import TAIPEI
from app.services.bid_pending import keywords_for, morning_summary, pending_events, plan_pending, selected

NOW = datetime(2026, 12, 11, 8, 0, tzinfo=TAIPEI)  # 週五


def _info(items="叉舉式堆高機", want=False, skip=False):
    return {"items": items, "want": want, "skip": skip}


def _overview(col="viewed", due="2026-12-14"):
    case = {"id": "00-AAA", "cnt": "01", "col": col, "due": due, "due_time": "17:00:00"}
    return {"gen": {"cases": [case]}}


def _events(**kwargs):
    return pending_events(_overview(**kwargs), {"00-AAA": _info()}, keywords_for("b"))


def test_selection():
    words = keywords_for("B")
    assert selected(_info(), words)
    assert not selected(_info(skip=True, want=True), words)
    assert selected(_info("無人車系統", want=True), words)
    assert not selected(_info("無人車系統"), words)
    assert not selected(None, words)


def test_bid_or_deselected_is_removed_silently():
    existing = _events()
    for overview in (_overview(col="quoted"), _overview()):
        changes, drop = plan_pending(overview, existing, [], NOW, True)
        assert changes == [] and drop == [existing[0]["id"]]


def test_vanished_and_earlier_are_reported():
    existing = _events()
    changes, drop = plan_pending({}, existing, [], NOW, True)
    assert [c.kind for c in changes] == ["gone"] and drop == []
    changes, _ = plan_pending(_overview(), existing, _events(due="2026-12-11"), NOW, True)
    assert [c.kind for c in changes] == ["earlier"]


def test_morning_summary_covers_weekend():
    assert "1 件" in morning_summary(_events(), NOW)
    assert morning_summary(_events(due="2026-12-15"), NOW) == ""
