"""每日標售網頁資料：全部用假案件，不連網。"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.services.site_data import (
    PLACEHOLDER,
    build_payload,
    extract_area,
    render_site,
    window_start,
    write_site,
)

TEMPLATE = Path("app/site/index.template.html").read_text(encoding="utf-8")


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


def test_write_site_adds_private_headers(tmp_path):
    target = write_site(tmp_path / "out", TEMPLATE, build_payload([fpg_page()], [], NOW))
    assert target.read_text(encoding="utf-8").startswith("<!doctype html>")
    headers = (tmp_path / "out" / "_headers").read_text(encoding="utf-8")
    assert "noindex" in headers and "no-store" in headers
