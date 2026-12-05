"""解析已報價案件的報價單（清單上「詳細」進去的頁面）：報價單價、數量、有效期限。純函式，不連網。"""
from __future__ import annotations

import html as htmllib
import re

_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_NOTE_MAX = 300


def _flat(fragment: str) -> str:
    text = htmllib.unescape(_TAG_RE.sub(" ", _COMMENT_RE.sub("", fragment))).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _number(raw: str) -> float | None:
    try:
        return float(raw.replace(",", ""))
    except ValueError:
        return None


def parse_quote_detail(html: str) -> dict:
    """回傳 {currency, valid_until, note, items:[{material, desc, qty, price, unit, buy_qty, amount}]}。

    價格欄位在不報價的品項上是空字串。找不到報價明細時 items 為空。
    """
    text = _flat(html)
    out: dict = {"currency": "", "valid_until": "", "note": "", "items": []}
    if m := re.search(r"幣別\s*[:：]\s*([A-Za-z]{3})", text):
        out["currency"] = m.group(1)
    if m := re.search(r"報價有效期限至[:：]\s*(\d{4}/\d{2}/\d{2})", text):
        out["valid_until"] = m.group(1).replace("/", "-")
    # 章節編號依案件類型而不同（七、報價明細／六、報價明細），所以只認標題文字
    if m := re.search(r"報價說明[:：]\s*(.*?)\s*(?=[一二三四五六七八九十]、|此致|$)", text):
        out["note"] = m.group(1)[:_NOTE_MAX]
    start = text.find("報價明細")
    if start < 0:
        return out
    end = text.find("報價說明", start)
    body = text[start : end if end > start else len(text)]
    for chunk in re.split(r"材料編號\s*[:：]", body)[1:]:
        material = chunk.split(" ", 1)[0]
        desc = re.search(r"<(.*?)>", chunk)
        spec = re.search(
            r"標售數量\s+不含稅單價\s*/\s*計價單位\s+(\S+)\s+(\S*)\s*/\s*(\S+)\s+標購數量\s+(\S*)",
            chunk,
        )
        if not spec:
            continue
        qty, price, unit, buy = spec.groups()
        buy_n, price_n = _number(buy), _number(price)
        out["items"].append(
            {
                "material": material,
                "desc": desc.group(1).strip() if desc else "",
                "qty": qty,
                "price": price,
                "unit": unit,
                "buy_qty": buy,
                "amount": round(price_n * buy_n, 2) if price_n is not None and buy_n is not None else None,
            }
        )
    return out
