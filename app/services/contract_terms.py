"""從買賣合約書／匯款代收帳號通知單 PDF 文字讀出履約期限與匯款資訊（不做網路 I/O）。

合約書：`合約期限  一一五年十一月十七日  至 一一六年 五月廿八日  止`（民國、國字數字）。
匯款單：收款銀行、匯款代收帳號、合約金額、合約（含稅）總額。
版面有幾種，讀不到的欄位留空字串；整份都讀不到就回傳 None，網頁退回「期限未列」。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_DIGITS = {"〇": 0, "零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_NUM = r"[〇零一二三四五六七八九十廿卅\d]+"
_ROC_DATE = re.compile(rf"({_NUM})\s*年\s*({_NUM})\s*月\s*({_NUM})\s*日")
_TERM = re.compile(r"合約期限")
_CURRENCIES = "NTD|TWD|USD|CNY|RMB|JPY|EUR"
_REMIT = re.compile(
    rf"(\S+銀行)\S*\s+(\d{{9,16}})\s+(?:(?:{_CURRENCIES})\s*元?\s+)?([\d,]+)\s*元?\s+([\d,]+)"
)
# 第三種版面：資料列只有 公司代號 帳號 幣別 金額 元 含稅 元，銀行名只寫在說明文字「收款銀行：華南銀行…」
_REMIT_NO_BANK = re.compile(rf"(\d{{9,16}})\s+(?:({_CURRENCIES})\s*元?\s+)?([\d,]+)\s*元\s*([\d,]+)")
_BANK_NOTE = re.compile(r"收款銀行\s*[:：]\s*(\S{2,}?銀行)")
_REMIT_CUR = re.compile(rf"\b({_CURRENCIES})\b")
_TERM_WINDOW = 160  # 「合約期限」後面這段文字內找起迄日


@dataclass(frozen=True)
class ContractTerms:
    start: str = ""  # YYYY-MM-DD
    end: str = ""  # 履約期限（合約期限迄日）
    bank: str = ""
    account: str = ""
    amount: str = ""  # 合約金額（未稅）
    total: str = ""  # 含稅總額
    currency: str = ""

    def is_empty(self) -> bool:
        return not any((self.start, self.end, self.account, self.amount, self.total))


def _small(text: str) -> int | None:
    """1～99：阿拉伯數字或國字（十一、廿八、卅一、五）。"""
    if text.isdigit():
        return int(text)
    value = 0
    rest = text
    for mark, base in (("廿", 20), ("卅", 30)):
        if rest.startswith(mark):
            value, rest = base, rest[1:]
            break
    else:
        if "十" in rest:
            head, _, rest = rest.partition("十")
            value = (_DIGITS.get(head, 1) if head else 1) * 10
    if rest:
        if rest not in _DIGITS:
            return None
        value += _DIGITS[rest]
    return value or None


def roc_to_iso(year: str, month: str, day: str) -> str:
    """民國 `一一五`／`115`、`十一`、`廿八` → 2026-11-28；解析不出來回傳空字串。"""
    if year.isdigit():
        y = int(year)
    else:
        if not year or any(ch not in _DIGITS for ch in year):
            return ""
        y = int("".join(str(_DIGITS[ch]) for ch in year))
    m, d = _small(month), _small(day)
    if not y or not m or not d or not 1 <= m <= 12 or not 1 <= d <= 31:
        return ""
    return f"{y + 1911:04d}-{m:02d}-{d:02d}"


def parse_term(text: str) -> tuple[str, str]:
    """合約書文字 → (起, 迄)；找不到回傳兩個空字串。"""
    hit = _TERM.search(text)
    if not hit:
        return "", ""
    window = text[hit.end(): hit.end() + _TERM_WINDOW]
    dates = [roc_to_iso(*m.groups()) for m in _ROC_DATE.finditer(window)]
    dates = [d for d in dates if d]
    if len(dates) < 2:
        return "", ""
    return dates[0], dates[1]


def parse_remit(text: str) -> dict[str, str]:
    """匯款單文字 → {bank, account, amount, total, currency}；讀不到的欄位不放。"""
    hit = _REMIT.search(text)
    if not hit:
        alt = _REMIT_NO_BANK.search(text)
        if not alt:
            return {}
        account, currency, amount, total = alt.groups()
        note = _BANK_NOTE.search(text)
        return {"bank": note.group(1) if note else "", "account": account,
                "amount": amount.replace(",", ""), "total": total.replace(",", ""), "currency": currency or "NTD"}
    bank, account, amount, total = hit.groups()
    out = {"bank": bank, "account": account, "amount": amount.replace(",", ""), "total": total.replace(",", "")}
    cur = _REMIT_CUR.search(text[hit.start(): hit.end() + 20])
    out["currency"] = cur.group(1) if cur else "NTD"
    return out


def parse_terms(contract_text: str, remit_text: str) -> ContractTerms | None:
    start, end = parse_term(contract_text)
    remit = parse_remit(remit_text)
    terms = ContractTerms(
        start=start, end=end, bank=remit.get("bank", ""), account=remit.get("account", ""),
        amount=remit.get("amount", ""), total=remit.get("total", ""), currency=remit.get("currency", ""),
    )
    return None if terms.is_empty() else terms


_FIELDS = ("start", "end", "bank", "account", "amount", "total", "currency")


def format_terms(terms: ContractTerms | None) -> str:
    """`起|迄|銀行|帳號|未稅|含稅|幣別`；讀不到是 `-`（記下來，不要每天重抓）。"""
    if terms is None:
        return "-"
    return "|".join(getattr(terms, f) for f in _FIELDS)


def parse_terms_value(text: str) -> ContractTerms | None:
    if not text or text == "-":
        return None
    parts = text.split("|")
    if len(parts) != len(_FIELDS):
        return None
    return ContractTerms(**dict(zip(_FIELDS, parts)))
