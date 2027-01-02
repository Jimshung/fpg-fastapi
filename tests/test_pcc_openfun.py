"""openfun 備援：解析、限流、只新增不覆蓋、Telegram 註記。"""
import asyncio
import json
from datetime import date

import pytest

import app.scripts.run_pcc_archive as runmod
from app.services import pcc_openfun_client as mod
from app.services.pcc_http_client import PccWafBlockedError
from app.services.pcc_openfun_client import (
    OpenfunCase,
    OpenfunError,
    OpenfunRateLimitedError,
    OpenfunResult,
    PccOpenfunClient,
    parse_day_list,
    parse_tender,
)
from tests.test_pcc_catch_up import TODAY, _wire


def _item(filename, kind="財物變賣公告", day=20261218, unit="3.1", job="A1"):
    return {
        "filename": filename, "date": day, "unit_id": unit, "job_number": job,
        "unit_name": "機關", "brief": {"type": kind, "title": "廢鐵"},
    }


def _case(pk, day="2026-11-21", unit="3.1"):
    return OpenfunCase(pk, f"C{pk}", unit, "機關", "廢鐵一批", day)


def _detail(**kw):
    return {f"標案內容:{k}": v for k, v in kw.items()}


def test_day_list_keeps_only_asset_sales():
    cases = parse_day_list({"records": [
        _item("FAS-1-70022083"),
        _item("FAS-2-70022091", "財物變賣更正公告"),
        _item("FAR-1-5", "財物出租公告"),
        _item("BDM-1-71372054", "決標公告"),
    ]})
    assert [c.pk for c in cases] == ["70022083", "70022091"]
    assert cases[0].announce_date == "2026-12-18"
    assert cases[0].source_url.endswith("readOneAspamDetailOld?pk=70022083")


def test_tender_merges_correction_of_same_pk_only():
    full = _detail(截標時間="115/12/23 17:00", 開標時間="115/12/24 10:00",
                   底價金額="85元", 附加說明="舊\n說明", 聯絡人="杜")
    data = {"records": [
        {"filename": "FAS-2-9", "date": 20261218, "detail": _detail(附加說明="新說明", 聯絡人="")},
        {"filename": "FAS-1-9", "date": 20261217, "detail": full},
        {"filename": "FAS-1-8", "date": 20260821, "detail": _detail(開標地點="別案")},
    ]}
    rec = parse_tender(data, _case("9", "2026-12-18"))
    assert rec.tender_deadline == "2026-12-23T17:00:00+08:00"
    assert (rec.extra_notes, rec.contact, rec.reserve_price) == ("新說明", "杜", "85")
    assert rec.open_place == "" and rec.org_id == "3.1" and rec.status == "ok"


def test_tender_without_deadline_is_rejected():
    data = {"records": [{"filename": "FAS-2-9", "date": 1, "detail": _detail(附加說明="x")}]}
    with pytest.raises(OpenfunError, match="截止"):
        parse_tender(data, _case("9"))


def _client(monkeypatch, responses):
    sleeps, calls = [], []

    async def fake_sleep(sec):
        sleeps.append(sec)

    async def fake_request(path, params):
        calls.append((path, params))
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(mod.asyncio, "sleep", fake_sleep)
    c = PccOpenfunClient()
    c._request = fake_request
    return c, sleeps, calls


OK = (200, "", json.dumps({"records": []}))


def test_429_waits_then_succeeds(monkeypatch):
    c, sleeps, _ = _client(monkeypatch, [(429, "45", ""), OK])
    assert asyncio.run(c._get("x", {})) == {"records": []}
    assert sleeps == [3.0, 45.0]


def test_429_with_long_retry_after_stops_at_once(monkeypatch):
    c, _, calls = _client(monkeypatch, [(429, "3600", "")])
    with pytest.raises(OpenfunRateLimitedError):
        asyncio.run(c._get("x", {}))
    assert len(calls) == 1


def test_client_error_not_retried_and_bad_body_is(monkeypatch):
    c, _, calls = _client(monkeypatch, [(400, "", "")])
    with pytest.raises(OpenfunError, match="400"):
        asyncio.run(c._get("x", {}))
    assert len(calls) == 1
    c, _, calls = _client(monkeypatch, [(200, "", ""), asyncio.TimeoutError(), OK])
    assert asyncio.run(c._get("x", {})) == {"records": []}
    assert len(calls) == 3


def test_cloudflare_challenge_is_named_and_not_retried(monkeypatch):
    page = '<script src="https://challenges.cloudflare.com/x"></script>'
    c, _, calls = _client(monkeypatch, [(403, "", page)])
    with pytest.raises(OpenfunError, match="真人驗證"):
        asyncio.run(c._get("x", {}))
    assert len(calls) == 1


