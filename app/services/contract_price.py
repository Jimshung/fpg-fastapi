"""從買賣合約書 PDF 讀出議價後的單價（合約價）。

網站上的報價是我們自己報的；採購常會用 email 議價，最後成交價只寫在合約書上，
所以以合約書為準。只處理單一品項的合約；多品項（「詳如附件」）或讀不到就回傳 None，網站退回報價價。
"""
from __future__ import annotations

import re
import shutil
import subprocess

_CURRENCIES = "NTD|TWD|USD|CNY|RMB|JPY|EUR"
# 一行：[數量] 單位 單價 幣別
_PRICE_LINE = re.compile(
    rf"^\s*(?:\d[\d,.]*\s+)?([A-Za-z]{{1,6}})\s+(\d[\d,]*(?:\.\d+)?)\s+({_CURRENCIES})\s*$",
    re.MULTILINE,
)
# 另一種版面：品名代碼 數量 單位 單價 幣別 交貨地點…（價格後面還接著地點與聯絡人）
_ITEM_LINE = re.compile(
    rf"^\S+\s+\d[\d,.]*\s+[A-Za-z]{{1,6}}\s+(\d[\d,]*(?:\.\d+)?)\s+({_CURRENCIES})\s+\S",
    re.MULTILINE,
)
_END_MARK = "合約期限"
_MULTI_MARK = "詳如附件"
_PDFTOTEXT_TIMEOUT = 30


def pdf_text(body: bytes) -> str:
    """用 poppler 的 pdftotext 取文字；沒安裝或失敗回傳空字串。"""
    exe = shutil.which("pdftotext")
    if not exe or not body:
        return ""
    try:
        done = subprocess.run(
            [exe, "-layout", "-", "-"], input=body, capture_output=True,
            timeout=_PDFTOTEXT_TIMEOUT, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else ""


def parse_contract_price(text: str) -> tuple[float, str] | None:
    """文字 → (單價, 幣別)。多品項、找不到或找到不只一筆都回傳 None。"""
    head = text.split(_END_MARK, 1)[0]
    if _MULTI_MARK in head:
        return None
    found = [(p, c) for _, p, c in _PRICE_LINE.findall(head)] or _ITEM_LINE.findall(head)
    if len(found) != 1:
        return None
    price, currency = found[0]
    return float(price.replace(",", "")), currency


def contract_price(body: bytes) -> tuple[float, str] | None:
    return parse_contract_price(pdf_text(body))


def format_price(price: float, currency: str) -> str:
    number = f"{price:.2f}".rstrip("0").rstrip(".")
    return f"{number} {currency}"


def parse_price_value(text: str) -> tuple[float, str] | None:
    """`123000 NTD` → (123000.0, 'NTD')；壞掉回傳 None。"""
    parts = (text or "").split()
    if len(parts) != 2:
        return None
    try:
        return float(parts[0]), parts[1]
    except ValueError:
        return None
