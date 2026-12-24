from datetime import datetime

from app.services.bid_calendar import TAIPEI
from app.services.pcc_calendar import is_pcc, pcc_event, plan_pcc

NOW = datetime(2026, 12, 24, 9, 0, tzinfo=TAIPEI)


def _page(deadline="2026-12-28T07:30:00.000+00:00", place="第一會議室"):
    def rich(text):
        return {"type": "rich_text", "rich_text": [{"plain_text": text}]}

    def date(value):
        return {"type": "date", "date": {"start": value}}

    return {"id": "page-1", "url": "https://notion.example/p1", "properties": {
        "標案案號": {"type": "title", "title": [{"plain_text": "A01"}]},
        "財物名稱": rich("報廢車輛"),
        "開標地點": rich(place),
        "截止投標": date(deadline),
        "開標時間": date("2026-12-29T10:00:00.000+08:00"),
    }}


def test_event_uses_taipei_time_and_carries_opening_info():
    event = pcc_event(_page())
    assert event["end"]["dateTime"] == "2026-12-28T15:30:00+08:00"
    assert event["location"] == "第一會議室"
    assert "開標時間：12/29 10:00" in event["description"]
    assert is_pcc(event)


def test_date_only_deadline_is_start_of_day():
    event = pcc_event(_page(deadline="2026-12-28"))
    assert event["end"]["dateTime"] == "2026-12-28T00:00:00+08:00"
    assert "12/28（未列時間）" in event["description"]


def test_new_unchanged_and_changed():
    event = pcc_event(_page())
    assert [c.kind for c in plan_pcc([], [event], NOW)[0]] == ["new"]
    assert plan_pcc([event], [event], NOW) == ([], [])
    changes, _ = plan_pcc([event], [pcc_event(_page(deadline="2026-12-25T17:00:00+08:00"))], NOW)
    assert changes[0].kind == "earlier" and changes[0].message
    changes, _ = plan_pcc([event], [pcc_event(_page(place="第二會議室"))], NOW)
    assert [(c.kind, c.message) for c in changes] == [("updated", "")]


def test_unticked_is_removed_but_past_events_stay():
    future, past = pcc_event(_page()), pcc_event(_page(deadline="2026-12-20"))
    assert plan_pcc([future], [], NOW) == ([], [future["id"]])
    assert plan_pcc([past], [], NOW) == ([], [])
