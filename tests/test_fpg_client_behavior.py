"""FpgHttpClient 的行為：記錄實際送出的請求。只透過公開類別，拆檔前後都要通過。"""
import asyncio

import pytest

from app.models.case_record import CaseRecord
from app.services.fpg_contract_parser import ContractRow
from app.services.fpg_http_client import FpgHttpClient

PDF = b"%PDF-1.4 x"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def _sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", _sleep)


def fake_global(monkeypatch, method, name, value):
    """替換某個方法所在模組裡的名稱（不管方法被放在哪個檔案）。"""
    monkeypatch.setitem(getattr(FpgHttpClient, method).__globals__, name, value)


class _Resp:
    def __init__(self, body, status=200):
        self.body, self.status = body, status

    async def read(self):
        return self.body

    async def text(self, **_):
        return self.body.decode()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, body=PDF, status=200):
        self.body, self.status, self.gets, self.posts = body, status, [], []

    def get(self, url, **_):
        self.gets.append(url)
        return _Resp(self.body, self.status)

    def post(self, url, data=None, **_):
        self.posts.append(data)
        return _Resp(self.body, self.status)


class Client(FpgHttpClient):
    def __init__(self, pages=(), session=None, **kwargs):
        super().__init__(captcha_service=object(), **kwargs)
        self.pages = list(pages)
        self.forms, self.got = [], []
        self._session = session or _Session()

    async def _get(self, url, **kwargs):
        self.got.append(url)
        return self.pages.pop(0) if self.pages else ""

    async def _post_form(self, url, data, *, referer):
        self.forms.append(dict(data))
        return self.reply(data)

    def reply(self, data):
        return ""


def row(**over):
    base = dict(cntrbno="C-01", cntrno="C", company="x", batch="1", notice_date="2026-01-01",
                viewed=True, vendor_signed="", fpg_signed="", blocid="B", dpid="D",
                ntidat="20260101", pdf_name="a.pdf")
    return ContractRow(**{**base, **over})


# ── 合約 ──
def test_unviewed_contract_never_opens_detail():
    client = Client()
    docs = run(client.download_contract_docs(row(viewed=False)))
    assert list(docs) == ["signed"]
    assert client.forms == [] and client._session.posts == []


def test_viewed_contract_downloads_three_reports_only():
    client = Client()
    fake = '<input type="hidden" name="cntrbno" value="C-01">'
    client.reply = lambda data: fake
    docs = run(client.download_contract_docs(row()))
    assert set(docs) == {"signed", "contract", "remit", "safety"}
    assert [f["BTN"] for f in client.forms] == ["goList", "goDtl"]
    assert [(p["BTN"], p["flnm_num"]) for p in client._session.posts] == [
        ("goReport", "1"), ("goReport", "3"), ("goReport", "4")]


def test_contract_detail_mismatch_downloads_nothing_more():
    client = Client()
    docs = run(client.download_contract_docs(row(pdf_name="")))
    assert docs == {} and client._session.posts == []


def test_non_pdf_response_is_dropped():
    client = Client(session=_Session(body=b"<html>"))
    assert run(client.download_contract_docs(row(viewed=False))) == {}


@pytest.mark.parametrize("deep", [False, True])
def test_fetch_contracts_only_lists(deep):
    page = 'FROMJSP value=FJ202X <a onclick="goListWithStatus(document.thisform,\'B\',\'D\',\'Y\')">'
    client = Client(pages=[page] + [page] * 200)
    assert run(client.fetch_contracts(deep=deep)) == []
    assert {f["BTN"] for f in client.forms} == {"goList"}
    kinds = [f["srh_kd"] for f in client.forms]
    assert kinds.count("bysts") == 2
    assert (kinds.count("bydate") > 20) is deep


def test_fetch_contracts_fails_loudly_on_unknown_page():
    with pytest.raises(RuntimeError):
        run(Client(pages=["<html>"]).fetch_contracts())


# ── 認領（會寫入台塑網） ──
def claim_setup(monkeypatch, items, pages=1):
    fake_global(monkeypatch, "claim_unselected_cases", "parse_bulletin_total_pages", lambda h: pages)
    fake_global(monkeypatch, "claim_unselected_cases", "parse_bulletin_itemnum", lambda h: "9")
    fake_global(monkeypatch, "claim_unselected_cases", "parse_bulletin_claim_items", lambda h: items)
    return Client(session=_Session(body=b"ok"))


