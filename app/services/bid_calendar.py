"""已投標、未截止的案件 → Google 日曆事件，並比對截止時間有沒有被改。純函式，不連網。

輸入是 fetch_bid_overview() 的結果；上次的狀態就是日曆上現有的事件，不另外存檔。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))
CHANNELS = {"gen": "標案", "cmp": "競標"}
EVENT_LENGTH = timedelta(minutes=15)  # 事件結束時刻 = 截止時刻；最短提醒是距截止 15 分鐘，事件不能比它短
# 距離截止的提醒（分鐘）：半天、2 小時、50 分鐘、15 分鐘。Google 的提醒是從事件「開始」算，
# 開始 = 截止 - EVENT_LENGTH，所以要先扣掉 EVENT_LENGTH（不能是負的）。
REMIND_BEFORE_DEADLINE = (12 * 60, 120, 50, 15)
REMINDER_MINUTES = tuple(m - int(EVENT_LENGTH.total_seconds() // 60) for m in REMIND_BEFORE_DEADLINE)


@dataclass(frozen=True)
class Change:
    kind: str  # new／earlier／later／price／gone
    event: dict
    message: str = ""  # Telegram 文字；空字串代表只更新日曆


def _deadline(case: dict) -> datetime:
    # 沒有時間就當天 00:00：寧可早提醒，不要晚
    raw = f"{case['due']} {case.get('due_time') or '00:00:00'}"
    return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TAIPEI)


def quote_total(quote: dict | None) -> float | None:
    """有報價品項的未稅合計；報價單抓不到或有品項算不出金額就回傳 None。"""
    priced = [i for i in (quote or {}).get("items", []) if i["price"]]
    if not priced or any(i["amount"] is None for i in priced):
        return None
    return sum(i["amount"] for i in priced)


def _money(total: float | None, currency: str) -> str:
    return "金額見台塑網" if total is None else f"{currency or 'TWD'} {total:,.0f}"


def _short(when: datetime) -> str:
    return when.strftime("%m/%d %H:%M")


def build_event(channel: str, case: dict) -> dict:
    """Google Calendar API 的事件格式。同一案號＋次數永遠是同一個事件 id。"""
    end = _deadline(case)
    quote = case.get("quote") or {}
    money = _money(quote_total(quote), quote.get("currency", ""))
    lines = [f"截止：{_short(end)}", f"投標合計（未稅）：{money}"]
    for item in quote.get("items", []):
        if item["price"]:
            lines.append(f"・{item['desc'] or item['material']}：{item['price']}/{item['unit']} × {item['buy_qty']}")
    lines += [f"交貨地點：{case.get('place', '')}", f"報價時間：{case.get('state_at', '')}"]
    key = f"{channel}/{case['id']}/{case['cnt']}"
    return {
        "status": "confirmed",  # 手動刪掉的事件再寫入時要復原
        "id": hashlib.sha1(key.encode()).hexdigest(),  # 事件 id 只接受 a-v 與 0-9
        "summary": f"{CHANNELS[channel]}截止 {case['id']}｜{money}",
        "description": "\n".join(lines),
        "start": {"dateTime": (end - EVENT_LENGTH).isoformat(), "timeZone": "Asia/Taipei"},
        "end": {"dateTime": end.isoformat(), "timeZone": "Asia/Taipei"},
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": m} for m in REMINDER_MINUTES],
        },
        "extendedProperties": {"private": {
            "case": f"{case['id']}/{case['cnt']}",
            "priced": "1" if quote.get("items") else "0",
        }},
    }


def quoted_events(overview: dict) -> list[dict]:
    """清單上所有已報價案件（含截止時間已過的，用來看出被提早到現在之前）。"""
    return [
        build_event(channel, case)
        for channel in CHANNELS
        for case in overview.get(channel, {}).get("cases", [])
        if case["col"] == "quoted" and case["due"]
    ]


def lists_complete(overview: dict, columns: tuple[str, ...] = ("quoted",)) -> bool:
    """清單筆數是否和首頁數字一致；不一致時不能把「沒看到」當成消失。"""
    return all(
        sum(c["col"] == col for c in overview[ch]["cases"])
        >= sum(s.get(col, 0) for s in overview[ch].get("suppliers", []))
        for col in columns
        for ch in CHANNELS
        if ch in overview
    )


def _private(event: dict) -> dict:
    return event["extendedProperties"]["private"]


def _reminders(event: dict) -> list[int]:
    return sorted(o["minutes"] for o in event.get("reminders", {}).get("overrides", []))


def _end(event: dict) -> datetime:
    return datetime.fromisoformat(event["end"]["dateTime"])


def diff_events(existing: list[dict], current: list[dict], now: datetime, complete: bool = True) -> list[Change]:
    """比對日曆現有事件與台塑網現況，回傳需要處理的變動。"""
    old = {e["id"]: e for e in existing}
    changes: list[Change] = []
    for event in current:
        before = old.pop(event["id"], None)
        if before is None:
            if _end(event) > now:
                changes.append(Change("new", event))
            continue
        # 這次抓不到報價單：沿用日曆上原本的金額，不要蓋掉
        if _private(event)["priced"] == "0" and _private(before).get("priced") == "1":
            event = {**event, **{k: before[k] for k in ("summary", "description", "extendedProperties")}}
        case = _private(event)["case"]
        if _end(before) != _end(event):
            kind, word = ("earlier", "提早") if _end(event) < _end(before) else ("later", "延後")
            icon = "🚨" if kind == "earlier" else "🕒"
            message = f"{icon} {case} 截止{word}\n{_short(_end(before))} → {_short(_end(event))}\n{event['summary']}"
            changes.append(Change(kind, event, message))
        elif (_private(before).get("gone") or before.get("summary") != event["summary"]
              or _reminders(before) != _reminders(event)):  # 提醒時間改了：舊事件也要更新
            changes.append(Change("price", event))
    for event in old.values():
        # 已過截止時間的事件是正常結束；通知過消失的不重複通知
        if complete and _end(event) > now and not _private(event).get("gone"):
            case = _private(event)["case"]
            message = (
                f"⚠️ {case} 從已報價清單消失了\n原截止 {_short(_end(event))}，"
                "可能是提早截止或撤案，請上台塑網確認"
            )
            marked = {**event, "extendedProperties": {"private": {**_private(event), "gone": "1"}}}
            changes.append(Change("gone", marked, message))
    return changes
