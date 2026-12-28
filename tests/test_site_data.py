"""每日標售網頁資料：全部用假案件，不連網。"""
import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.services.site_crypto import encrypt_page
from app.services.site_data import (
    PLACEHOLDER,
    attach_previous,
    build_payload,
    extract_area,
    relisted_ids,
    render_site,
    window_start,
    write_site,
)

TEMPLATE = Path("app/site/index.template.html").read_text(encoding="utf-8")
GATE = Path("app/site/gate.template.html").read_text(encoding="utf-8")


def text(value, kind="rich_text"):
    return {"type": kind, kind: [{"plain_text": value}]}


def fpg_page(case_no="DEMO-F1", files=2, **over):
    props = {
        "標售案號": text(case_no, "title"),
        "公告日": {"type": "date", "date": {"start": "2026-12-02"}},
        "報價截止日": {"type": "date", "date": {"start": "2026-12-09"}},
        "案件類型": {"type": "select", "select": {"name": "廢料"}},
        "委託公司": text("範例石化・甲廠"),
        "提貨地點": text("雲林縣某處"),
        "品名規格/標售數量": text("<廢鐵>｜100 KG\n廢銅｜20 KG"),
        "附件": {"type": "files", "files": [{}] * files},
    }
    props.update(over)
    return {"id": "p1", "url": "https://www.notion.so/demo", "properties": props}


def pcc_page():
    return {
        "id": "p2",
        "url": "https://www.notion.so/demo2",
        "properties": {
            "標案案號": text("DEMO-P1", "title"),
            "財物名稱": text("報廢車輛"),
            "公告日期": {"type": "date", "date": {"start": "2026-12-02"}},
            "截止投標": {"type": "date", "date": {"start": "2026-12-07T02:00:00.000+00:00"}},
            "機關名稱": text("範例機關"),
            "變賣標的所在地": text("臺中市某處"),
            "來源 URL": {"type": "url", "url": "https://example.invalid/x"},
        },
    }


NOW = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)


def test_extract_area():
    assert extract_area("嘉義縣某路") == "嘉義"
    assert extract_area("臺中市某路") == "台中"
    assert extract_area("", "高雄市前鎮") == "高雄"
    assert extract_area("海外") == "其他"


def test_payload_fields():
    payload = build_payload([fpg_page()], [pcc_page()], NOW)
    by_src = {c["src"]: c for c in payload["cases"]}
    fpg, pcc = by_src["fpg"], by_src["pcc"]
    assert fpg["id"] == "DEMO-F1" and fpg["group"] == "範例石化・甲廠" and fpg["files"] == 2
    assert fpg["items"] == [["廢鐵", "100 KG"], ["廢銅", "20 KG"]]
    assert pcc["name"] == "報廢車輛" and pcc["group"] == "台中"
    assert (pcc["due"], pcc["dueTime"]) == ("2026-12-07", "10:00")
    assert payload["generatedAt"].startswith("2026-12-02T17:00")


def test_cases_without_number_or_date_are_dropped():
    page = fpg_page(**{"公告日": {"type": "date", "date": None}})
    assert build_payload([page], [], NOW)["cases"] == []


def test_window_start():
    assert window_start(NOW.astimezone(), 14) == "2026-11-19"


def test_render_escapes_script_end_and_roundtrips():
    page = fpg_page(**{"品質說明": text("</script><b>x</b> ")})
    html = render_site(TEMPLATE, build_payload([page], [], NOW))
    assert PLACEHOLDER not in html
    assert html.count("</script>") == TEMPLATE.count("</script>")
    raw = re.search(r"const DATA=(.*?);\nconst CASES", html, re.S).group(1)
    assert json.loads(raw)["cases"][0]["quality"] == "</script><b>x</b> "


def test_template_needs_exactly_one_placeholder():
    with pytest.raises(ValueError):
        render_site("<p>no data</p>", {})


def test_write_site_writes_page_and_robots(tmp_path):
    target = write_site(tmp_path / "out", "<p>x</p>")
    assert target.read_text(encoding="utf-8") == "<p>x</p>"
    assert "Disallow: /" in (tmp_path / "out" / "robots.txt").read_text(encoding="utf-8")


