"""解析 FPG「標案管理／競標管理」首頁的處理情形統計表（各標售供應商的案數）。

表頭是「項次／標售供應商／未檢視／已檢視／已報價」，數字大於 0 時是一個
goListWithStatus(form,'<blocid>','<狀態>') 連結。純函式，不連網。
"""
from __future__ import annotations

import html as htmllib
import re
from dataclasses import asdict, dataclass

_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_LINK_RE = re.compile(r"goListWithStatus\([^,]+,\s*'([^']*)'\s*,\s*'([^']*)'")
COLUMNS = ("unviewed", "viewed", "quoted")


@dataclass(frozen=True)
class SupplierOverview:
    name: str
    blocid: str  # 供應商代號；該列數字全為 0 時沒有連結，回傳空字串
    unviewed: int
    viewed: int
    quoted: int
    # 各欄位數字的連結狀態代碼（只有數字大於 0 才有連結），例：{"viewed": "Y", "quoted": "C"}
    codes: tuple[tuple[str, str], ...] = ()

    def as_dict(self) -> dict:
        out = asdict(self)
        out["codes"] = dict(self.codes)
        return out


def _text(cell: str) -> str:
    text = htmllib.unescape(_TAG_RE.sub(" ", cell)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def parse_bid_overview(html: str) -> list[SupplierOverview]:
    rows: list[SupplierOverview] = []
    for row in _ROW_RE.findall(html):
        cells = _CELL_RE.findall(row)
        if len(cells) != 5:
            continue
        texts = [_text(c) for c in cells]
        if not all(t.isdigit() for t in (texts[0], texts[2], texts[3], texts[4])):
            continue  # 表頭或不相干的表格
        if not texts[1]:
            continue
        bloc_id, codes = "", []
        for column, cell in zip(COLUMNS, cells[2:]):
            link = _LINK_RE.search(cell)
            if link:
                bloc_id = bloc_id or link.group(1)
                codes.append((column, link.group(2)))
        rows.append(
            SupplierOverview(
                name=texts[1],
                blocid=bloc_id,
                unviewed=int(texts[2]),
                viewed=int(texts[3]),
                quoted=int(texts[4]),
                codes=tuple(codes),
            )
        )
    return rows
