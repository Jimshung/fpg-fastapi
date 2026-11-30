"""寄信用的 Notion 讀寫：挑未寄案件、下載附件 ZIP、標記寄信時間。"""
from __future__ import annotations

import hashlib
import re
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

from app.services.mail_digest import MailCase
from app.services.notion_archive_service import NotionArchiveService
from app.services.notion_zip_contents import prepare_zip_members
from app.services.pcc_mail_digest import PccMailCase

SENT_PROPERTY = "寄信時間"


class AttachmentError(RuntimeError):
    """應有附件但無法完整取得；訊息不可含下載網址（含簽章，紀錄是公開的）。"""


def prop_text(page: dict, name: str) -> str:
    prop = (page.get("properties") or {}).get(name) or {}
    kind = prop.get("type")
    value = prop.get(kind)
    if kind in ("title", "rich_text"):
        return "".join(t.get("plain_text", "") for t in value or [])
    if kind == "select":
        return (value or {}).get("name", "")
    if kind == "date":
        return (value or {}).get("start") or ""
    return ""


def to_mail_case(page: dict) -> MailCase:
    return MailCase(
        page_id=page["id"],
        case_no=prop_text(page, "標售案號"),
        page_url=page.get("url", ""),
        case_type=prop_text(page, "案件類型"),
        announce_date=prop_text(page, "公告日"),
        deadline=prop_text(page, "報價截止日"),
        items_text=prop_text(page, "品名規格/標售數量"),
        quality=prop_text(page, "品質說明"),
        location=prop_text(page, "提貨地點"),
        pickup_period=prop_text(page, "提貨期限"),
        contact=prop_text(page, "廠區聯絡人"),
        company=prop_text(page, "委託公司"),
        vendor_notes=prop_text(page, "廠商配合事項"),
    )


def to_pcc_mail_case(page: dict) -> PccMailCase:
    return PccMailCase(
        page_id=page["id"],
        name=prop_text(page, "財物名稱") or prop_text(page, "標案案號"),
        page_url=page.get("url", ""),
        source_url=((page.get("properties") or {}).get("來源 URL") or {}).get("url")
        or "",
        announce_date=prop_text(page, "公告日期"),
        deadline=prop_text(page, "截止投標"),
        open_time=prop_text(page, "開標時間"),
        reserve_price=prop_text(page, "底價金額"),
        org_name=prop_text(page, "機關名稱"),
        location=prop_text(page, "變賣標的所在地"),
        contact=prop_text(page, "聯絡人"),
    )


def unsent_filter(
    since: str, *, has_sent_property: bool = True, date_property: str = "公告日"
) -> dict:
    conditions = [
        {"property": date_property, "date": {"on_or_after": since}},
        {"property": "狀態", "select": {"does_not_equal": "error"}},
    ]
    if has_sent_property:
        conditions.append({"property": SENT_PROPERTY, "date": {"is_empty": True}})
    return {"and": conditions}


def announce_date_filter(day: str, *, date_property: str = "公告日") -> dict:
    return {
        "and": [
            {"property": date_property, "date": {"equals": day}},
            {"property": "狀態", "select": {"does_not_equal": "error"}},
        ]
    }


async def has_sent_property(notion: NotionArchiveService) -> bool:
    database = await notion.request("GET", f"/databases/{notion.database_id}")
    return SENT_PROPERTY in (database.get("properties") or {})


async def query_pages(notion: NotionArchiveService, query_filter: dict) -> list[dict]:
    pages: list[dict] = []
    cursor = None
    while True:
        body: dict = {"filter": query_filter, "page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        data = await notion.request(
            "POST", f"/databases/{notion.database_id}/query", json_body=body
        )
        pages.extend(data.get("results") or [])
        cursor = data.get("next_cursor")
        if not data.get("has_more") or not cursor:
            return pages


async def mark_sent(
    notion: NotionArchiveService, page_id: str, sent_at: datetime
) -> None:
    await notion.request(
        "PATCH",
        f"/pages/{page_id}",
        json_body={
            "properties": {
                SENT_PROPERTY: {"date": {"start": sent_at.isoformat("T", "seconds")}}
            }
        },
    )


async def download(session: aiohttp.ClientSession, url: str) -> bytes:
    if urlparse(url).scheme != "https":
        raise AttachmentError("附件網址不是 https")
    try:
        async with session.get(url) as resp:
            if resp.status != 200:
                raise AttachmentError(f"附件下載失敗 status={resp.status}")
            return await resp.read()
    except AttachmentError:
        raise
    except Exception as exc:
        raise AttachmentError(f"附件下載失敗（{type(exc).__name__}）") from None


def safe_filename(case_no: str, name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", Path(name).name)
    return name if name.startswith(case_no) else f"{case_no}_{name}"


def unique_path(folder: Path, name: str) -> Path:
    path, number = folder / name, 2
    while path.exists():
        path = folder / f"{Path(name).stem}_{number}{Path(name).suffix}"
        number += 1
    return path


def extract_zip(data: bytes, case_no: str, folder: Path) -> list[Path]:
    """解壓成可附加的檔案（TIF 轉 PNG），檔名前綴案號。"""
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="fpg_mail_zip_") as tmp:
            zip_path = Path(tmp) / "case.zip"
            zip_path.write_bytes(data)
            work = Path(tmp) / "members"
            work.mkdir()
            files = []
            for member in prepare_zip_members(zip_path, work):
                target = unique_path(
                    folder, safe_filename(case_no, member.upload_filename)
                )
                target.write_bytes(member.path.read_bytes())
                files.append(target)
    except Exception as exc:
        raise AttachmentError(f"附件解壓失敗（{type(exc).__name__}）") from None
    if not files:
        raise AttachmentError("ZIP 內沒有檔案")
    return files


async def collect_attachments(
    session: aiohttp.ClientSession, page: dict, folder: Path
) -> list[Path]:
    """取得案件全部附件。以「附件」欄的原 ZIP 為準，避免頁面內容只展開一部分。"""
    properties = page.get("properties") or {}
    items = (properties.get("附件") or {}).get("files") or []
    if not items:
        if (properties.get("有附件") or {}).get("checkbox"):
            raise AttachmentError("標示有附件，但附件欄是空的")
        return []
    expected_sha = prop_text(page, "SHA-256").strip()
    case_no = prop_text(page, "標售案號")
    files: list[Path] = []
    for item in items:
        url = (item.get(item.get("type", "")) or {}).get("url", "")
        data = await download(session, url)
        if (
            expected_sha
            and len(items) == 1
            and hashlib.sha256(data).hexdigest() != expected_sha
        ):
            raise AttachmentError("附件內容與 SHA-256 不符")
        files.extend(extract_zip(data, case_no, folder))
    return files