def test_overview_payload_drops_supplier_ids():
    from datetime import datetime

    from app.services.site_data import TAIPEI, overview_payload

    case = {"id": "05-UT0B44", "cnt": "01", "ann": "2026-12-04", "due": "2026-12-11",
            "due_time": "23:59:59", "place": "林口廠區", "state": "已檢視",
            "state_at": "2026-12-04 08:01:45", "active": False, "sup": "台塑採購部", "col": "viewed"}
    raw = {"gen": {
        "suppliers": [{"name": "台塑採購部", "blocid": "75708007", "unviewed": 0, "viewed": 125,
                       "quoted": 1, "codes": {"viewed": "Y"}}],
        "cases": [{**case, "extra": "x"}],
    }}
    out = overview_payload(raw, datetime(2026, 12, 5, 9, 30, tzinfo=TAIPEI))
    assert out["gen"]["suppliers"] == [{"name": "台塑採購部", "unviewed": 0, "viewed": 125, "quoted": 1}]
    assert out["gen"]["cases"] == [case]
    assert out["at"] == "2026-12-05T09:30+08:00"


def test_overview_payload_history_and_wins_keep_only_display_fields():
    from datetime import datetime

    from app.services.site_data import TAIPEI, overview_payload

    raw = {
        "history": {
            "from": "2026-06-08", "to": "2026-12-05",
            "quoted": [{"id": "A-B", "cnt": "01", "ann": "2026-11-01", "due": "2026-11-10", "due_time": "",
                        "place": "x", "state_at": "t", "active": False, "quote": None, "flag": "S", "expire": "true"}],
            "missed": [{"id": "C-D", "cnt": "01", "ann": "a", "due": "d", "due_time": "", "place": "p",
                        "viewed": True, "active": False, "state": "已檢視"}],
            "missedByMonth": {"2026-11": [5, 4]},
        },
        "wins": [{"ch": "gen", "id": "A-B", "cnt": "01", "date": "2026-12-01", "seen": False, "seen_at": "", "sup": "台塑採購部"}],
    }
    out = overview_payload(raw, datetime(2026, 12, 5, 9, 30, tzinfo=TAIPEI))
    assert "flag" not in out["history"]["quoted"][0] and "state" not in out["history"]["missed"][0]
    assert out["wins"] == [{"ch": "gen", "id": "A-B", "cnt": "01", "date": "2026-12-01", "seen": False, "seen_at": ""}]
    assert "gen" not in out  # 沒抓到標案管理時不輸出該區塊


def test_templates_have_no_external_resources():
    # 網頁不載入任何外部資源（字體、腳本、樣式）；CSP 也是這樣設的
    for name in ("index.template.html", "gate.template.html"):
        html = Path("app/site") / name
        text_ = html.read_text(encoding="utf-8")
        assert "fonts.googleapis" not in text_ and "fonts.gstatic" not in text_, name
        assert not re.search(r"""(?:src|href)=["']https?://""", re.sub(r"<a [^>]*>", "", text_)), name


def test_write_site_includes_security_headers(tmp_path):
    write_site(tmp_path, "<html></html>")
    headers = (tmp_path / "_headers").read_text(encoding="utf-8")
    assert "Content-Security-Policy" in headers and "frame-ancestors 'none'" in headers
    assert "connect-src 'self'" in headers


def _script_src(out_dir):
    headers = (out_dir / "_headers").read_text(encoding="utf-8")
    return re.search(r"script-src ([^;]*);", headers).group(1).split()


def _sha256(html):
    body = html.split("<script>", 1)[1].split("</script>", 1)[0]
    return f"'sha256-{base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()}'"


def test_csp_allows_only_own_scripts(tmp_path):
    inner = render_site(TEMPLATE, build_payload([fpg_page()], [], NOW))
    gate = encrypt_page(inner, "correct horse battery staple", GATE)
    write_site(tmp_path, gate, inner)
    # 解鎖後的內層頁沿用解鎖頁的標頭，兩段都要在；其他一律不准
    assert _script_src(tmp_path) == [_sha256(gate), _sha256(inner)]


def test_csp_blocks_scripts_when_page_has_none(tmp_path):
    write_site(tmp_path, "<p>x</p>")
    assert _script_src(tmp_path) == ["'none'"]


@pytest.mark.parametrize(
    "html", ["<script>a</script><script>b</script>", '<script src="x.js"></script>', "<script>a"]
)
def test_write_site_rejects_unexpected_scripts(tmp_path, html):
    with pytest.raises(ValueError):
        write_site(tmp_path, html)


def test_templates_have_no_inline_event_handlers():
    # CSP 只放行整段 script，HTML 裡的 onclick="…"、javascript: 會被瀏覽器擋下
    for html in (TEMPLATE, GATE):
        markup = re.sub(r"<script>.*?</script>", "", html, flags=re.S)
        assert not re.search(r"<[^>]*\son[a-z]+\s*=|javascript:", markup, re.I)


