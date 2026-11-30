"""PCC 財物變賣公告信：短總覽＋一案一卡（不做網路 I/O）。"""
from __future__ import annotations

import html
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.services.mail_digest import announce_label

TAIPEI = timezone(timedelta(hours=8))
OVERVIEW_NAME_LIMIT = 30

_CELL = "border-bottom:1px solid #999;padding:5px 4px;vertical-align:top;word-break:break-word;"


@dataclass
class PccMailCase:
    page_id: str
    name: str
    page_url: str = ""
    source_url: str = ""
    announce_date: str = ""  # YYYY-MM-DD
    deadline: str = ""  # YYYY-MM-DD 或 ISO datetime
    open_time: str = ""
    reserve_price: str = ""
    org_name: str = ""
    location: str = ""
    contact: str = ""


def split_when(value: str) -> tuple[str, str]:
    """ISO 字串 → (YYYY-MM-DD, HH:MM)，帶時區者換算成台北時間；沒有時間則空字串。"""
    raw = (value or "").strip()
    if len(raw) <= 10:
        return raw, ""
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw[:10], ""
    if moment.tzinfo:
        moment = moment.astimezone(TAIPEI)
    return moment.date().isoformat(), f"{moment:%H:%M}"


def sort_pcc_cases(cases: list[PccMailCase]) -> list[PccMailCase]:
    def key(case: PccMailCase):
        day, time = split_when(case.deadline)
        return day or "9999", time, case.name

    return sorted(cases, key=key)


def clip_name(name: str, limit: int = OVERVIEW_NAME_LIMIT) -> str:
    name = " ".join(name.split())
    return name if len(name) <= limit else name[: limit - 1] + "…"


def _day_label(day: str, announce_year: str) -> str:
    if not day:
        return "未列"
    label = f"{day[5:7]}/{day[8:10]}"
    return label if day[:4] == announce_year else f"{day[:4]}/{label}"


def _open_label(value: str) -> str:
    day, time = split_when(value)
    if not day:
        return "未列"
    return f"{day[5:7]}/{day[8:10]} {time}".strip()


def render_pcc(cases: list[PccMailCase]) -> tuple[str, str]:
    """回傳 (HTML, 純文字)；cases 需已依截止投標排序。"""
    e = html.escape
    label = announce_label(cases)
    announce_year = max((c.announce_date[:4] for c in cases), default="")
    groups: dict[str, list[PccMailCase]] = {}
    for case in cases:
        groups.setdefault(split_when(case.deadline)[0], []).append(case)

    title = f"PCC {label} 公告，本次 {len(cases)} 案"
    parts = [
        '<div style="font-family:sans-serif;font-size:15px;line-height:1.55;max-width:640px">',
        f"<div style='font-size:19px;font-weight:bold;margin-bottom:8px'>{e(title)}</div>",
        "<table style='width:100%;border-collapse:collapse;table-layout:fixed;"
        "font-size:13px;line-height:1.4'><colgroup><col style='width:20%'>"
        "<col style='width:80%'></colgroup>",
    ]
    plain = [title, ""]
    for day, members in groups.items():
        day_label = _day_label(day, announce_year)
        for index, case in enumerate(members):
            shown = ""
            if index == 0:
                shown = e(day_label)
                if day_label.count("/") == 2:
                    # 跨年日期在窄欄會被折斷：月日在上、年份在下
                    year, month_day = day_label.split("/", 1)
                    shown = f"{month_day}<br><span style='font-size:11px'>{year}</span>"
            name = clip_name(case.name)
            parts.append(
                f"<tr><td style='{_CELL}color:#e5484d;font-weight:bold'>{shown}</td>"
                f"<td style='{_CELL}'>{e(name)}</td></tr>"
            )
            plain.append(f"{day_label}　{name}")
    parts.append("</table>")

    for day, members in groups.items():
        heading = f"{_day_label(day, announce_year)} 截止（{len(members)} 案）"
        parts.append(
            "<div style='margin:18px 0 8px;padding:6px 9px;background:#fde2e2;"
            f"color:#8a0f0f;font-weight:bold'>{e(heading)}</div>"
        )
        plain.append(f"\n== {heading} ==")
        for case in members:
            time = split_when(case.deadline)[1]
            price = case.reserve_price or "未列"
            schedule = f"截止 {time or '時間未列'}・開標 {_open_label(case.open_time)}"
            parts.append(
                "<div style='border:1px solid #999;border-radius:8px;padding:9px 11px;"
                "margin-bottom:10px;word-break:break-word'>"
                f"<div style='font-weight:bold;font-size:16px'>{e(case.name)}</div>"
                f"底價 <b>{e(price)}</b><br>{e(schedule)}"
            )
            plain.extend(["", case.name, f"底價 {price}", schedule])
            for value in (case.org_name, case.location, case.contact):
                if value:
                    parts.append(f"<br>{e(value).replace(chr(10), '<br>')}")
                    plain.append(value)
            links = []
            for text, url in (
                ("政府採購網公告", case.source_url),
                ("Notion 案件頁", case.page_url),
            ):
                if url:
                    links.append(f"<a href='{e(url)}'>{text}</a>")
                    plain.append(f"{text}：{url}")
            if links:
                parts.append(f"<div style='margin-top:5px'>{'・'.join(links)}</div>")
            parts.append("</div>")
    parts.append("</div>")
    return "".join(parts), "\n".join(plain)


def pcc_subject(cases: list[PccMailCase], sent_at: datetime) -> str:
    return f"【PCC {announce_label(cases)}】{len(cases)} 案公告 {sent_at:%H:%M}"
