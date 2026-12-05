"""解析「買賣合約書」兩個清單：合約書簽署（goDetail）、簽訂完成合約書（goDownloadPdf）。純函式，不連網。

- 合約書簽署：項次、集團、公司、合約編號、批號、通知日、狀態、廠商簽章時間、[檢視]
  [檢視] 會開詳細頁（可列印合約書／匯款通知單／提運安全告知單）；詳細頁上另有「執行簽章」，這裡完全不碰。
- 簽訂完成合約書：…、廠商簽章時間、台塑企業簽章時間、[流程進度]、[下載]（雙方簽章版 PDF，GET 即可）。

合約批號 cntrbno 形如 `XJ-US0180-01-00` ＝ 公司-標售案號-公告次數-批號，
前兩段（`XJ-US0180`）和歸檔頁的「標售案號」相同，可對回案件頁。
"""
from __future__ import annotations

import html as htmllib
import re
from dataclasses import asdict, dataclass, replace

_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_DETAIL_RE = re.compile(
    r"goDetail\(\s*this\.form\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'"
)
_DOWNLOAD_RE = re.compile(
    r"goDownloadPdf\(\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*\)"
)
_DAY_RE = re.compile(r"(\d{4})/(\d{2})/(\d{2})")
_TIME_RE = re.compile(r"(\d{4})/(\d{2})/(\d{2})\s+(\d{2}:\d{2}:\d{2})")
_HIDDEN_RE = re.compile(r"<input\b[^>]*type=[\"']?hidden[\"']?[^>]*>", re.I)


@dataclass(frozen=True)
class ContractRow:
    cntrbno: str  # XJ-US0180-01-00
    cntrno: str  # US0180
    company: str  # XJ
    batch: str
    notice_date: str  # YYYY-MM-DD
    viewed: bool = True
    vendor_signed: str = ""  # YYYY-MM-DD HH:MM:SS
    fpg_signed: str = ""  # 簽訂完成清單才有
    blocid: str = ""
    dpid: str = ""
    ntidat: str = ""  # YYYYMMDD（下載連結用）
    pdf_name: str = ""  # 下載連結第 5 個參數

    @property
    def tndsalno(self) -> str:
        parts = self.cntrbno.split("-")
        return "-".join(parts[:2]) if len(parts) >= 2 else self.cntrbno

    @property
    def inqcnt(self) -> str:
        parts = self.cntrbno.split("-")
        return parts[2] if len(parts) >= 3 else ""

    def as_dict(self) -> dict:
        return asdict(self)


def _text(cell: str) -> str:
    text = htmllib.unescape(_TAG_RE.sub(" ", cell)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _day(raw: str) -> str:
    m = _DAY_RE.search(raw)
    return f"{m[1]}-{m[2]}-{m[3]}" if m else ""


def _time(raw: str) -> str:
    m = _TIME_RE.search(raw)
    return f"{m[1]}-{m[2]}-{m[3]} {m[4]}" if m else ""


def parse_contract_list(html: str) -> list[ContractRow]:
    """合約書簽署清單。只認有 [檢視] 按鈕的資料列。"""
    rows: list[ContractRow] = []
    for body in _ROW_RE.findall(_COMMENT_RE.sub("", html)):
        btn = _DETAIL_RE.search(body)
        cells = [_text(c) for c in _CELL_RE.findall(body)]
        if not btn or len(cells) < 8 or not cells[0].isdigit():
            continue
        blocid, dpid, cntrno, cntrbno = btn.groups()
        rows.append(
            ContractRow(
                cntrbno=cntrbno,
                cntrno=cntrno,
                company=cells[2],
                batch=cells[4],
                notice_date=_day(cells[5]),
                viewed="已檢視" in cells[6],
                vendor_signed=_time(cells[7]),
                blocid=blocid,
                dpid=dpid,
            )
        )
    return rows


def parse_signed_list(html: str) -> list[ContractRow]:
    """簽訂完成合約書清單。只認有 [下載] 按鈕的資料列。"""
    rows: list[ContractRow] = []
    for body in _ROW_RE.findall(_COMMENT_RE.sub("", html)):
        btn = _DOWNLOAD_RE.search(body)
        cells = [_text(c) for c in _CELL_RE.findall(body)]
        if not btn or len(cells) < 8 or not cells[0].isdigit():
            continue
        blocid, dpid, cntrbno, ntidat, pdf_name = btn.groups()
        rows.append(
            ContractRow(
                cntrbno=cntrbno,
                cntrno=cells[3],
                company=cells[2],
                batch=cells[4],
                notice_date=_day(cells[5]),
                vendor_signed=_time(cells[6]),
                fpg_signed=_time(cells[7]),
                blocid=blocid,
                dpid=dpid,
                ntidat=ntidat,
                pdf_name=pdf_name,
            )
        )
    return rows


def parse_hidden_fields(html: str) -> dict[str, str]:
    """詳細頁表單的 hidden 欄位（goReport 要原樣送回）。"""
    start = html.find("<form")
    out: dict[str, str] = {}
    for tag in _HIDDEN_RE.findall(html[start:] if start >= 0 else html):
        name = re.search(r"name=[\"']?([\w]+)", tag)
        value = re.search(r"value=(?:\"([^\"]*)\"|'([^']*)'|([^\s>]*))", tag)
        if name:
            out[name.group(1)] = next((g for g in value.groups() if g is not None), "") if value else ""
    return out


def merge_contracts(signing: list[ContractRow], signed: list[ContractRow]) -> list[ContractRow]:
    """以合約批號合併：簽訂完成的資料較完整，優先；只在簽署清單裡的（尚未雙方簽完）保留。"""
    by_id = {row.cntrbno: row for row in signing}
    for row in signed:
        old = by_id.get(row.cntrbno)
        by_id[row.cntrbno] = replace(row, viewed=old.viewed) if old else row
    return sorted(by_id.values(), key=lambda r: (r.notice_date, r.cntrbno))