def test_claim_without_allowed_keys_sends_nothing(monkeypatch):
    client = claim_setup(monkeypatch, [("b", "T1", "01")])
    assert run(client.claim_unselected_cases("a", "b", allowed_keys=set())) == []
    assert client.got == [] and client.forms == [] and client._session.posts == []


def test_claim_only_allowed_dedupes_and_batches(monkeypatch):
    items = [("b", "T1", "01"), ("b", "T2", "01"), ("b", "T3", "01"), ("b", "NO", "01")]
    client = claim_setup(monkeypatch, items, pages=2)  # 兩頁回傳同樣案件
    allowed = {("T1", "01"), ("T2", "01"), ("T3", "01")}
    claimed = run(client.claim_unselected_cases("a", "b", allowed_keys=allowed, batch_size=2))
    assert claimed == items[:3]
    assert [f["BTN"] for f in client.forms] == ["goList", "goPage"]
    sent = [[v for k, v in form if k == "item"] for form in client._session.posts]
    assert sent == [["b,T1,01", "b,T2,01"], ["b,T3,01"]]
    assert all(("BTN", "goSave") in form for form in client._session.posts)


def test_claim_nothing_matching_does_not_submit(monkeypatch):
    client = claim_setup(monkeypatch, [("b", "NO", "01")])
    assert run(client.claim_unselected_cases("a", "b", allowed_keys={("T1", "01")})) == []
    assert client._session.posts == []


def test_claim_http_error_raises(monkeypatch):
    client = claim_setup(monkeypatch, [("b", "T1", "01")])
    client._session = _Session(body=b"x", status=500)
    with pytest.raises(RuntimeError):
        run(client.claim_unselected_cases("a", "b", allowed_keys={("T1", "01")}))


# ── 唯讀查詢 ──
def test_fetch_history_queries_quoted_then_missed():
    client = Client()
    out = run(client.fetch_history(days=10))
    assert [f["radiostatus"] for f in client.forms] == ["1", "2"]
    assert out["quoted"] == [] and out["missed"] == [] and out["missedByMonth"] == {}


def test_fetch_wins_never_opens_notice_detail():
    link = "<a href=\"javascript:goListWithStatus(document.f,'B','unseen')\">1</a>"
    client = Client(pages=[link, "", link, ""])
    assert run(client.fetch_wins()) == []
    assert [f["BTN"] for f in client.forms] == ["goList", "goList"]


def test_overview_raises_when_table_missing():
    with pytest.raises(RuntimeError):
        run(Client().fetch_bid_overview())


# ── 公告與案件明細 ──
def test_bulletin_search_pages_and_dedupes(monkeypatch):
    name = "search_bulletin_by_announce_date"
    fake_global(monkeypatch, name, "parse_bulletin_cases", lambda h: [])
    fake_global(monkeypatch, name, "parse_bulletin_case_keys", lambda h: [("T1", "01")])
    fake_global(monkeypatch, name, "parse_bulletin_total_pages", lambda h: 3)
    fake_global(monkeypatch, name, "parse_bulletin_itemnum", lambda h: "5")
    client = Client()
    records = run(client.search_bulletin_by_announce_date("2026/01/01", "2026/01/02"))
    assert [r.case_key for r in records] == ["T1/01"] and records[0].source_url
    assert [(f["BTN"], f["page"]) for f in client.forms] == [("goList", "1"), ("goPage", "2"), ("goPage", "3")]


def test_enrich_tries_both_channels_then_marks_shell():
    client = Client()
    record = run(client.enrich_case(CaseRecord(tndsalno="T1", inqcnt="01")))
    assert record.status == "error" and len(client.forms) == 2
    assert [f["BTN"] for f in client.forms] == ["goList", "goList"]


def test_download_zip_accepts_only_zip(tmp_path):
    good = Client(session=_Session(body=b"PK123"), download_dir=tmp_path)
    assert run(good.download_zip("/a.zip", "T1")).read_bytes() == b"PK123"
    bad = Client(session=_Session(body=b"<html>"), download_dir=tmp_path)
    assert run(bad.download_zip("/a.zip", "T2")) is None
    assert not (tmp_path / "T2.ZIP").exists()


def test_fetch_cases_keeps_order():
    class Fake(Client):
        async def enrich_case(self, base):
            return base

    bases = [CaseRecord(tndsalno=str(i), inqcnt="01") for i in range(3)]
    assert run(Fake().fetch_cases(bases)) == bases
