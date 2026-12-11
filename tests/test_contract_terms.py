"""合約履約期限／匯款資訊：文字解析、Notion 欄位去重、網頁清單（不連網）。"""
import asyncio
from types import SimpleNamespace

from app.services.contract_terms import (
    format_terms,
    parse_remit,
    parse_term,
    parse_terms,
    parse_terms_value,
    roc_to_iso,
)
from app.services.fpg_contract_parser import ContractRow
from app.services.notion_contract_record import (
    TERMS_PROPERTY,
    merged_terms_value,
    needs_terms,
    recorded_terms,
    sync_extras,
    sync_terms,
)
from app.services.site_data import contract_items

CONTRACT_TEXT = """
合約期限       一一五年十一月十七日        至 一一六年 五月廿八日      止 付款方法 乙方應於提貨前以匯款方式預繳足額貨款予甲方
"""
REMIT_NO_CUR = """
收款公司代號及名稱     收款銀行      匯款代收帳號          合約金額           合約(含稅)總額
02            華南銀行      987582000866   180,000 元          189,000 元
"""
REMIT_CUR = """
 收款公司代號及名稱 收款銀行                            匯款代收帳號              幣別            合約金額         合約(含稅)總額
 03              華南銀行(民生或潭美分行)             987593201047        NTD元          21,300   元   22,365
"""


def test_roc_dates_with_chinese_numerals():
    assert roc_to_iso("一一五", "十一", "十七") == "2026-11-17"
    assert roc_to_iso("一一六", "五", "廿八") == "2027-05-28"
    assert roc_to_iso("115", "6", "30") == "2026-06-30"
    assert roc_to_iso("一一六", "十", "卅") == "2027-10-30"
    assert roc_to_iso("一一六", "十三", "一") == ""  # 月份不合理


def test_parse_term_reads_start_and_end():
    assert parse_term(CONTRACT_TEXT) == ("2026-11-17", "2027-05-28")
    assert parse_term("沒有期限") == ("", "")


def test_parse_remit_both_layouts():
    assert parse_remit(REMIT_NO_CUR) == {
        "bank": "華南銀行", "account": "987582000866", "amount": "180000", "total": "189000", "currency": "NTD"}
    assert parse_remit(REMIT_CUR)["total"] == "22365"
    assert parse_remit(REMIT_CUR)["account"] == "987593201047"
    assert parse_remit("") == {}


def test_parse_remit_bank_only_in_note():
    text = """
     (一)台幣(交易幣別為NTD案件，請預先至各地金融機構辦理匯款(收款銀行：華南銀行民生、潭美分行)。
     (二)外幣(交易幣別非為NTD)案件，請預先至各地金融機構辦理匯款(收款銀行：                         銀行)。
收款公司代號及名稱            匯款代收帳號               幣別             合約金額               合約(含稅)總額
XJ                   989833200044         NTD            2,550   元          2,678   元
"""
    assert parse_remit(text) == {
        "bank": "華南銀行", "account": "989833200044", "amount": "2550", "total": "2678", "currency": "NTD"}


def test_parse_remit_no_bank_no_currency_columns():
    text = """（收款銀行
  ：華南銀行民生、潭美分行），該匯款金額
收款公司代號及名稱     匯款代收帳號               合約金額          合約(含稅)總額
 02           987582000866         181,500元         190,575元
"""
    assert parse_remit(text) == {
        "bank": "華南銀行", "account": "987582000866", "amount": "181500", "total": "190575", "currency": "NTD"}


def test_terms_value_roundtrip_and_unreadable():
    terms = parse_terms(CONTRACT_TEXT, REMIT_NO_CUR)
    assert terms and terms.end == "2027-05-28" and terms.total == "189000"
    assert parse_terms_value(format_terms(terms)) == terms
    assert format_terms(parse_terms("", "")) == "-" and parse_terms_value("-") is None


def _page(**props):
    def rich(text):
        return {"type": "rich_text", "rich_text": [{"plain_text": text}]}
    return {"id": "p1", "url": "https://notion.so/x", "properties": {k: rich(v) for k, v in props.items()}}


