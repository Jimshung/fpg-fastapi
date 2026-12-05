from app.services.fpg_overview_parser import parse_bid_overview


def _row(no, name, a, b, c, bloc=""):
    def cell(n):
        if n and bloc:
            return f"<a href=\"javascript:goListWithStatus(document.thisform,'{bloc}','Y')\">{n}</a>"
        return str(n)

    return f"""
<tr bgcolor="#FFFFFF">
<td width="5%"><div align="center"><font size="2">{no}</font></div></td>
<td width="30%"><font size="2">{name}&nbsp;</font></td>
<td><div align="center"><font size="2">{cell(a)}</font></div></td>
<td><div align="center"><font size="2">{cell(b)}</font></div></td>
<td><div align="center"><font size="2">{cell(c)}</font></div></td>
</tr>"""


HEADER = """
<tr bgcolor="#ccccCC"><td>項次</td><td>標售供應商</td><td>未檢視</td><td>已檢視</td><td>已報價</td></tr>
<tr><td colspan="5">請逕點選統計案數列出清單</td></tr>
"""

HTML = (
    "<table>"
    + HEADER
    + _row(1, "台塑關係企業(大陸)", 0, 0, 0)
    + _row(2, "台塑採購部", 0, 125, 1, bloc="75708007")
    + "</table>"
)


def test_parse_overview_rows():
    rows = parse_bid_overview(HTML)
    assert [r.as_dict() for r in rows] == [
        {"name": "台塑關係企業(大陸)", "blocid": "", "unviewed": 0, "viewed": 0, "quoted": 0, "codes": {}},
        {"name": "台塑採購部", "blocid": "75708007", "unviewed": 0, "viewed": 125, "quoted": 1,
         "codes": {"viewed": "Y", "quoted": "Y"}},
    ]


def test_parse_overview_ignores_other_tables():
    assert parse_bid_overview("<table><tr><td>a</td><td>b</td></tr></table>") == []

