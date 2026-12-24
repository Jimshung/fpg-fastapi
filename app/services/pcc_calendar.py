"""政府財物變賣：Notion 勾「想投」的案件 → Google 日曆事件。

事件放在投標日曆（和台塑同一個，才吃得到該日曆設定好的通知），
用 extendedProperties 的 source=pcc 和台塑事件分開。
"""
from __future__ import annotations

import hashlib
from datetime import datetime

from app.services import notion_mail_source as source
from app.services.bid_calendar import EVENT_LENGTH, REMINDER_MINUTES, TAIPEI, Change
from app.services.bid_pending import WANT

SOURCE = "pcc"


def is_pcc(event: dict) -> bool:
    return event.get("extendedProperties", {}).get("private", {}).get("source") == SOURCE


def wanted_filter(since: str) -> dict:
    return {"and": [
        {"property": WANT, "checkbox": {"equals": True}},
        {"property": "截止投標", "date": {"on_or_after": since}},
    ]}


def _when(raw: str) -> datetime:
    """Notion 的日期字串 → 台北時間；只有日期就當天 00:00（寧可早提醒）。"""
    value = datetime.fromisoformat(raw)
    return value.astimezone(TAIPEI) if value.tzinfo else value.replace(tzinfo=TAIPEI)


def _show(raw: str) -> str:
    if not raw:
        return "未列"
    return _when(raw).strftime("%m/%d %H:%M") if "T" in raw else f"{raw[5:7]}/{raw[8:10]}（未列時間）"


def pcc_event(page: dict) -> dict:
    def text(name: str) -> str:
        return source.prop_text(page, name).strip()

    end = _when(text("截止投標"))
    case = text("標案案號") or text("系統PK")
    name = text("財物名稱")
    url = ((page.get("properties") or {}).get("來源 URL") or {}).get("url") or ""
    lines = [
        f"截止投標：{_show(text('截止投標'))}",
        f"開標時間：{_show(text('開標時間'))}",
        f"開標地點：{text('開標地點') or '未列'}",
        f"機關：{text('機關名稱')}",
        f"財物：{name[:500]}",
        f"底價：{text('底價金額') or '未列'}",
        f"Notion：{page.get('url', '')}",
        f"公告：{url}",
    ]
    return {
        "status": "confirmed",
        # 用 Notion 頁面 id：同一頁永遠是同一個事件
        "id": hashlib.sha1(f"{SOURCE}/{page['id']}".encode()).hexdigest(),
        "summary": f"政府標案截止｜{name[:30] or case}",
        "location": text("開標地點"),
        "description": "\n".join(lines),
        "start": {"dateTime": (end - EVENT_LENGTH).isoformat(), "timeZone": "Asia/Taipei"},
        "end": {"dateTime": end.isoformat(), "timeZone": "Asia/Taipei"},
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": m} for m in REMINDER_MINUTES],
        },
        "extendedProperties": {"private": {"case": case, "source": SOURCE}},
    }


def plan_pcc(existing: list[dict], current: list[dict], now: datetime) -> tuple[list[Change], list[str]]:
    """回傳 (要寫入的變動, 要刪掉的事件 id)。取消勾選的未截止事件刪掉，已截止的留著。"""
    old = {e["id"]: e for e in existing}
    changes: list[Change] = []
    for event in current:
        before = old.pop(event["id"], None)
        end = datetime.fromisoformat(event["end"]["dateTime"])
        if before is None:
            if end > now:
                changes.append(Change("new", event))
            continue
        old_end = datetime.fromisoformat(before["end"]["dateTime"])
        if old_end != end:
            kind, word, icon = ("earlier", "提早", "🚨") if end < old_end else ("later", "延後", "🕒")
            message = f"{icon} {event['summary']}\n截止{word}：{old_end:%m/%d %H:%M} → {end:%m/%d %H:%M}"
            changes.append(Change(kind, event, message))
        elif any(before.get(k, "") != event[k] for k in ("summary", "description", "location")):
            changes.append(Change("updated", event))
    drop = [e["id"] for e in old.values() if datetime.fromisoformat(e["end"]["dateTime"]) > now]
    return changes, sorted(drop)
