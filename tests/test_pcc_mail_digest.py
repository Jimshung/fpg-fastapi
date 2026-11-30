"""PCC 公告信：版面、時間換算、寄送與標記。"""
import asyncio
from datetime import datetime

from app.scripts import run_mail_digest as script
from app.services import notion_mail_source as source
from app.services.pcc_mail_digest import (
    PccMailCase,
    clip_name,
    pcc_subject,
    render_pcc,
    sort_pcc_cases,
    split_when,
)


def _case(name, deadline, **kwargs):
    return PccMailCase(
        page_id=f"id-{name}",
        name=name,
        announce_date="2026-11-30",
        deadline=deadline,
        **kwargs,
    )


def test_split_when_converts_to_taipei():
    assert split_when("2026-12-07T01:00:00.000Z") == ("2026-12-07", "09:00")
    assert split_when("2026-12-07T17:00:00.000+08:00") == ("2026-12-07", "17:00")
    assert split_when("2026-12-07") == ("2026-12-07", "")
    assert split_when("") == ("", "")


def test_sort_by_deadline_time_and_unknown_last():
    cases = [
        _case("無截止", ""),
        _case("晚", "2026-12-07T17:00:00+08:00"),
        _case("早", "2026-12-07T09:00:00+08:00"),
    ]
    assert [c.name for c in sort_pcc_cases(cases)] == ["早", "晚", "無截止"]


def test_overview_clips_name_but_card_keeps_full_name():
    name = "甲" * 40
    assert clip_name(name) == "甲" * 29 + "…"
    body, plain = render_pcc([_case(name, "2026-12-07")])
    assert "甲" * 29 + "…" in body
    assert name in body and name in plain


def test_render_price_year_links_and_escaping():
    cases = [
        _case("A<b>", "2026-12-07T09:00:00+08:00", reserve_price="75"),
        _case(
            "B",
            "2027-01-11T17:00:00+08:00",
            open_time="2027-01-12T10:00:00+08:00",
            source_url="https://example.invalid/a?x=1&y=2",
        ),
    ]
    body, plain = render_pcc(cases)
    assert "<b>75</b>" in body and "底價 <b>未列</b>" in body
    assert "2027/01/11" in body and "2026/12/07" not in body
    assert "01/11<br>" in body
    assert "A&lt;b&gt;" in body
    assert "x=1&amp;y=2" in body
    assert "截止 17:00・開標 01/12 10:00" in plain


def test_subject():
    sent_at = datetime(2026, 11, 30, 8, 5)
    assert pcc_subject([_case("A", "")], sent_at) == "【PCC 11/30】1 案公告 08:05"


def _page(page_id):
    def text(value, kind="rich_text"):
        return {"type": kind, kind: [{"plain_text": value}]}

    return {
        "id": page_id,
        "url": "https://example.invalid/page",
        "properties": {
            "財物名稱": text(f"財物 {page_id}"),
            "公告日期": {"type": "date", "date": {"start": "2026-11-30"}},
            "來源 URL": {"type": "url", "url": "https://example.invalid/src"},
        },
    }


def test_pcc_flow_uses_pcc_settings_and_marks_after_send(monkeypatch, tmp_path):
    marked, queries, sent = [], [], []

    class Notion:
        database_id = "db"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def ensure_schema(self):
            return {}

    async def exists(notion):
        return True

    async def pages(notion, query):
        queries.append(query)
        return [_page("p1"), _page("p2")]

    async def mark(notion, page_id, sent_at):
        marked.append(page_id)

    for name, value in [
        ("GMAIL_ADDRESS", "a@example.com"),
        ("GMAIL_APP_PASSWORD", "pw"),
        ("MAIL_TO", "b@example.com"),
        ("MAIL_START_DATE", None),
        ("PCC_MAIL_START_DATE", "2026-12-01"),
    ]:
        monkeypatch.setattr(script.settings, name, value)
    monkeypatch.setattr(script, "PccNotionArchiveService", Notion)
    monkeypatch.setattr(source, "has_sent_property", exists)
    monkeypatch.setattr(source, "query_pages", pages)
    monkeypatch.setattr(source, "mark_sent", mark)
    monkeypatch.setattr(script, "send_message", lambda m, **kw: sent.append(m))

    args = script.parse_args(["--source", "pcc"])
    assert asyncio.run(script.run_mail_digest(args, tmp_path)) == 0
    assert len(sent) == 1
    assert marked == ["p1", "p2"]
    assert {"property": "公告日期", "date": {"on_or_after": "2026-12-01"}} in queries[
        0
    ]["and"]


def test_pcc_without_start_date_does_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(script.settings, "PCC_MAIL_START_DATE", None)
    monkeypatch.setattr(script.settings, "MAIL_START_DATE", "2026-11-30")
    args = script.parse_args(["--source", "pcc", "--dry-run"])
    assert asyncio.run(script.run_mail_digest(args, tmp_path)) == 2
