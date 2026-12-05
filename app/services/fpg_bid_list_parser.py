"""解析「標案管理／競標管理」的標售案件報價清單（點首頁數字進去的那一頁）。

每列 7 欄：項次、案號/詢價次數、公告日期、報價截止日（含時間）、交貨地點、
狀態（時間＋已檢視／已報價）、操作按鈕。黃底（#FFFFCC）是主動詢價案件。純函式，不連網。
"""
from __future__ import annotations

import html as htmllib
import re
from dataclasses import asdict, dataclass

_ROW_RE = re.compile(r"<tr\s+bgcolor=\"?(#?\w+)\"?\s*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_ID_RE = re.compile(r"^([A-Za-z0-9]+-[A-Za-z0-9]+)/(\d+)$")
_DAY_RE = re.compile(r"(\d{4})/(\d{2})/(\d{2})")
_TIME_RE = re.compile(r"\d{2}:\d{2}:\d{2}")
_CONFIRM_RE = re.compile(
    r"goConfirm\(this\.form,'[^']*','[^']*','([^']*)','([^']*)','[^']*','([^']*)'\)"
)
_STATE_RE = re.compile(r"(未檢視|已檢視|已報價|不報價)")
ACTIVE_BG = "#ffffcc"


@dataclass(frozen=True)
class BidListRow:
    id: str  # 標售案號，例 05-UT0B44
    cnt: str  # 詢價次數，例 01
    ann: str  # 公告日 YYYY-MM-DD
    due: str  # 報價截止日 YYYY-MM-DD
    due_time: str  # HH:MM:SS；沒有則空字串
    place: str
    state: str  # 已檢視／已報價…
    state_at: str  # 檢視或報價時間，YYYY-MM-DD HH:MM:SS
    active: bool  # 主動詢價案件
    # 「詳細」按鈕（goConfirm）的參數；只有已報價列才有，其餘為空字串
    flag: str = ""
    deldat: str = ""
    expire: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _text(cell: str) -> str:
    text = htmllib.unescape(_TAG_RE.sub(" ", cell.replace("<br>", " "))).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _day(raw: str) -> str:
    m = _DAY_RE.search(raw)
    return f"{m[1]}-{m[2]}-{m[3]}" if m else ""


def parse_bid_list(html: str) -> list[BidListRow]:
    rows: list[BidListRow] = []
    # 頁面把「標售供應商」欄註解掉了，不先去掉會多算一欄
    for bg, body in _ROW_RE.findall(_COMMENT_RE.sub("", html)):
        cells = [_text(c) for c in _CELL_RE.findall(body)]
        if len(cells) != 7 or not cells[0].isdigit():
            continue
        ident = _ID_RE.match(cells[1])
        if not ident:
            continue
        confirm = _CONFIRM_RE.search(body)
        due_time = _TIME_RE.search(cells[3])
        state = _STATE_RE.search(cells[5])
        state_day, state_time = _day(cells[5]), _TIME_RE.search(cells[5])
        rows.append(
            BidListRow(
                id=ident.group(1),
                cnt=ident.group(2),
                ann=_day(cells[2]),
                due=_day(cells[3]),
                due_time=due_time.group(0) if due_time else "",
                place=cells[4],
                state=state.group(1) if state else "",
                state_at=f"{state_day} {state_time.group(0)}" if state_day and state_time else "",
                active=bg.lower() == ACTIVE_BG,
                flag=confirm.group(1) if confirm else "",
                deldat=confirm.group(2) if confirm else "",
                expire=confirm.group(3) if confirm else "",
            )
        )
    return rows