def test_needs_terms_only_when_unrecorded_and_readable():
    signed = ContractRow("XJ-US0180-01-00", "US0180", "XJ", "00", "2026-11-11", fpg_signed="2026-11-12 10:00:00")
    unseen = ContractRow("XJ-US0181-01-00", "US0181", "XJ", "00", "2026-11-11", viewed=False)
    assert needs_terms(_page(), signed)
    assert not needs_terms(_page(**{TERMS_PROPERTY: "XJ-US0180-01-00=-"}), signed)  # 讀不到也記下來，不重抓
    assert not needs_terms(_page(), unseen)  # 沒檢視也沒簽章，抓不到文件


def test_merged_terms_keeps_other_batches(monkeypatch):
    texts = {b"c": CONTRACT_TEXT, b"r": REMIT_NO_CUR}
    monkeypatch.setattr("app.services.notion_contract_record.pdf_text", lambda body: texts[body])
    row = ContractRow("XJ-US0180-02-00", "US0180", "XJ", "00", "2026-11-11")
    page = _page(**{TERMS_PROPERTY: "XJ-US0180-01-00=-"})
    value = merged_terms_value(page, row, {"contract": b"c", "remit": b"r"})
    assert recorded_terms(_page(**{TERMS_PROPERTY: value})) == {
        "XJ-US0180-01-00": "-",
        "XJ-US0180-02-00": "2026-11-17|2027-05-28|華南銀行|987582000866|180000|189000|NTD",
    }


def test_sync_extras_patches_only_missing_fields(monkeypatch):
    monkeypatch.setattr("app.services.notion_contract_record.pdf_text", lambda body: CONTRACT_TEXT + REMIT_NO_CUR)
    calls = []

    async def request(method, path, json_body=None):
        calls.append((method, path, json_body))

    row = ContractRow("XJ-US0180-01-00", "US0180", "XJ", "00", "2026-11-11", fpg_signed="2026-11-12 10:00:00")
    notion = SimpleNamespace(request=request)
    page = _page(**{"合約金額": "XJ-US0180-01-00=3.6 NTD"})  # 價格已有，只缺摘要
    wrote = asyncio.run(sync_extras(notion, page, row, {"signed": b"s", "remit": b"r"}))
    assert list(wrote) == [TERMS_PROPERTY]
    assert calls[0][1] == "/pages/p1" and list(calls[0][2]["properties"]) == [TERMS_PROPERTY]


def test_contract_items_for_site_sorted_by_deadline():
    late = _page(**{
        "標售案號": "XJ-US0180", "委託公司": "南亞", "品名規格/標售數量": "",
        TERMS_PROPERTY: "XJ-US0180-01-00=2026-11-17|2027-05-28|華南銀行|987582000866|180000|189000|NTD",
        "合約簽章": "XJ-US0180-01-00=2026-11-12 10:00:00|signed", "合約金額": "XJ-US0180-01-00=3.6 NTD",
    })
    soon = _page(**{
        "標售案號": "03-UT1GD6",
        TERMS_PROPERTY: "03-UT1GD6-00-01=2026-06-30|2026-08-30|||||",
        "合約簽章": "03-UT1GD6-00-01=未簽完|",
    })
    items = contract_items([late, soon])
    assert [i["id"] for i in items] == ["03-UT1GD6-00-01", "XJ-US0180-01-00"]
    assert items[0]["signed"] == "" and items[0]["cur"] == "NTD"
    assert items[1]["signed"] == "2026-11-12" and items[1]["unit"] == {"price": 3.6, "cur": "NTD"}
    assert items[1]["tot"] == "189000"


def test_sync_terms_patches_only_terms_property(monkeypatch):
    monkeypatch.setattr("app.services.notion_contract_record.pdf_text", lambda body: CONTRACT_TEXT + REMIT_NO_CUR)
    calls = []

    async def request(method, path, json_body=None):
        calls.append((method, path, json_body))

    row = ContractRow("XJ-US0180-01-00", "US0180", "XJ", "00", "2026-11-11", fpg_signed="2026-11-12 10:00:00")
    value = asyncio.run(sync_terms(SimpleNamespace(request=request), _page(), row, {"signed": b"s"}))
    assert value.startswith("2026-11-17|2027-05-28|")
    assert len(calls) == 1 and list(calls[0][2]["properties"]) == [TERMS_PROPERTY]
