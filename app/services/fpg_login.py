"""FPG 登入回應判讀與安全診斷（純函式，不連網）。

公開登入頁的前端檢查本身就寫著「帳號輸入錯誤」，所以不能看到關鍵字就當成
帳密錯誤：回應如果還是登入頁，只有比原本登入頁「多出來」的字樣才算數。
"""
from __future__ import annotations

import re
from collections import Counter
from enum import Enum


class LoginOutcome(str, Enum):
    SUCCESS = "success"
    CAPTCHA = "captcha"  # 驗證碼錯誤
    CREDENTIALS = "credentials"  # 網站回應帳密錯誤
    LOGIN_PAGE = "login_page"  # 又回到登入頁，沒有新增錯誤訊息
    UNKNOWN = "unknown"


CAPTCHA_KEYWORDS = ("驗證碼錯誤",)
CREDENTIAL_KEYWORDS = ("密碼錯誤", "帳號輸入錯誤", "無此帳號")
SUCCESS_KEYWORDS = ("標售公報", "標案管理")

_TEXT_LIMIT = 60
_ALERT_LIMIT = 3


def is_login_page(html: str) -> bool:
    return all(
        re.search(rf"""<input\b[^>]*\bname\s*=\s*["']?{name}\b""", html, re.I)
        for name in ("passwd", "vcode")
    )


def classify_login_response(html: str, login_page: str) -> LoginOutcome:
    """login_page 是送出帳密前抓到的登入頁，用來扣掉它自帶的字樣。"""
    returned_login_page = is_login_page(html)
    # 回應是登入頁、手上卻沒有可比對的原始登入頁時，無從分辨字樣來源
    comparable = not returned_login_page or is_login_page(login_page)

    def reported(keywords: tuple[str, ...]) -> bool:
        if not comparable:
            return False
        return any(
            html.count(kw) > (login_page.count(kw) if returned_login_page else 0)
            for kw in keywords
        )

    if reported(CAPTCHA_KEYWORDS):
        return LoginOutcome.CAPTCHA
    if reported(CREDENTIAL_KEYWORDS):
        return LoginOutcome.CREDENTIALS
    if returned_login_page:
        return LoginOutcome.LOGIN_PAGE
    if any(kw in html for kw in SUCCESS_KEYWORDS):
        return LoginOutcome.SUCCESS
    return LoginOutcome.UNKNOWN


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    """紀錄是公開的：遮掉帳密、網址、信箱、IP 與任何較長的英數字串。"""
    text = " ".join(text.split())
    for secret in secrets:
        if secret:
            text = re.sub(re.escape(secret), "***", text, flags=re.I)
    for pattern in (
        r"https?://\S+",
        r"[\w.+-]+@[\w.-]+",
        r"(?:\d{1,3}\.){3}\d{1,3}",
        r"[A-Za-z0-9]{4,}",
    ):
        text = re.sub(pattern, "***", text, flags=re.ASCII)
    return text[:_TEXT_LIMIT]


def _alerts(html: str) -> list[str]:
    return [m[1] for m in re.findall(r"""alert\s*\(\s*(["'])(.*?)\1""", html, re.S)]


def describe_login_response(
    *,
    status: int,
    elapsed_s: float,
    html: str,
    login_page: str,
    secrets: tuple[str, ...] = (),
) -> str:
    """一行診斷字串。不含完整網頁。"""
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    keywords = {
        kw: html.count(kw)
        for kw in CAPTCHA_KEYWORDS + CREDENTIAL_KEYWORDS + SUCCESS_KEYWORDS
        if kw in html
    }
    # 只列原本登入頁沒有的提示訊息
    new_alerts = list((Counter(_alerts(html)) - Counter(_alerts(login_page))).elements())
    return (
        f"HTTP={status} 耗時={elapsed_s:.2f}s 長度={len(html)} "
        f"是登入頁={'是' if is_login_page(html) else '否'} "
        f"標題={_redact(title.group(1), secrets) if title else '(無)'!r} "
        f"關鍵字={keywords} "
        f"新增提示={[_redact(a, secrets) for a in new_alerts[:_ALERT_LIMIT]]}"
    )
