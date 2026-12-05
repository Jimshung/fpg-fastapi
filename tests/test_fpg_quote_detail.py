from app.services.fpg_quote_detail_parser import parse_quote_detail


def _item(no, material, desc, qty, price, unit, buy):
    return f"""
<tr><td>{no}</td><td><table><tr><td colspan="5"> 材料編號:{material}<br>
 &lt;{desc}&gt;</td></tr>
<tr><td><table>
 <tr><td>標售數量</td><td><table><tr><td>不含稅單價</td><td>/</td><td>計價單位</td></tr></table></td></tr>
 <tr><td>{qty}</td><td><table><tr><td>{price}</td><td>/</td><td>{unit}</td></tr></table></td></tr>
 <tr><td>標購數量</td><td rowspan="2">&nbsp;</td></tr>
 <tr><td>{buy} (不可修改)</td></tr>
</table></td></tr></table></td></tr>"""


def _page(*items, note=""):
    return (
        "<table><tr><td>六、下列報價有效期限至：2027/01/01&nbsp;</td></tr>"
        "<tr><td>七、報價明細(不報價材料之「不含稅單價」欄位請留空白)："
        "<table><tr bgcolor=#CCC><td>幣別:TWD&nbsp;</td></tr>"
        + "".join(items)
        + f"</table></td></tr><tr><td>八、報價說明：{note}</td></tr></table>此致"
    )


def test_single_quoted_item():
    out = parse_quote_detail(_page(_item("01", "HEXFXY81", "管束組圖號:B7485-509-3", "1/ST", "3800", "ST", "1")))
    assert out["currency"] == "TWD" and out["valid_until"] == "2027-01-01"
    assert out["items"] == [{
        "material": "HEXFXY81", "desc": "管束組圖號:B7485-509-3", "qty": "1/ST",
        "price": "3800", "unit": "ST", "buy_qty": "1", "amount": 3800.0,
    }]


def test_multiple_items_and_unquoted_item():
    out = parse_quote_detail(_page(
        _item("01", "AAA", "甲料", "10/KG", "12.5", "KG", "10"),
        _item("02", "BBB", "乙料", "5/PC", "", "PC", "5"),
        note="含運",
    ))
    assert [i["price"] for i in out["items"]] == ["12.5", ""]
    assert out["items"][0]["amount"] == 125.0
    assert out["items"][1]["amount"] is None and out["items"][1]["unit"] == "PC"
    assert out["note"] == "含運"


def test_no_quote_table():
    assert parse_quote_detail("<html>沒有報價</html>")["items"] == []


def test_scrap_layout_with_different_section_numbers():
    html = (
        "<table><tr><td>五、下列報價有效期限至：2027/01/01&nbsp;</td></tr>"
        "<tr><td>六、報價明細(不報價材料之「不含稅單價」欄位請留空白)："
        "<table><tr><td>幣別:TWD&nbsp;</td></tr>"
        + _item("01", "SCRFE", "回收鐵", "14000/KG", "0.5", "KG", "14000")
        + "</table></td></tr><tr><td>七、報價說明：&nbsp;</td></tr>"
        "<tr><td>八、報價必備文件確認表 可提供</td></tr></table>"
    )
    out = parse_quote_detail(html)
    assert out["valid_until"] == "2027-01-01" and out["note"] == ""
    assert out["items"][0]["price"] == "0.5" and out["items"][0]["amount"] == 7000.0
