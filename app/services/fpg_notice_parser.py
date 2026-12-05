"""解析熱訊的通知清單（得標通知等）。純函式，不連網。

通知頁分兩層：首頁是「供應商 × 未檢視／已檢視」統計，數字連結 goListWithStatus(form,blocid,'unseen'|'seen')；
點進去是逐案清單：項次、供應商、通知日期、案號/詢價次數、狀態（未檢視，或 檢視時間＋已檢視）。

注意：清單頁上的「詳細」(goDetail) 一送出，網站就會把該通知標成已檢視，所以只讀清單，絕不開詳細。
"""
from __future__ import annotations

import html as htmllib
import re
from dataclasses import asdict, dataclass

_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_LINK_RE = re.compile(r"goListWithStatus\([^,]+,\s*'([^']*)'\s*,\s*'([^']*)'\s*\)")
_ID_RE = re.compile(r"^([A-Za-z0-9]+-[A-Za-z0-9]+)(?:-[A-Za-z0-9]{2})?/(\d+)$")
_DAY_RE = re.compile(r"(\d{4})/(\d{2})/(\d{2})")


@dataclass(frozen=True)
class NoticeRow:
    sup: str
    date: str  # 通知日期 YYYY-MM-DD
    id: str  # 標售案號（去掉得標單的 -00 尾碼，可和報價案號對起來）
    cnt: str
    seen: bool
    seen_at: str  # 檢視時間 YYYY-MM-DD HH:MM:SS；未檢視為空字串

    def as_dict(self) -> dict:
        return asdict(self)


def _text(cell: str) -> str:
    text = htmllib.unescape(_TAG_RE.sub(" ", cell)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _day(raw: str) -> str:
    m = _DAY_RE.search(raw)
    return f"{m[1]}-{m[2]}-{m[3]}" if m else ""


def parse_notice_links(html: str) -> list[tuple[str, str]]:
    """首頁統計表上所有數字連結：[(blocid, 'unseen'|'seen'), ...]，去重並保留順序。"""
    seen: dict[tuple[str, str], None] = {}
    for blocid, status in _LINK_RE.findall(_COMMENT_RE.sub("", html)):
        seen.setdefault((blocid, status), None)
    return list(seen)


def parse_notice_list(html: str) -> list[NoticeRow]:
    rows: list[NoticeRow] = []
    for body in _ROW_RE.findall(_COMMENT_RE.sub("", html)):
        cells = [_text(c) for c in _CELL_RE.findall(body)]
        if len(cells) < 5 or not cells[0].isdigit():
            continue
        ident = _ID_RE.match(cells[3])
        date = _day(cells[2])
        if not ident or not date:
            continue
        seen = "已檢視" in cells[4]
        time = re.search(r"\d{2}:\d{2}:\d{2}", cells[4])
        seen_day = _day(cells[4])
        rows.append(
            NoticeRow(
                sup=cells[1],
                date=date,
                id=ident.group(1),
                cnt=ident.group(2),
                seen=seen,
                seen_at=f"{seen_day} {time.group(0)}" if seen and seen_day and time else "",
            )
        )
    return rows
