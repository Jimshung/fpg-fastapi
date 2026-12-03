from app.services import fpg_board as fb

ROW = (
    '<TR BGCOLOR=#FFFFFF><TD><FONT>{id}</FONT></TD><TD>王</TD><TD>{phone}</TD><TD>X1</TD>'
    '<TD>{name}&nbsp;</TD><TD>1</TD><TD>ST</TD><TD>廠區</TD><TD>2026/12/01</TD>'
    '<TD>{due}</TD><TD>&nbsp;</TD><TD>&nbsp;</TD></TR>'
)


def page(*rows):
    return "<table>" + "".join(ROW.format(**r) for r in rows) + "</table>"


def test_parse_keeps_taiwan_only_and_normalizes():
    html = page(
        dict(id="02-UT1AAA 競標案件", phone="05-1234567", name="回收紙", due="2026/12/4"),
        dict(id="NA-UT0CZ7", phone="0512-1234", name="大陸案", due="2026/12/04"),
        dict(id="LD-UT00W9", phone="478-2273", name="境外", due="2026/12/08"),
    )
    rows = fb.parse_board(html)
    assert [r["id"] for r in rows] == ["02-UT1AAA"]
    assert rows[0]["bid"] and rows[0]["due"] == "2026-12-04" and rows[0]["name"] == "回收紙"


def test_apply_overrides_due_and_adds_missing():
    payload = {"cases": [{"src": "fpg", "id": "02-UT1AAA", "due": "2026-12-20", "files": 1, "ann": "2026-12-01"}]}
    rows = [
        {"id": "02-UT1AAA", "bid": False, "contact": "", "phone": "", "name": "a", "qty": "1",
         "unit": "ST", "place": "", "ann": "2026-12-01", "due": "2026-12-04"},
        {"id": "02-UT1BBB", "bid": True, "contact": "王", "phone": "05-1", "name": "b", "qty": "1",
         "unit": "ST", "place": "", "ann": "2026-12-01", "due": "2026-12-04"},
        {"id": "02-UT1OLD", "bid": False, "contact": "", "phone": "", "name": "c", "qty": "1",
         "unit": "ST", "place": "", "ann": "2026-11-01", "due": "2026-12-01"},
    ]
    assert fb.apply_board(payload, rows, "2026-12-04") == 2
    assert payload["today"] == ["02-UT1AAA", "02-UT1BBB"]
    assert payload["cases"][0]["due"] == "2026-12-04" and "dueNote" in payload["cases"][0]
    assert len(payload["cases"]) == 2  # 已過期的缺漏案不補
