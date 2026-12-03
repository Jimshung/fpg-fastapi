"""台塑「公報查詢」公開頁：以公報上的報價截止日為準，列出今日截止案件。

頁面不需登入，一次列出所有案件。只保留台灣案（沿用 taiwan_case_filter 的案號／電話判斷）。
"""
from __future__ import annotations

import html as htmllib
import re
import urllib.request

from app.services.taiwan_case_filter import is_taiwan_sale

BOARD_URL = "https://www.e-fpg.com.tw/j202/cus/prt/cus_prt_srh.jsp?logonstate=Big5"
_ROW = re.compile(r"<TR BGCOLOR=#?\w+>(.*?)</TR>", re.S | re.I)
_CELL = re.compile(r"<TD[^>]*>(.*?)</TD>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")


def fetch_html(url: str = BOARD_URL, timeout: int = 60) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    for enc in ("utf-8", "big5"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _text(cell: str) -> str:
    text = htmllib.unescape(_TAG.sub("", cell)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _day(raw: str) -> str:
    m = re.match(r"(\d{4})/(\d{1,2})/(\d{1,2})", raw)
    return f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}" if m else ""


def parse_board(page_html: str) -> list[dict]:
    """解析公報列；只回傳台灣案。欄位：案號、聯絡人、電話、品名、數量、地點、公告日、截止日。"""
    out: list[dict] = []
    for row in _ROW.findall(page_html):
        cells = [_text(c) for c in _CELL.findall(row)]
        if len(cells) < 10:
            continue
        head = cells[0].split()
        case_id = head[0] if head else ""
        due = _day(cells[9])
        if not case_id or not due or not is_taiwan_sale(case_id, cells[2]):
            continue
        out.append(
            {
                "id": case_id,
                "bid": "競標案件" in cells[0],
                "contact": cells[1],
                "phone": cells[2],
                "name": cells[4],
                "qty": cells[5],
                "unit": cells[6],
                "place": cells[7],
                "ann": _day(cells[8]),
                "due": due,
            }
        )
    return out


def board_only_record(row: dict) -> dict:
    """Notion 裡找不到的案件：用公報資料組成簡易卡片。"""
    qty = " ".join(p for p in (row["qty"], row["unit"]) if p)
    return {
        "src": "fpg", "board": True, "id": row["id"], "ann": row["ann"], "due": row["due"],
        "type": "競標案件" if row["bid"] else "", "org": "", "group": "未列",
        "place": row["place"], "pickup": "", "contact": f'{row["contact"]} / {row["phone"]}',
        "items": [[row["name"], qty]], "quality": "", "notes": "", "files": 0,
        "url": BOARD_URL,
    }


def apply_board(payload: dict, rows: list[dict], today: str) -> int:
    """以公報截止日為準：覆寫截止日、補上 Notion 沒有的案件，記下今日截止清單。回傳今日案數。"""
    by_id = {r["id"].upper(): r for r in payload["cases"] if r["src"] == "fpg"}
    due_ids: list[str] = []
    for row in rows:
        rec = by_id.get(row["id"].upper())
        if rec is None:
            if row["due"] < today:
                continue
            rec = board_only_record(row)
            payload["cases"].append(rec)
            by_id[row["id"].upper()] = rec
        elif rec["due"] != row["due"]:
            rec["dueNote"] = f'歸檔時為 {rec["due"] or "未列"}，公報現為 {row["due"]}'
            rec["due"] = row["due"]
        if row["due"] == today:
            due_ids.append(rec["id"])
    payload["today"] = sorted(set(due_ids))
    return len(payload["today"])
