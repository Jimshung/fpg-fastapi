"""翻頁取不齊時要拆日期範圍重查，不能默默少案。"""
import asyncio
from datetime import date, timedelta

import pytest

from app.models.pcc_asset_record import PccAssetRecord
from app.services.pcc_http_client import PccHttpClient, PccIncompleteSearchError


def rec(pk, day):
    return PccAssetRecord(pk=str(pk), case_no=f"C{pk}", announce_date=day.isoformat())


def fake_pcc(monkeypatch, cases, *, drop_over=100, broken_day=None):
    """模擬 PCC：範圍內超過 drop_over 筆時只回傳前 drop_over-3 筆（翻頁擠掉 3 筆）。"""
    client = PccHttpClient(proxy_url="", request_pause=0)
    calls = []

    async def search(*, label, rows_per_page, **dates):
        begin = dates.get("notice_begin") or dates["dead_begin"]
        end = dates.get("notice_end") or dates["dead_end"]
        a = date(*map(int, begin.split("/")))
        b = date(*map(int, end.split("/")))
        calls.append((a, b))
        hit = [r for r in cases if a <= date.fromisoformat(r.announce_date) <= b]
        client.last_search_total = len(hit)
        if len(hit) > drop_over or (broken_day and a == b == broken_day):
            return hit[:-3]
        return hit

    monkeypatch.setattr(client, "_search", search)
    return client, calls


def days(start, n, per_day):
    return [rec(70000000 + i * 100 + j, start + timedelta(days=i))
            for i in range(n) for j in range(per_day)]


START = date(2026, 12, 7)


def test_complete_result_needs_single_search(monkeypatch):
    cases = days(START, 5, 10)
    client, calls = fake_pcc(monkeypatch, cases)
    got = asyncio.run(client.search_by_announce_date(START, START + timedelta(days=4)))
    assert len(got) == 50 and len(calls) == 1


def test_short_result_is_split_until_complete(monkeypatch):
    cases = days(START, 15, 11)  # 165 筆，像 12/7~12/21
    client, calls = fake_pcc(monkeypatch, cases)
    got = asyncio.run(client.search_by_announce_date(START, START + timedelta(days=14)))
    assert sorted(r.pk for r in got) == sorted(r.pk for r in cases)
    assert len({r.pk for r in got}) == len(got)
    assert len(calls) == 3  # 全範圍 + 兩個半段


def test_deadline_search_is_split_too(monkeypatch):
    cases = days(START, 15, 11)
    client, _ = fake_pcc(monkeypatch, cases)
    got = asyncio.run(client.search_by_tender_deadline(START, START + timedelta(days=14)))
    assert len(got) == 165


def test_single_day_still_short_raises(monkeypatch):
    bad = START + timedelta(days=2)
    client, _ = fake_pcc(monkeypatch, days(START, 4, 10), broken_day=bad)
    with pytest.raises(PccIncompleteSearchError, match="標示 10 筆，只取得 7 筆"):
        asyncio.run(client.search_by_announce_date(bad, bad))


def test_unknown_total_is_left_alone(monkeypatch):
    client, calls = fake_pcc(monkeypatch, days(START, 2, 5))
    orig = client._search

    async def no_total(**kw):
        out = await orig(**kw)
        client.last_search_total = None
        return out

    monkeypatch.setattr(client, "_search", no_total)
    got = asyncio.run(client.search_by_announce_date(START, START + timedelta(days=1)))
    assert len(got) == 10 and len(calls) == 1
