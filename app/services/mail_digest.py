"""FPG 公告信件：表格版面、分信、附件編碼（不做網路 I/O）。

compose_message 與 announce_label 也供 PCC 公告信使用。
"""
from __future__ import annotations

import base64
import html
import mimetypes
from dataclasses import dataclass, field
from datetime import datetime
from email import encoders
from email.header import Header
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

# 每封原始附件上限；base64 編碼後約 23MB，低於信箱常見的 25MB
RAW_LIMIT = 17 * 1024 * 1024
OVERSIZE_NOTE = "附件過大未附上，請開 Notion"

_TD = "border:1px solid #999;padding:7px 6px;vertical-align:top;word-break:break-word;"
_TABLE = (
    "width:100%;max-width:640px;border-collapse:collapse;"
    "table-layout:fixed;font-size:14px;line-height:1.45"
)


@dataclass
class MailCase:
    page_id: str
    case_no: str
    page_url: str = ""
    case_type: str = ""
    announce_date: str = ""  # YYYY-MM-DD
    deadline: str = ""  # YYYY-MM-DD
    items_text: str = ""
    quality: str = ""
    location: str = ""
    pickup_period: str = ""
    contact: str = ""
    company: str = ""
    vendor_notes: str = ""
    files: list[Path] = field(default_factory=list)
    note: str = ""  # 沒有附件時顯示的原因


def sort_cases(cases: list[MailCase]) -> list[MailCase]:
    return sorted(cases, key=lambda c: (c.deadline or "9999", c.case_no))


def pack(cases: list[MailCase], limit: int = RAW_LIMIT) -> list[list[MailCase]]:
    """依序分信；單一案件超過上限就拿掉附件並註明。"""
    groups: list[list[MailCase]] = []
    current: list[MailCase] = []
    size = 0
    for case in cases:
        case_size = sum(f.stat().st_size for f in case.files)
        if case_size > limit:
            case.files, case.note, case_size = [], OVERSIZE_NOTE, 0
        if current and size + case_size > limit:
            groups.append(current)
            current, size = [], 0
        current.append(case)
        size += case_size
    if current:
        groups.append(current)
    return groups


def parse_items(items_text: str) -> list[tuple[str, str]]:
    """「<品名>｜數量」逐行拆成 (品名, 數量)。"""
    result = []
    for line in items_text.splitlines():
        if not line.strip():
            continue
        name, _, qty = line.partition("｜")
        name = name.strip()
        if name.startswith("<") and name.endswith(">"):
            name = name[1:-1]
        result.append((name, qty.strip()))
    return result


def short_item(items_text: str, limit: int = 30) -> str:
    items = parse_items(items_text)
    if not items:
        return ""
    name, qty = items[0]
    if len(name) > limit:
        name = name[: limit - 1] + "…"
    if len(items) > 1:
        return f"{name}（共 {len(items)} 項）"
    return f"{name} {qty}".strip()


def _slash(iso: str) -> str:
    return iso[:10].replace("-", "/")


def _month_day(iso: str) -> str:
    return _slash(iso)[5:] if iso else "未列"


def announce_label(cases: list[MailCase]) -> str:
    dates = sorted({c.announce_date[:10] for c in cases if c.announce_date})
    if not dates:
        return "公告"
    first, last = _month_day(dates[0]), _month_day(dates[-1])
    return first if first == last else f"{first}–{last}"


def _by_deadline(cases: list[MailCase]) -> dict[str, list[MailCase]]:
    groups: dict[str, list[MailCase]] = {}
    for case in cases:
        groups.setdefault(case.deadline[:10], []).append(case)
    return groups


