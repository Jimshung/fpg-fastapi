"""競標截止當天的單價排行追蹤：挑出今天截止、已報價的競標案，整理成 Telegram 訊息。純函式，不連網。

12–15 點由投標日曆每小時檢查（第一次固定報，之後排行有變才報），上次的排行記在日曆事件裡。
16:00–17:00 每 10 分鐘一律報；17:00–18:00（有人加價會自動延長）排行有變才報。
"""
from __future__ import annotations

import html as htmllib
import re
from datetime import datetime, timedelta

from app.services.bid_calendar import Change, build_event

_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
# 報價單每個有報價的品項下方各一行：「目前本項網路競標單價排行: 1」
_RANK_RE = re.compile(r"網路競標單價排行\s*[:：]\s*(\d+)")

WINDOW_MIN = 60  # 截止前多少分鐘開始每輪必報
LEAD_MIN = 120  # 日曆同步每小時跑一次：截止前 2 小時內就先啟動追蹤，才不會錯過
CLOSE_HOUR = 17  # 競標原定截止時刻
EXTENDED_HOUR = 18  # 截止前 10 分鐘有人加價，自動延長到這時
HOURLY_FROM = 12  # 截止當天從幾點起每小時檢查排行
HOURLY_UNTIL = 16  # 這時起交給每 10 分鐘的追蹤


def flat_text(html: str) -> str:
    text = _TAG_RE.sub(" ", _SCRIPT_RE.sub(" ", _COMMENT_RE.sub("", html)))
    return re.sub(r"\s+", " ", htmllib.unescape(text).replace("\xa0", " ")).strip()


def parse_ranks(html: str) -> list[str]:
    """各品項目前的單價排行，依報價單上的順序；頁面沒有就回傳空串列。"""
    return _RANK_RE.findall(flat_text(html))


def due_today(case: dict, today: str) -> bool:
    return case.get("due") == today and case.get("state") == "已報價"


def quote_total(detail: dict | None) -> tuple[float, int]:
    """報價單合計金額與有報價的品項數。"""
    if not detail:
        return 0.0, 0
    priced = [i for i in detail.get("items", []) if i.get("amount")]
    return sum(float(i["amount"]) for i in priced), len(priced)


def rank_lines(ranks: list[str], quote: dict | None) -> list[str]:
    if not ranks:
        return ["單價排行：讀不到，請上台塑網確認"]
    if len(ranks) == 1:
        return [f"目前單價排行：第 {ranks[0]}"]
    priced = [i for i in (quote or {}).get("items", []) if i.get("price")]
    names = (
        [i.get("desc") or i.get("material") for i in priced] if len(priced) == len(ranks)
        else [f"第 {n} 個報價品項" for n in range(1, len(ranks) + 1)]
    )
    return ["目前單價排行："] + [f"・{name}：第 {rank}" for name, rank in zip(names, ranks)]


def case_message(
    case: dict, ranks: list[str], previous_due: str = "", previous_ranks: list[str] | None = None
) -> str:
    total, count = quote_total(case.get("quote"))
    lines = [f"▪️ {case['id']}　截止 {case.get('due_time') or '?'}"]
    if previous_due and previous_due != case.get("due_time"):
        lines.append(f"⏰ 截止時間變動：{previous_due} → {case.get('due_time')}")
    if previous_ranks and ranks and previous_ranks != ranks:
        lines.append(f"🚨 排行變動：{'、'.join(previous_ranks)} → {'、'.join(ranks)}")
    lines += rank_lines(ranks, case.get("quote"))
    if count:
        lines.append(f"我的報價：NT$ {total:,.0f}（{count} 項）")
    else:
        lines.append("我的報價：報價單讀不到")
    return "\n".join(lines)


def round_message(stamp: str, parts: list[str]) -> str:
    head = f"📊 競標追蹤 {stamp}"
    if not parts:
        return f"{head}\n今天沒有已報價、尚未截止的競標案"
    return "\n\n".join([head, *parts])


def due_at(case: dict, tz) -> datetime | None:
    try:
        return datetime.strptime(
            f"{case['due']} {case.get('due_time') or '23:59:00'}", "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=tz)
    except (KeyError, ValueError):
        return None


def _hour(when: datetime, hour: int) -> datetime:
    return when.replace(hour=hour, minute=0, second=0, microsecond=0)


def base_deadline(due: datetime) -> datetime:
    """原定截止時刻；清單改顯示延長後的 18:00 時仍以 17:00 為準。"""
    return min(due, _hour(due, CLOSE_HOUR))


def window_end(due: datetime) -> datetime:
    """追蹤到什麼時候：17:00 截止的案件可能延長，一路看到 18:00。"""
    return max(due, _hour(due, EXTENDED_HOUR)) if due >= _hour(due, CLOSE_HOUR) else due


def report_all(due: datetime, now: datetime) -> bool:
    """這一輪是否不論有無變動都發（到原定截止那一分鐘為止）。"""
    return now.replace(second=0, microsecond=0) <= base_deadline(due)


def watch_start(overview: dict, now: datetime, lead_min: int = LEAD_MIN) -> str:
    """日曆同步用：有已報價競標案快截止（或還在延長時段），回傳追蹤開始時間 HH:MM，否則空字串。"""
    dues = [
        d for c in overview.get("cmp", {}).get("cases", [])
        if c.get("state") == "已報價" and (d := due_at(c, now.tzinfo))
        and now < window_end(d) and d <= now + timedelta(minutes=lead_min)
    ]
    if not dues:
        return ""
    return max(now, base_deadline(min(dues)) - timedelta(minutes=WINDOW_MIN)).strftime("%H:%M")


def rank_changes(
    existing: list[dict], overview: dict, ranks: dict[tuple[str, str], list[str]], now: datetime
) -> list[Change]:
    """截止當天 12–15 點的每小時檢查。每案都回寫事件（記住排行），有話要說才帶訊息。"""
    if not HOURLY_FROM <= now.hour < HOURLY_UNTIL:
        return []
    old = {e["id"]: e for e in existing}
    today = now.date().isoformat()
    changes: list[Change] = []
    for case in overview.get("cmp", {}).get("cases", []):
        due = due_at(case, now.tzinfo)
        if not (due_today(case, today) and due and due > now):
            continue
        event = build_event("cmp", case)
        before = old.get(event["id"])
        private = before["extendedProperties"]["private"] if before else {}
        # 這次抓不到報價單：沿用日曆上原本的金額，不要蓋掉
        if event["extendedProperties"]["private"]["priced"] == "0" and private.get("priced") == "1":
            event = {**event, **{k: before[k] for k in ("summary", "description", "extendedProperties")}}
        current = ranks.get((case["id"], case["cnt"]), [])
        value = ",".join(current) or "?"
        previous = private.get("rank") if private.get("rank_day") == today else None
        message = ""
        if previous != value:
            before_ranks = previous.split(",") if previous and previous != "?" else None
            message = f"📊 競標排行 {now:%H:%M}\n\n" + case_message(case, current, previous_ranks=before_ranks)
        props = {**event["extendedProperties"]["private"], "rank": value, "rank_day": today}
        changes.append(Change("rank", {**event, "extendedProperties": {"private": props}}, message))
    return changes
