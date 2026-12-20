"""零筆必須有證據：維護頁、空白頁、改版不可當成「今日無新案」。"""
import asyncio

import pytest

import app.scripts.run_pcc_archive as runmod
from app.services.pcc_http_client import PccHttpClient, PccUnexpectedPageError
from app.services.pcc_parser import is_confirmed_empty
from tests.test_pcc_catch_up import _wire

# 依 2026-12-21 實際頁面：結果表格＋頁尾筆數
EMPTY = """<table id="displayTagTableId"><tr><th>項次</th><th>機關名稱</th></tr>
<tr><td colspan="7">查無任何資料</td></tr></table>
【第一頁/上一頁】 1 【下一頁/最後一頁】共有 <span>0</span> 筆資料"""
# 查詢首頁也有「查詢結果」「筆資料」字樣，但沒有查過
INDEX_PAGE = "<a>查詢結果</a> 查詢請至少輸入一筆資料 一頁顯示 100 筆資料"
MAINTENANCE = "<html><title>系統維護</title><h1>系統維護中，請稍後再試</h1></html>"
ROW = """<tr><td>1</td><td>甲機關</td><td>A-1</td><td>1</td><td>廢鐵</td>
<td>115/12/21</td><td><a onclick="formViewNew(70022116,1)">檢視</a></td></tr>"""


def _collect(html, status=200):
    client = PccHttpClient(proxy_url="", request_pause=0)
    return asyncio.run(client._collect_pages(html, "t", status=status))


@pytest.mark.parametrize("html", [
    EMPTY,
    "<td>查無任何資料</td>",
    "共有 <b>0</b> 筆資料",
])
def test_real_empty_result_is_accepted(html):
    assert is_confirmed_empty(html)
    assert _collect(html) == []


@pytest.mark.parametrize("html", ["", "<html></html>", INDEX_PAGE, MAINTENANCE])
def test_unrecognised_page_is_not_zero(html):
    with pytest.raises(PccUnexpectedPageError, match="無法確認"):
        _collect(html)


def test_total_without_parsable_rows_is_an_error():
    with pytest.raises(PccUnexpectedPageError, match="標示 17 筆"):
        _collect("<table><tr><td>新版面</td></tr></table>共有 17 筆資料")


def test_ten_is_not_mistaken_for_zero():
    assert not is_confirmed_empty("共有 10 筆資料")


def test_http_error_is_not_zero_even_with_marker():
    with pytest.raises(PccUnexpectedPageError, match="HTTP 503"):
        _collect(EMPTY, status=503)


def test_rows_are_still_parsed():
    assert [r.pk for r in _collect(f"<table>{ROW}</table>共有 1 筆資料")] == ["70022116"]


def test_run_reports_failure_instead_of_no_new_cases(monkeypatch, tmp_path):
    def unexpected():
        raise PccUnexpectedPageError("PCC 回應不是可辨識的查詢結果")

    _, args = _wire(monkeypatch, tmp_path, search=unexpected)

    async def no_fallback(*a, **kw):
        raise RuntimeError("openfun down")

    monkeypatch.setattr(runmod, "collect_fallback", no_fallback)
    assert asyncio.run(runmod.run_pcc_archive(args)) == 1
    text = (tmp_path / "d.txt").read_text()
    assert "❌" in text and "可辨識" in text and "無新案" not in text
