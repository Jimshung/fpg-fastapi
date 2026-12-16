"""競標截止前的報價追蹤：挑出今天截止、已報價的競標案，整理成 Telegram 訊息。純函式，不連網。

報價單頁面若帶有排名或目前最高價等字樣，原文擷取附在訊息裡；沒有就明講頁面上沒有。
"""
from __future__ import annotations

import html as htmllib
import re
from datetime import datetime, timedelta

_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
# 競標頁面可能出現的排名／他人價格字樣
RANK_WORDS = ("排名", "名次", "最高價", "最高標", "最低價", "目前最高", "領先", "得標價")
_SNIPPET = 60
_MAX_SNIPPETS = 6


def flat_text(html: str) -> str:
    text = _TAG_RE.sub(" ", _SCRIPT_RE.sub(" ", _COMMENT_RE.sub("", html)))
    return re.sub(r"\s+", " ", htmllib.unescape(text).replace("\xa0", " ")).strip()


def ranking_snippets(html: str) -> list[str]:
    """報價單頁面上提到排名／最高價的片段（前後各取一段原文），沒有就回傳空串列。"""
    text = flat_text(html)
    found: list[tuple[int, int]] = []
    for word in RANK_WORDS:
        for m in re.finditer(re.escape(word), text):
            start, end = max(0, m.start() - _SNIPPET // 2), min(len(text), m.end() + _SNIPPET)
            if found and start <= found[-1][1] and found[-1][0] <= end:
                continue
            found.append((start, end))
    found.sort()
    merged: list[list[int]] = []
    for start, end in found:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [text[s:e].strip() for s, e in merged[:_MAX_SNIPPETS]]


def due_today(case: dict, today: str) -> bool:
    return case.get("due") == today and case.get("state") == "已報價"


def quote_total(detail: dict | None) -> tuple[float, int]:
    """報價單合計金額與有報價的品項數。"""
    if not detail:
        return 0.0, 0
    priced = [i for i in detail.get("items", []) if i.get("amount")]
    return sum(float(i["amount"]) for i in priced), len(priced)


def case_message(case: dict, snippets: list[str], previous_due: str = "") -> str:
    total, count = quote_total(case.get("quote"))
    lines = [f"▪️ {case['id']}　截止 {case.get('due_time') or '?'}"]
    if previous_due and previous_due != case.get("due_time"):
        lines.append(f"⏰ 截止時間變動：{previous_due} → {case.get('due_time')}")
    if count:
        lines.append(f"我的報價：NT$ {total:,.0f}（{count} 項）")
    else:
        lines.append("我的報價：報價單讀不到")
    if snippets:
        lines.append("頁面上的排名／價格資訊：")
        lines.extend(f"・{s}" for s in snippets)
    else:
        lines.append("報價單頁面上沒有排名或他人價格資訊")
    return "\n".join(lines)


def round_message(stamp: str, parts: list[str]) -> str:
    head = f"📊 競標追蹤 {stamp}"
    if not parts:
        return f"{head}\n今天沒有已報價、尚未截止的競標案"
    return "\n\n".join([head, *parts])


WINDOW_MIN = 60  # 截止前多少分鐘開始發訊
LEAD_MIN = 120  # 日曆同步每小時跑一次：截止前 2 小時內就先啟動追蹤，才不會錯過


def due_at(case: dict, tz) -> datetime | None:
    try:
        return datetime.strptime(
            f"{case['due']} {case.get('due_time') or '23:59:00'}", "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=tz)
    except (KeyError, ValueError):
        return None


def watch_start(overview: dict, now: datetime, lead_min: int = LEAD_MIN) -> str:
    """日曆同步用：有已報價競標案在 lead_min 分鐘內截止，就回傳追蹤開始時間 HH:MM，否則空字串。"""
    dues = [
        d for c in overview.get("cmp", {}).get("cases", [])
        if c.get("state") == "已報價" and (d := due_at(c, now.tzinfo))
        and now < d <= now + timedelta(minutes=lead_min)
    ]
    if not dues:
        return ""
    return max(now, min(dues) - timedelta(minutes=WINDOW_MIN)).strftime("%H:%M")
