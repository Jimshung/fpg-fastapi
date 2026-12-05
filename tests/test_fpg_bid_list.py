from app.services.fpg_bid_list_parser import parse_bid_list


VIEWED_BTN = "<input type=\"button\" value=填寫報價單 onClick=\"goDetail(this.form,'1','AA-UT0001','01')\">"
QUOTED_BTN = "<input type=\"button\" value=詳細 onClick=\"goConfirm(this.form,'1','AA-UT0001','C','','01','')\">"


def _row(no, ident, ann, due, place, state_at, state, bg="#FFFFFF", button=VIEWED_BTN):
    return f"""
 <tr bgcolor={bg} >
 <td width="5%"><div align="center"><font size="2">{no}</font></div></td>
 <!--<td width="17%" ><font size="2">75708007</font></td>-->
 <td><div align="center"><font size="2">{ident}</font></div></td>
 <td><div align="center"><font size="2">{ann}</font></div></td>
 <td><div align="center"><font size="2">{due}<br>
 23:59:59
 </font></div></td>
 <td><div align="center"><font size="2">{place}</font></div></td>
 <td><div align="center"><font size="2" color="#000000">{state_at}</font><br>
 <font size="2" color="#000000" >
 {state}<br>
 </font></div></td>
 <td>{button}</td>
 </tr>"""


HTML = (
    "<table><tr bgcolor=#ccccCC><td>項次</td></tr>"
    + _row(1, "05-UT0B44/01", "2026/12/04", "2026/12/11", "林口廠區", "2026/12/04 08:01:45", "已檢視")
    + _row(2, "03-UT1HQ0/01", "2026/11/25", "2026/12/08", "本廠燃燒塔區", "2026/11/25 20:57:01", "已報價", bg="#FFFFCC", button=QUOTED_BTN)
    + '<tr bgcolor="#FFFFFF"><td colspan="7"><input type="button" value=回主畫面></td></tr></table>'
)


def test_parse_bid_list():
    rows = parse_bid_list(HTML)
    assert [r.as_dict() for r in rows] == [
        {"id": "05-UT0B44", "cnt": "01", "ann": "2026-12-04", "due": "2026-12-11",
         "due_time": "23:59:59", "place": "林口廠區", "state": "已檢視",
         "state_at": "2026-12-04 08:01:45", "active": False,
         "flag": "", "deldat": "", "expire": ""},
        {"id": "03-UT1HQ0", "cnt": "01", "ann": "2026-11-25", "due": "2026-12-08",
         "due_time": "23:59:59", "place": "本廠燃燒塔區", "state": "已報價",
         "state_at": "2026-11-25 20:57:01", "active": True,
         "flag": "C", "deldat": "", "expire": ""},
    ]


def test_parse_bid_list_ignores_other_rows():
    assert parse_bid_list("<table><tr bgcolor=#FFFFFF><td>a</td></tr></table>") == []