def test_gate_login_expires_after_one_hour():
    text_ = (Path("app/site") / "gate.template.html").read_text(encoding="utf-8")
    assert "TTL=3600e3" in text_ and "location.reload()" in text_
    assert "gate-key-v1" in text_  # 舊版永久金鑰會被清掉


def test_default_view_skips_empty_today():
    text_ = (Path("app/site") / "index.template.html").read_text(encoding="utf-8")
    assert "st.dueMode=hasDueToday();" in text_


def test_list_has_no_container_query():
    # WebKit 在 container-type 的清單重繪時會把捲動位置歸零（手機點開分組跳到最頂端）
    text_ = (Path("app/site") / "index.template.html").read_text(encoding="utf-8")
    assert "container-type" not in text_


def test_pcc_record_line_image_fields():
    from app.services.site_data import pcc_record

    page = pcc_page()
    props = page["properties"]
    props["投標資格摘要"] = text("甲" * 500)
    props["開標地點"] = text("某開標室")
    props["附加說明"] = text("採單價報價。履保金＝每公斤決標單價×30%")
    rec = pcc_record(page)
    assert rec["priceUnit"] == "每公斤"
    assert rec["openPlace"] == "某開標室"
    assert len(rec["qual"]) == 400 and rec["qual"].endswith("…")


def test_pcc_record_unit_unknown_when_not_stated():
    from app.services.site_data import pcc_record

    assert pcc_record(pcc_page())["priceUnit"] == ""


def test_merge_contract_wins_fills_missing_notice_only():
    from app.services.fpg_contract_parser import ContractRow
    from app.services.site_data import merge_contract_wins

    wins = [{"ch": "gen", "id": "98-UTBBBB", "cnt": "01", "date": "2026-12-01", "seen": False, "seen_at": ""}]
    contracts = [
        ContractRow("99-UTAAAA-04-00", "UTAAAA", "99", "00", "2026-12-09", viewed=False),
        ContractRow("99-UTAAAA-04-01", "UTAAAA", "99", "01", "2026-12-09"),  # 同案另一批號：不重複
        ContractRow("98-UTBBBB-01-00", "UTBBBB", "98", "00", "2026-11-30"),  # 已有得標通知：不重複
    ]
    out = merge_contract_wins(wins, contracts)
    assert [w["id"] for w in out] == ["98-UTBBBB", "99-UTAAAA"]
    assert out[1] == {"ch": "gen", "id": "99-UTAAAA", "cnt": "04", "date": "2026-12-09", "seen": False, "seen_at": ""}
    assert wins[0]["id"] == "98-UTBBBB" and len(wins) == 1  # 不改動傳入的清單


def test_overview_payload_keeps_contract_price():
    from datetime import datetime, timezone

    from app.services.site_data import overview_payload

    raw = {"history": {"from": "2026-01-01", "to": "2026-01-02", "missed": [], "missedByMonth": {},
                       "quoted": [{"id": "99-UTAAAA", "cnt": "01", "due": "2026-01-01",
                                   "contract": {"price": 5.0, "cur": "NTD"}, "secret": "x"}]}}
    out = overview_payload(raw, datetime(2026, 1, 2, tzinfo=timezone.utc))
    assert out["history"]["quoted"][0]["contract"] == {"price": 5.0, "cur": "NTD"}
    assert "secret" not in out["history"]["quoted"][0]


def test_previous_round_attached_to_relisted_case():
    def page(cnt, ann):
        return fpg_page(**{"公告次數": text(cnt), "公告日": {"type": "date", "date": {"start": ann}}})

    records = build_payload([page("03", "2026-12-02")], [pcc_page()], NOW)["cases"]
    assert relisted_ids(records) == ["DEMO-F1"]
    attach_previous(records, [page("01", "2026-10-01"), page("02", "2026-11-01"), page("03", "2026-12-02")])
    fpg = next(r for r in records if r["src"] == "fpg")
    assert fpg["cnt"] == 3
    assert (fpg["prev"]["cnt"], fpg["prev"]["ann"]) == (2, "2026-11-01")


def test_first_round_has_no_previous():
    records = build_payload([fpg_page(**{"公告次數": text("01")})], [], NOW)["cases"]
    attach_previous(records, [fpg_page(**{"公告次數": text("01")})])
    assert relisted_ids(records) == [] and "prev" not in records[0]
