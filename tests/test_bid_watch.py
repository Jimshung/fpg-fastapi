import argparse
import asyncio

from app.services.bid_watch import case_message, due_today, ranking_snippets, round_message


def test_ranking_snippets_none():
    assert ranking_snippets("<td>報價明細</td><td>不含稅單價 100</td>") == []


def test_ranking_snippets_found_and_merged():
    html = "<tr><td>目前排名</td><td>第 2 名</td><td>目前最高價</td><td>310,000</td></tr><script>排名</script>"
    out = ranking_snippets(html)
    assert len(out) == 1
    assert "第 2 名" in out[0] and "310,000" in out[0]


def test_due_today_needs_quoted():
    assert due_today({"due": "2026-12-15", "state": "已報價"}, "2026-12-15")
    assert not due_today({"due": "2026-12-15", "state": "已檢視"}, "2026-12-15")
    assert not due_today({"due": "2026-12-16", "state": "已報價"}, "2026-12-15")


def test_case_message():
    case = {
        "id": "02-AAAAAA", "due_time": "17:30:00",
        "quote": {"items": [{"amount": 1000.0}, {"amount": 250.5}, {"amount": None}]},
    }
    text = case_message(case, [], previous_due="17:00:00")
    assert "NT$ 1,250（2 項）" in text
    assert "17:00:00 → 17:30:00" in text
    assert "沒有排名" in text
    assert "沒有已報價" in round_message("16:00", [])


from datetime import datetime, timedelta, timezone

from app.services.bid_watch import watch_start

TPE = timezone(timedelta(hours=8))


def _overview(*cases):
    return {"cmp": {"cases": list(cases)}}


def _case(due_time, state="已報價", due="2026-12-15"):
    return {"id": "02-X", "due": due, "due_time": due_time, "state": state}


def test_watch_start_within_lead():
    now = datetime(2026, 12, 15, 15, 0, tzinfo=TPE)
    assert watch_start(_overview(_case("17:00:00")), now) == "16:00"
    # 已進入 60 分鐘內：立刻開始
    assert watch_start(_overview(_case("15:30:00")), now) == "15:00"


def test_watch_start_ignores_far_unquoted_and_past():
    now = datetime(2026, 12, 15, 15, 0, tzinfo=TPE)
    assert watch_start(_overview(_case("17:30:00")), now) == ""
    assert watch_start(_overview(_case("16:00:00", state="已檢視")), now) == ""
    assert watch_start(_overview(_case("14:00:00")), now) == ""
    assert watch_start(_overview(_case("16:00:00", due="2026-12-16")), now) == ""
    assert watch_start({}, now) == ""


def test_next_slot(monkeypatch):
    for k in ("FPG_USERNAME", "FPG_PASSWORD"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("LOGIN_URL", "https://example.com/")
    from app.scripts.run_bid_watch import next_slot

    t = lambda h, m: datetime(2026, 12, 15, h, m, tzinfo=TPE)  # noqa: E731
    assert next_slot(t(16, 0), 10, [t(17, 0)]) == t(16, 10)
    assert next_slot(t(17, 0), 10, [t(17, 0)]) is None  # 17:10 已超過截止＋寬限
    assert next_slot(t(16, 55), 10, [t(17, 0)]) == t(17, 5)
    # 下一案還早：睡到它的時段，但最多 30 分鐘
    assert next_slot(t(10, 0), 10, [t(11, 0)]) == t(10, 10)
    assert next_slot(t(10, 0), 10, [t(13, 0)]) == t(10, 30)
    assert next_slot(t(11, 40), 10, [t(13, 0)]) == t(12, 0)
    assert next_slot(t(16, 0), 10, []) is None


def test_failed_first_round_retries_after_one_interval(monkeypatch):
    for k in ("FPG_USERNAME", "FPG_PASSWORD"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("LOGIN_URL", "https://example.com/")
    from app.scripts import run_bid_watch as watch

    class Clock(datetime):
        current = datetime(2026, 12, 15, 15, 0, tzinfo=TPE)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    async def sleep(seconds):
        Clock.current += timedelta(seconds=seconds)

    rounds = []

    async def one_round(args, dues):
        rounds.append(Clock.current.strftime("%H:%M"))
        if len(rounds) == 1:
            raise RuntimeError("login")
        return []

    monkeypatch.setattr(watch, "datetime", Clock)
    monkeypatch.setattr(watch.asyncio, "sleep", sleep)
    monkeypatch.setattr(watch, "one_round", one_round)
    args = argparse.Namespace(start="00:00", every=10, once=False, dry_run=True)
    assert asyncio.run(watch.run(args)) == 0
    assert rounds == ["15:00", "15:10"]
