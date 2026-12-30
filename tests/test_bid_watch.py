import argparse
import asyncio

from app.services.bid_watch import case_message, due_today, parse_ranks, round_message


def test_parse_ranks():
    # 台塑網報價單的實際結構（2026-12-31 比對）：數字在另一個 font 裡，前面有換行與 tab
    line = (
        '<div align="right"><b>\n\t\t<font color="blue" size="2">目前本項網路競標單價排行:</font>\n'
        '\t\t<font color="red" size="2">\n\t\t{}</font></b></div>'
    )
    assert parse_ranks(line.format(1) + line.format(12)) == ["1", "12"]
    assert parse_ranks("<td>不含稅單價 100</td><!-- 網路競標單價排行: 3 -->") == []


def test_due_today_needs_quoted():
    assert due_today({"due": "2026-12-15", "state": "已報價"}, "2026-12-15")
    assert not due_today({"due": "2026-12-15", "state": "已檢視"}, "2026-12-15")
    assert not due_today({"due": "2026-12-16", "state": "已報價"}, "2026-12-15")


def test_case_message():
    case = {
        "id": "02-AAAAAA", "due_time": "17:30:00",
        "quote": {"items": [{"amount": 1000.0}, {"amount": 250.5}, {"amount": None}]},
    }
    text = case_message(case, ["2"], "17:00:00", ["1"])
    assert "NT$ 1,250（2 項）" in text
    assert "17:00:00 → 17:30:00" in text
    assert "排行變動：1 → 2" in text and "第 2" in text
    assert "讀不到" in case_message(case, [])
    assert "沒有已報價" in round_message("16:00", [])


from datetime import datetime, timedelta, timezone

from app.services.bid_watch import rank_changes, report_all, watch_start, window_end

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
    assert next_slot(t(16, 57), 10, [t(17, 0)]) == t(17, 0)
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


def test_rank_changes_noon_then_only_on_change():
    case = {"id": "02-X", "cnt": "01", "due": "2026-12-15", "due_time": "17:00:00", "state": "已報價"}
    at = lambda h: datetime(2026, 12, 15, h, 0, tzinfo=TPE)  # noqa: E731
    ranks = {("02-X", "01"): ["1"]}

    assert rank_changes([], _overview(case), ranks, at(11)) == []
    assert rank_changes([], _overview(case), ranks, at(16)) == []
    [first] = rank_changes([], _overview(case), ranks, at(12))
    assert "第 1" in first.message
    [same] = rank_changes([first.event], _overview(case), ranks, at(13))
    assert same.message == "" and same.event == first.event
    [worse] = rank_changes([same.event], _overview(case), {("02-X", "01"): ["2"]}, at(14))
    assert "排行變動：1 → 2" in worse.message


def test_extension_window():
    due = datetime(2026, 12, 15, 17, 0, tzinfo=TPE)
    assert window_end(due) == window_end(due.replace(hour=18)) == due.replace(hour=18)
    assert report_all(due, due.replace(second=40))
    assert not report_all(due.replace(hour=18), due.replace(minute=10))
    assert watch_start(_overview(_case("17:00:00")), due.replace(minute=30)) == "17:30"


def test_watcher_reports_all_until_close_then_only_changes(monkeypatch):
    for k in ("FPG_USERNAME", "FPG_PASSWORD"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("LOGIN_URL", "https://example.com/")
    from app.scripts import run_bid_watch as watch

    class Clock(datetime):
        current = datetime(2026, 12, 15, 16, 7, tzinfo=TPE)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    class Fpg:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def login(self):
            pass

    async def cases(fpg, today):
        case = {"id": "02-X", "cnt": "01", "due": today, "due_time": "17:00:00"}
        return [(case, ["2" if Clock.current.strftime("%H:%M") >= "17:30" else "1"])]

    async def sleep(seconds):
        Clock.current += timedelta(seconds=seconds)

    sent = []

    async def send(text):
        sent.append(Clock.current.strftime("%H:%M"))

    monkeypatch.setattr(watch, "datetime", Clock)
    monkeypatch.setattr(watch.asyncio, "sleep", sleep)
    monkeypatch.setattr(watch, "FpgHttpClient", Fpg)
    monkeypatch.setattr(watch, "watched_cases", cases)
    monkeypatch.setattr(watch, "send_telegram", send)
    monkeypatch.setattr(watch.settings, "TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setattr(watch.settings, "TELEGRAM_CHAT_ID", "x")
    args = argparse.Namespace(start="16:00", every=10, once=False, dry_run=False, login_retries=1)
    assert asyncio.run(watch.run(args)) == 0
    assert sent == ["16:07", "16:10", "16:20", "16:30", "16:40", "16:50", "17:00", "17:30"]
