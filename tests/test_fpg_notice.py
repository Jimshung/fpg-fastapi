from app.services.fpg_notice_parser import parse_notice_links, parse_notice_list


def _row(no, date, ident, state):
    return f"""<tr bgcolor=#FFFFFF>
 <td><font>{no}</font></td><!--<td>x</td>-->
 <td><font>台塑採購部&nbsp;</font></td><td><font>{date}</font></td>
 <td><font>{ident}</font></td><td><font>{state}</font></td>
 <td><input type="button" value=詳細 onClick="goDetail(this.form,'75708007','X','1')"></td></tr>"""


HTML = (
    "<table><tr><td>項次</td></tr>"
    + _row(1, "2026/12/01", "01-US1SL1-00/01", "未檢視")
    + _row(2, "2025/09/22", "RZ-US00K8-00/01", "2025/10/13 23:06:53 已檢視")
    + _row(3, "2025/01/01", "03-UT1HQ0/02", "未檢視")
    + "</table>"
)


def test_parse_notice_list():
    rows = parse_notice_list(HTML)
    assert [r.as_dict() for r in rows] == [
        {"sup": "台塑採購部", "date": "2026-12-01", "id": "01-US1SL1", "cnt": "01", "seen": False, "seen_at": ""},
        {"sup": "台塑採購部", "date": "2025-09-22", "id": "RZ-US00K8", "cnt": "01", "seen": True,
         "seen_at": "2025-10-13 23:06:53"},
        {"sup": "台塑採購部", "date": "2025-01-01", "id": "03-UT1HQ0", "cnt": "02", "seen": False, "seen_at": ""},
    ]


def test_parse_notice_links_dedupes():
    html = (
        "<a href=\"javascript:goListWithStatus(document.thisform,'75708007','unseen')\">1</a>"
        "<a href=\"javascript:goListWithStatus(document.thisform,'75708007','seen')\">2</a>"
        "<a href=\"javascript:goListWithStatus(document.thisform,'75708007','seen')\">2</a>"
    )
    assert parse_notice_links(html) == [("75708007", "unseen"), ("75708007", "seen")]
