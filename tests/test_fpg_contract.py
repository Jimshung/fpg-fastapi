"""買賣合約書：清單解析、Notion 區塊與去重判斷（不連網）。"""
from types import SimpleNamespace
from app.services.fpg_contract_parser import (
    ContractRow,
    merge_contracts,
    parse_contract_list,
    parse_hidden_fields,
    parse_signed_list,
)
from app.services.notion_contract_record import (
    CONTRACT_PROPERTY,
    build_contract_blocks,
    contract_heading,
    contract_section_block_ids,
    merged_state_value,
    needs_contract,
    recorded_state,
)


def _cell(x):
    return f'<td align="center">{x}</td>'


def _signing_row(n, cntrno="UT0001", cntrbno="02-UT0001-01-00", viewed=True):
    state = "已檢視 2026/11/01 10:00:00" if viewed else "未檢視"
    btn = f"""<input type="button" value="檢視" onClick="goDetail(this.form,'111','RF00','{cntrno}','{cntrbno}', 'true')"/>"""
    cells = [n, "台塑採購部", "02", cntrno, "00", "2026/11/01", state, "2026/11/02 09:00:00", btn]
    return '<tr bgcolor="#FFFFFF" class="t13">' + "".join(_cell(c) for c in cells) + "</tr>"


def _signed_row(n, cntrno="UT0001", cntrbno="02-UT0001-01-00"):
    dl = f"""<input type="button" value="下載" onClick="goDownloadPdf('111','RF00','{cntrbno}','20261101','{cntrbno}_01')"/>"""
    rec = f"""<input type="button" value="流程進度" onClick="goShowSignRecord('111','RF00','{cntrbno}','{cntrno}');"/>"""
    cells = [n, "台塑採購部", "02", cntrno, "00", "2026/11/01", "2026/11/02 09:00:00", "2026/11/02 17:00:00", rec, dl]
    return '<tr bgcolor="#FFFFFF" class="t13">' + "".join(_cell(c) for c in cells) + "</tr>"


def test_parse_contract_list_reads_rows_and_ignores_sign_button():
    html = (
        "<script>function goDetail(form, blocid, dpid, cntrno){}</script>"
        "<table><tr><td>項次</td></tr>"
        + _signing_row("1") + _signing_row("2", "UT0002", "03-UT0002-02-00", viewed=False) + "</table>"
    )
    rows = parse_contract_list(html)
    assert [r.cntrbno for r in rows] == ["02-UT0001-01-00", "03-UT0002-02-00"]
    assert rows[0].viewed and not rows[1].viewed
    assert rows[0].vendor_signed == "2026-11-02 09:00:00"
    assert rows[1].tndsalno == "03-UT0002" and rows[1].inqcnt == "02"


def test_parse_signed_list_and_merge_keeps_viewed_flag():
    signing = parse_contract_list("<table>" + _signing_row("1", viewed=False) + "</table>")
    signed = parse_signed_list("<table>" + _signed_row("1") + _signed_row("2", "UT0009", "02-UT0009-01-00") + "</table>")
    assert signed[0].fpg_signed == "2026-11-02 17:00:00"
    assert signed[0].pdf_name == "02-UT0001-01-00_01" and signed[0].ntidat == "20261101"
    merged = merge_contracts(signing, signed)
    by_id = {r.cntrbno: r for r in merged}
    assert len(merged) == 2
    assert by_id["02-UT0001-01-00"].viewed is False  # 以簽署清單的檢視狀態為準
    assert by_id["02-UT0001-01-00"].fpg_signed  # 簽訂完成清單的欄位較完整


def test_parse_hidden_fields_handles_unquoted_values():
    html = '<form><input type="hidden" name="FROMJSP" value=FJ202CNTR03><input type="hidden" name="cntrbno" value="A-B-01-00"><input type="hidden" name="signdata" value=""></form>'
    assert parse_hidden_fields(html) == {"FROMJSP": "FJ202CNTR03", "cntrbno": "A-B-01-00", "signdata": ""}


def _row(**kw):
    base = dict(cntrbno="02-UT0001-01-00", cntrno="UT0001", company="02", batch="00",
                notice_date="2026-11-01", fpg_signed="2026-11-02 17:00:00")
    return ContractRow(**{**base, **kw})


def _page(value=""):
    return {"properties": {CONTRACT_PROPERTY: {"rich_text": [{"plain_text": value}] if value else []}}}


def test_needs_contract_skips_only_finished_and_unchanged():
    row = _row()
    assert needs_contract(_page(), row)
    saved = merged_state_value(_page(), row, ["signed", "contract"])
    assert not needs_contract(_page(saved), row)
    assert needs_contract(_page(saved), row, force=True)
    assert needs_contract(_page(saved), _row(fpg_signed="2026-11-03 08:00:00"))
    assert needs_contract(_page(saved), _row(fpg_signed=""))  # 還沒簽完：文件還會變，每次重做


def test_state_keeps_other_contracts_on_same_page():
    other = _row(cntrbno="02-UT0001-01-01")
    value = merged_state_value(_page(), other, ["signed"])
    value = merged_state_value(_page(value), _row(), ["signed", "remit"])
    state = recorded_state(_page(value))
    assert set(state) == {"02-UT0001-01-00", "02-UT0001-01-01"}
    assert state["02-UT0001-01-00"].endswith("signed,remit")