def test_fetch_stops_when_rate_limited(monkeypatch):
    c, _, calls = _client(monkeypatch, [(429, "", "")] * 3)
    cases = [_case("1", unit=""), _case("2"), _case("3")]
    result = asyncio.run(c.fetch_cases(cases))
    assert result.records == []
    assert [x.pk for x in result.unresolved] == ["1", "2", "3"]
    assert len(calls) == 3  # 第 2 筆限流後，第 3 筆沒有再請求


def test_list_keeps_latest_notice_per_pk(monkeypatch):
    def day(*items):
        return (200, "", json.dumps({"records": list(items)}))

    c, _, calls = _client(monkeypatch, [
        day(_item("FAS-1-9", day=20261217)),
        day(_item("FAS-2-9", "財物變賣更正公告", unit="")),
    ])
    cases = asyncio.run(c.list_cases(date(2026, 12, 17), date(2026, 12, 18)))
    assert [(x.pk, x.announce_date, x.unit_id) for x in cases] == [("9", "2026-12-18", "3.1")]
    assert [p["date"] for _, p in calls] == ["20261217", "20261218"]


# ---- 串接 run_pcc_archive ----
def _fallback(monkeypatch, listed, *, unresolved=(), fail=None):
    seen = {}

    class Fake:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def list_cases(self, start, end):
            seen["range"] = (start, end)
            if fail:
                raise fail
            return listed

        async def fetch_cases(self, cases):
            seen["fetched"] = [c.pk for c in cases]
            out = OpenfunResult()
            for c in cases:
                if c.pk in unresolved:
                    out.unresolved.append(c)
                else:
                    out.records.append(runmod_record(c))
            return out

    def runmod_record(c):
        from app.models.pcc_asset_record import PccAssetRecord
        return PccAssetRecord(pk=c.pk, case_no=c.case_no, tender_deadline="2026-12-01", status="ok")

    monkeypatch.setattr(runmod, "PccOpenfunClient", Fake)
    return seen


@pytest.mark.parametrize("error", [RuntimeError("無法開啟網址"), PccWafBlockedError("blocked")])
def test_fallback_adds_new_only_and_is_labelled(monkeypatch, tmp_path, error):
    def search():
        raise error

    calls, args = _wire(monkeypatch, tmp_path, search=search)
    listed = [_case("old", "2026-11-21"), _case("new"), _case("nodetail")]
    seen = _fallback(monkeypatch, listed, unresolved={"nodetail"})
    assert asyncio.run(runmod.run_pcc_archive(args)) == 0
    assert seen["range"] == (date(2026, 11, 15), TODAY)
    assert seen["fetched"] == ["new", "nodetail"]
    assert calls["upserted"] == ["new"] and calls["fetched"] == []
    text = (tmp_path / "d.txt").read_text()
    assert "openfun 備援" in text and "可能有缺案" in text
    assert runmod.CHROME_BACKUP_HINT in text
    assert "Cnodetail" in text and "Cold" in text  # 缺明細、已歸檔但有更正


def test_fallback_failure_keeps_original_exit_code(monkeypatch, tmp_path):
    def blocked():
        raise PccWafBlockedError("blocked")

    calls, args = _wire(monkeypatch, tmp_path, search=blocked)
    _fallback(monkeypatch, [], fail=OpenfunError("openfun HTTP 503"))
    assert asyncio.run(runmod.run_pcc_archive(args)) == runmod.WAF_EXIT_CODE
    text = (tmp_path / "d.txt").read_text()
    assert "WAF" in text and "備援也失敗" in text and calls["upserted"] == []
    assert runmod.CHROME_BACKUP_HINT in text
    assert "Notion 目前最新公告日：2026-11-18" in text


def test_fallback_with_no_usable_detail_counts_as_failure(monkeypatch, tmp_path):
    def down():
        raise RuntimeError("down")

    _, args = _wire(monkeypatch, tmp_path, search=down)
    _fallback(monkeypatch, [_case("new")], unresolved={"new"})
    assert asyncio.run(runmod.run_pcc_archive(args)) == 1


def test_fallback_not_used_when_pcc_works(monkeypatch, tmp_path):
    _, args = _wire(monkeypatch, tmp_path, search=lambda: [])
    seen = _fallback(monkeypatch, [])
    assert asyncio.run(runmod.run_pcc_archive(args)) == 0
    assert seen == {} and "openfun" not in (tmp_path / "d.txt").read_text()


@pytest.mark.parametrize(
    "error, quiet",
    [
        (runmod.PccUnreachableError("連不上"), True),
        (PccWafBlockedError("blocked"), True),
        (RuntimeError("別的錯"), False),
    ],
)
def test_quiet_only_when_pcc_cannot_be_reached(monkeypatch, tmp_path, error, quiet):
    def search():
        raise error

    _, args = _wire(monkeypatch, tmp_path, search=search)
    _fallback(monkeypatch, [], fail=OpenfunError("openfun HTTP 503"))
    output = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert asyncio.run(runmod.run_pcc_archive(args)) != 0
    assert (output.exists() and "quiet=true" in output.read_text()) is quiet