def render(
    cases: list[MailCase], group: list[MailCase], index: int, total: int
) -> tuple[str, str]:
    """回傳 (HTML, 純文字)。cases 是這一批全部案件，group 是本封案件。"""
    e = html.escape
    label = announce_label(cases)
    by_deadline = _by_deadline(cases)
    summary = "・".join(
        f"{_month_day(d)} 截止 {len(v)} 案" for d, v in by_deadline.items()
    )
    title = f"FPG {label} 公告，本次 {len(cases)} 案"
    parts = [
        '<div style="font-family:sans-serif;font-size:15px;line-height:1.5">',
        f"<div style='font-size:19px;font-weight:bold'>{e(title)}</div>",
        f"<div style='margin:4px 0 12px'>{e(summary)}</div>",
    ]
    plain = [title, summary]
    if total > 1:
        note = f"附件分成 {total} 封寄出，這是第 {index} 封。"
        parts.append(f"<p>{note}</p>")
        plain.append(note)

    if index == 1:
        parts.append(
            f"<table style='{_TABLE}'><colgroup><col style='width:31%'>"
            "<col style='width:55%'><col style='width:14%'></colgroup>"
        )
        for deadline, members in by_deadline.items():
            heading = f"{_month_day(deadline)} 截止（{len(members)} 案）"
            parts.append(
                f"<tr><td colspan='3' style='{_TD}background:#fde2e2;"
                f"color:#8a0f0f;font-weight:bold'>{e(heading)}</td></tr>"
            )
            plain.append(f"\n{heading}")
            for case in members:
                count = f"📎{len(case.files)}" if case.files else "—"
                item = short_item(case.items_text)
                parts.append(
                    f"<tr><td style='{_TD}font-size:12px;font-weight:bold'>"
                    f"{e(case.case_no)}</td><td style='{_TD}'>{e(item)}</td>"
                    f"<td style='{_TD}font-size:12px'>{count}</td></tr>"
                )
                plain.append(f"{case.case_no}｜{item}｜{count}")
        parts.append("</table>")

    parts.append(
        "<div style='font-size:17px;font-weight:bold;margin-top:20px'>"
        "本封案件明細</div>"
    )
    for case in group:
        heading = case.case_no
        if case.case_type:
            heading += f"（{case.case_type}）"
        parts.append(
            f"<table style='{_TABLE};margin-top:14px'><colgroup>"
            "<col style='width:25%'><col style='width:75%'></colgroup>"
            f"<tr><td colspan='2' style='{_TD}background:#dbeafe;color:#0c3a70;"
            f"font-weight:bold'>{e(heading)}</td></tr>"
        )
        plain.append(f"\n{heading}")

        def row(name: str, value: str, style: str = "") -> None:
            content = e(value).replace("\n", "<br>")
            if style:
                content = f"<span style='{style}'>{content}</span>"
            parts.append(
                f"<tr><td style='{_TD}background:#eeeeee;color:#333333'>{e(name)}</td>"
                f"<td style='{_TD}'>{content}</td></tr>"
            )
            plain.append(f"{name}：{value}")

        row("截止", _slash(case.deadline) or "未列", "color:#e5484d;font-weight:bold")
        items = "\n".join(
            f"{n}｜{q}" if q else n for n, q in parse_items(case.items_text)
        )
        for name, value in [
            ("品名數量", items),
            ("品質", case.quality),
            ("提貨地點", case.location),
            ("提貨期限", case.pickup_period),
            ("聯絡人", case.contact),
            ("公司", case.company),
            ("配合事項", case.vendor_notes),
        ]:
            if value:
                row(name, value)
        if case.files:
            prefix = f"{case.case_no}_"
            names = [
                f.name[len(prefix) :] if f.name.startswith(prefix) else f.name
                for f in case.files
            ]
            row(f"附件 {len(names)}", "\n".join(names))
        else:
            row("附件", case.note or "無附件")
        parts.append("</table>")
        if case.page_url:
            parts.append(
                f"<div style='margin-top:5px'><a href='{e(case.page_url)}'>"
                "開啟 Notion 案件頁</a></div>"
            )
            plain.append(case.page_url)
    parts.append("</div>")
    return "".join(parts), "\n".join(plain)


def _encoded_word(text: str) -> str:
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return f"=?UTF-8?B?{encoded}?="


def _attach(message: MIMEMultipart, path: Path) -> None:
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    # 中文檔名用 RFC 2047：Python 預設的 RFC 2231 寫法在實際收信端會變成問號
    name = path.name if path.name.isascii() else _encoded_word(path.name)
    part = MIMEBase(*content_type.split("/", 1))
    part.replace_header("Content-Type", content_type)
    part.set_param("name", name)
    part.set_payload(path.read_bytes())
    encoders.encode_base64(part)
    part.add_header("Content-Disposition", "attachment", filename=name)
    message.attach(part)


def build_message(
    cases: list[MailCase],
    group: list[MailCase],
    *,
    index: int,
    total: int,
    sender: str,
    recipient: str,
    sent_at: datetime,
) -> MIMEMultipart:
    subject = f"【FPG {announce_label(cases)}】{len(cases)} 案公告 {sent_at:%H:%M}"
    if total > 1:
        subject += f"（{index}/{total}）"
    body_html, body_plain = render(cases, group, index, total)
    return compose_message(
        subject,
        sender=sender,
        recipient=recipient,
        body_html=body_html,
        body_plain=body_plain,
        files=[path for case in group for path in case.files],
    )


def compose_message(
    subject: str,
    *,
    sender: str,
    recipient: str,
    body_html: str,
    body_plain: str,
    files: list[Path] | None = None,
) -> MIMEMultipart:
    message = MIMEMultipart("mixed")
    message["Subject"] = Header(subject, "utf-8")
    message["From"] = sender
    message["To"] = recipient
    body = MIMEMultipart("alternative")
    body.attach(MIMEText(body_plain, "plain", "utf-8"))
    body.attach(MIMEText(body_html, "html", "utf-8"))
    message.attach(body)
    for path in files or []:
        _attach(message, path)
    return message