def test_blocks_and_section_ids_touch_only_this_contract():
    row = _row()
    blocks = build_contract_blocks(row, [("signed", "u1"), ("remit", "u2")])
    assert blocks[0]["heading_2"]["rich_text"][0]["text"]["content"] == contract_heading(row.cntrbno)
    assert [b["type"] for b in blocks] == ["heading_2", "paragraph", "pdf", "pdf"]
    assert blocks[2]["pdf"]["file_upload"]["id"] == "u1"

    def para(i, text):
        return {"id": i, "type": "paragraph", "paragraph": {"rich_text": [{"plain_text": text}]}}

    def head(i, text):
        return {"id": i, "type": "heading_2", "heading_2": {"rich_text": [{"plain_text": text}]}}

    children = [
        para("a", "案件內容"), head("h1", contract_heading(row.cntrbno)), para("p1", "說明"),
        {"id": "f1", "type": "pdf", "pdf": {"caption": []}}, head("h2", contract_heading("other")), para("p2", "別份"),
    ]
    assert contract_section_block_ids(children, row.cntrbno) == ["h1", "p1", "f1"]
    assert contract_section_block_ids(children, "none") == []


def test_client_never_sends_sign_action():
    # 合約詳細頁有「執行簽章」(goSign)：程式只讀、只下載，絕不送出（檢查組成 client 的每個模組）
    import inspect

    from app.services.fpg_http_client import FpgHttpClient

    modules = {inspect.getmodule(cls) for cls in FpgHttpClient.__mro__ if cls is not object}
    assert len(modules) == 5
    for module in modules:
        src = inspect.getsource(module)
        assert "goSign" not in src and "goPdfData" not in src, module.__name__


def test_only_claim_module_submits_to_fpg():
    import inspect

    from app.services.fpg_http_client import FpgHttpClient

    senders = {
        inspect.getmodule(cls).__name__.rsplit(".", 1)[-1]
        for cls in FpgHttpClient.__mro__
        if cls is not object and "goSave" in inspect.getsource(inspect.getmodule(cls))
    }
    assert senders == {"fpg_claim_client"}


# ---- 合約價（議價後成交單價）----
def test_parse_contract_price_single_item_variants():
    from app.services.contract_price import parse_contract_price

    one_line = "品名\n  1  ST  123,000  NTD\n合約期限 2026"
    assert parse_contract_price(one_line) == (123000.0, "NTD")
    no_qty = "品名\n  KG  12.5  NTD\n合約期限"
    assert parse_contract_price(no_qty) == (12.5, "NTD")


def test_parse_contract_price_item_code_layout():
    from app.services.contract_price import parse_contract_price

    text = "品名規格  數量  單位  單價 幣別 交 貨 地 點\nABCDE123   1   PC   2,550   NTD   某縣某區 聯絡人:某人\n合約期限"
    assert parse_contract_price(text) == (2550.0, "NTD")
    two = text.replace("合約期限", "ABCDE124  2  ST  10  NTD  某地\n合約期限")
    assert parse_contract_price(two) is None


def test_parse_contract_price_gives_up_when_unsure():
    from app.services.contract_price import parse_contract_price

    assert parse_contract_price("本案一共 6 項 詳如附件\n 1 ST 100 NTD\n合約期限") is None
    assert parse_contract_price("沒有價格\n合約期限") is None
    two = "1 ST 100 NTD\n2 KG 5 NTD\n合約期限"
    assert parse_contract_price(two) is None
    assert parse_contract_price("1 ST 100 NTD\n合約期限 之後\n 1 ST 999 NTD") == (100.0, "NTD")


def test_price_record_roundtrip_and_needs_price():
    from app.services.contract_price import format_price, parse_price_value
    from app.services.notion_contract_record import needs_price, recorded_prices

    assert format_price(123000.0, "NTD") == "123000 NTD"
    assert parse_price_value("123000 NTD") == (123000.0, "NTD")
    assert parse_price_value("-") is None

    def page(text):
        return {"properties": {"合約金額": {"rich_text": [{"plain_text": text}]}}}

    signed = SimpleNamespace(cntrbno="99-UTAAAA-04-00", fpg_signed="2026-12-09 18:00")
    unsigned = SimpleNamespace(cntrbno="99-UTAAAA-04-00", fpg_signed="")
    assert recorded_prices(page("a-1-2-3=1 NTD；b=-")) == {"a-1-2-3": "1 NTD", "b": "-"}
    assert needs_price(page(""), signed)
    assert not needs_price(page("99-UTAAAA-04-00=-v2"), signed)  # 新版解析讀不到：記下，不重抓
    assert needs_price(page("99-UTAAAA-04-00=-"), signed)  # 舊版解析留下的，重讀一次
    assert not needs_price(page("99-UTAAAA-04-00=1 NTD"), signed)
    assert not needs_price(page(""), unsigned)


def test_contract_prices_for_site():
    from app.services.site_data import attach_contract_prices, contract_prices

    def page(text):
        return {"properties": {"合約金額": {"rich_text": [{"plain_text": text}]}}}

    prices = contract_prices([page("99-UTAAAA-04-00=123000 NTD"), page("06-UT1111-01-00=5 NTD；06-UT1111-01-01=6 NTD")])
    assert prices == {("99-UTAAAA", "04"): {"price": 123000.0, "cur": "NTD"}}  # 多批次不合併
    hist = {"quoted": [{"id": "99-utaaaa", "cnt": "04"}, {"id": "99-UTAAAA", "cnt": "03"}]}
    attach_contract_prices(hist, prices)
    assert hist["quoted"][0]["contract"]["price"] == 123000.0
    assert "contract" not in hist["quoted"][1]
