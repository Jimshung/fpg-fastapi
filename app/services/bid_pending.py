"""還沒投標、但想投的案件：挑選、做成「台塑待投」日曆事件、早上摘要。純函式，不連網。

挑選規則：Notion 勾「不投」一定排除；勾「想投」一定列入；其餘看品名有沒有命中追蹤類別的關鍵字。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from app.services.bid_calendar import CHANNELS, build_event, diff_events

CATEGORIES = {
    "A": ("回收料", ("回收", "廢鐵", "不銹鋼", "電線電纜", "紙箱", "易開罐")),
    "B": ("搬運車輛", ("堆高機", "托板車", "拖板車", "貨車", "曳引車")),
    "C": ("電力", ("變壓器", "高壓盤", "配電盤", "開關箱", "馬達")),
    "D": ("冷凍空壓", ("冷凍機", "冰水機", "壓縮機", "鍋爐", "熱交換器")),
    "E": ("槽體", ("儲槽", "貯槽", "儲油槽", "砂濾槽")),
    "F": ("製程機台", ("BOPP", "膠布機", "染色機", "乾燥機", "電鍍機", "不織布")),
}
WANT, SKIP = "想投", "不投"
SUMMARY_LIMIT = 8


def keywords_for(letters: str) -> tuple[str, ...]:
    return tuple(w for c in letters.upper() if c in CATEGORIES for w in CATEGORIES[c][1])


def pcc_keywords(letters: str, extra: str) -> tuple[str, ...]:
    """PCC 速覽用：追蹤類別的詞，再加 PCC 專用詞（逗號、頓號或空白分隔）。"""
    return keywords_for(letters) + tuple(w for w in re.split(r"[,，、\s]+", extra) if w)


def selected(info: dict | None, keywords: tuple[str, ...]) -> bool:
    """info = {"items": 品名文字, "want": bool, "skip": bool}；Notion 沒有這案就不列。"""
    if not info or info["skip"]:
        return False
    return info["want"] or any(w.lower() in info["items"].lower() for w in keywords)


def _item_name(items: str) -> str:
    # 品名欄格式是「<品名>｜數量/單位」，標題只留品名
    first = " ".join(items.strip().split("\n")[0].split("｜")[0].strip("<> ").split())
    return first[:20] or "品名見 Notion"


def pending_event(channel: str, case: dict, info: dict) -> dict:
    event = build_event(channel, {**case, "quote": None})
    due = f"{case['due'][5:7]}/{case['due'][8:10]} {(case.get('due_time') or '00:00')[:5]}"
    return {
        **event,
        "summary": f"未投標 {case['id']}｜{_item_name(info['items'])}",
        "description": f"截止：{due}\n{info['items'][:500]}\n交貨地點：{case.get('place', '')}",
        "reminders": {"useDefault": False, "overrides": []},  # 只靠早上那一則，不逐件跳提醒
    }


def pending_events(overview: dict, infos: dict, keywords: tuple[str, ...]) -> list[dict]:
    return [
        pending_event(channel, case, infos[case["id"]])
        for channel in CHANNELS
        for case in overview.get(channel, {}).get("cases", [])
        if case["col"] != "quoted" and case["due"] and selected(infos.get(case["id"]), keywords)
    ]


def plan_pending(overview: dict, existing: list[dict], current: list[dict], now: datetime, complete: bool):
    """回傳 (要處理的變動, 要刪掉的事件 id)。已投標或不再追蹤的刪掉；從清單消失的才通知。"""
    listed = {
        f"{c['id']}/{c['cnt']}" for ch in CHANNELS for c in overview.get(ch, {}).get("cases", [])
    }
    keep = {e["id"] for e in current}
    drop = {
        e["id"] for e in existing
        if e["id"] not in keep and e["extendedProperties"]["private"]["case"] in listed
    }
    rest = [e for e in existing if e["id"] not in drop]
    return diff_events(rest, current, now, complete), sorted(drop)


def morning_summary(events: list[dict], now: datetime) -> str:
    """今天到下一個工作日截止、還沒投的案件；沒有就回傳空字串。"""
    last = now.date() + timedelta(days=1)
    while last.weekday() >= 5:
        last += timedelta(days=1)
    due = sorted(
        (datetime.fromisoformat(e["end"]["dateTime"]), e["summary"].removeprefix("未投標 "))
        for e in events
    )
    due = [(end, name) for end, name in due if now < end and end.date() <= last]
    if not due:
        return ""
    lines = [f"⏰ 快截止還沒投：{len(due)} 件"]
    for end, name in due[:SUMMARY_LIMIT]:
        day = "今天" if end.date() == now.date() else end.strftime("%m/%d")
        lines.append(f"・{day} {end:%H:%M}｜{name}")
    if len(due) > SUMMARY_LIMIT:
        lines.append(f"還有 {len(due) - SUMMARY_LIMIT} 件，見「台塑待投」日曆")
    return "\n".join(lines)
