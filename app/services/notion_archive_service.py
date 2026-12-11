"""Notion 標售案件歸檔：補 schema、upsert、上傳 ZIP。"""
from __future__ import annotations

import asyncio
import logging
from datetime import date
from pathlib import Path

from app.models.case_record import CaseRecord
from app.services.notion_api import (
    NOTION_BACKOFF_MAX,
    NOTION_MAX_RETRIES,
    NOTION_REQUEST_PAUSE,
    NOTION_THROTTLE_STEP,
    NotionThrottle,
    normalize_db_id,
    notion_request,
    notion_retry_delay,
    rich_text,
)
from app.services.notion_attachments import NotionAttachmentsMixin
from app.services.notion_views import (
    NotionViewsMixin,
    announce_month_filter,
    is_month_view_name,
    month_view_name,
    next_calendar_month,
)

logger = logging.getLogger(__name__)

# 拆檔後仍從這裡匯出，其他模組（PCC 歸檔、歷史補建、測試）的 import 不用改
__all__ = [
    "NOTION_BACKOFF_MAX", "NOTION_MAX_RETRIES", "NOTION_REQUEST_PAUSE", "NOTION_THROTTLE_STEP",
    "NotionArchiveService", "NotionThrottle", "announce_month_filter", "case_type_label",
    "is_month_view_name", "month_view_name", "next_calendar_month", "normalize_db_id",
    "notion_request", "notion_retry_delay", "rich_text",
]


def case_type_label(record: CaseRecord) -> str:
    return "競標" if getattr(record, "bid_channel", "") == "cmp" else "一般標售"


class NotionArchiveService(
    NotionAttachmentsMixin,
    NotionViewsMixin,
):
    async def ensure_schema(self) -> dict:
        db = await self.request("GET", f"/databases/{self.database_id}")
        props = db.get("properties", {})
        existing = set(props.keys())
        patch: dict = {}

        title_name = next(
            (name for name, meta in props.items() if meta.get("type") == "title"),
            None,
        )
        if title_name and title_name != "標售案號":
            patch[title_name] = {"name": "標售案號"}

        desired = {
            "案件類型": {
                "select": {
                    "options": [
                        {"name": "一般標售", "color": "gray"},
                        {"name": "競標", "color": "red"},
                    ]
                }
            },
            "廠區聯絡人": {"rich_text": {}},
            "公告次數": {"rich_text": {}},
            "品名規格/標售數量": {"rich_text": {}},
            "提貨地點": {"rich_text": {}},
            "公告日": {"date": {}},
            "報價截止日": {"date": {}},
            "品質說明": {"rich_text": {}},
            "提貨期限": {"rich_text": {}},
            "委託公司": {"rich_text": {}},
            "委託部門": {"rich_text": {}},
            "廠商配合事項": {"rich_text": {}},
            "環保代碼": {"rich_text": {}},
            "報價明細摘要": {"rich_text": {}},
            "有附件": {"checkbox": {}},
            "附件": {"files": {}},
            "SHA-256": {"rich_text": {}},
            "報價時間": {"rich_text": {}},
            "合約簽章": {"rich_text": {}},
            "合約金額": {"rich_text": {}},
            "合約摘要": {"rich_text": {}},
            "報價資料": {"rich_text": {}},
            # 投標日曆用：手動勾選要不要提醒
            "想投": {"checkbox": {}},
            "不投": {"checkbox": {}},
            "狀態": {
                "select": {
                    "options": [
                        {"name": "new", "color": "green"},
                        {"name": "updated", "color": "blue"},
                        {"name": "error", "color": "red"},
                    ]
                }
            },
            "首次發現": {"date": {}},
            "最後確認": {"date": {}},
            "寄信時間": {"date": {}},
            "來源 URL": {"url": {}},
        }
        for name, schema in desired.items():
            if name not in existing:
                patch[name] = schema

        if not patch:
            return db
        logger.info("Notion schema patch: %s", sorted(patch))
        return await self.request(
            "PATCH",
            f"/databases/{self.database_id}",
            json_body={"properties": patch},
        )

    async def find_page(self, tndsalno: str, inqcnt: str) -> dict | None:
        data = await self.request(
            "POST",
            f"/databases/{self.database_id}/query",
            json_body={
                "filter": {
                    "and": [
                        {"property": "標售案號", "title": {"equals": tndsalno}},
                        {"property": "公告次數", "rich_text": {"equals": inqcnt}},
                    ]
                },
                "page_size": 5,
            },
        )
        results = data.get("results", [])
        return results[0] if results else None

    def _existing_sha(self, page: dict) -> str:
        prop = page.get("properties", {}).get("SHA-256", {})
        texts = prop.get("rich_text") or []
        if not texts:
            return ""
        return texts[0].get("plain_text") or texts[0].get("text", {}).get("content", "")

    async def upsert_case(self, record: CaseRecord) -> dict:
        today = date.today().isoformat()
        existing = await self.find_page(record.tndsalno, record.inqcnt)
        existing_sha = self._existing_sha(existing) if existing else ""

        has_attachment = bool(record.zip_path and Path(record.zip_path).exists())
        file_upload_id = None
        zip_changed = True
        if has_attachment:
            zip_path = Path(record.zip_path)
            if record.zip_sha256 and record.zip_sha256 == existing_sha and existing:
                logger.info(
                    "ZIP 未變更，略過屬性上傳 %s/%s", record.tndsalno, record.inqcnt
                )
                zip_changed = False
            else:
                file_upload_id = await self.upload_zip(zip_path)

        status_name = "error" if record.status == "error" else (
            "updated" if existing else "new"
        )
        summary_parts = []
        if record.items_summary:
            summary_parts.append(record.items_summary)
        if record.quality_summary:
            summary_parts.append(f"品質說明：{record.quality_summary}")
        if record.pickup_period:
            summary_parts.append(f"提貨期限：{record.pickup_period}")
        if record.error:
            summary_parts.append(f"錯誤：{record.error}")

        props: dict = {
            "標售案號": {
                "title": [{"type": "text", "text": {"content": record.tndsalno}}]
            },
            "案件類型": {"select": {"name": case_type_label(record)}},
            "廠區聯絡人": {"rich_text": rich_text(record.contact_display)},
            "公告次數": {"rich_text": rich_text(record.inqcnt)},
            "品名規格/標售數量": {"rich_text": rich_text(record.items_summary)},
            "提貨地點": {"rich_text": rich_text(record.location)},
            "品質說明": {"rich_text": rich_text(record.quality_summary)},
            "提貨期限": {"rich_text": rich_text(record.pickup_period)},
            "委託公司": {"rich_text": rich_text(record.company)},
            "委託部門": {"rich_text": rich_text(record.department)},
            "廠商配合事項": {"rich_text": rich_text(record.vendor_notes)},
            "環保代碼": {"rich_text": rich_text(record.eco_code)},
            "報價明細摘要": {"rich_text": rich_text("\n".join(summary_parts))},
            "有附件": {"checkbox": has_attachment},
            "SHA-256": {"rich_text": rich_text(record.zip_sha256)},
            "狀態": {"select": {"name": status_name}},
            "最後確認": {"date": {"start": today}},
            "來源 URL": {"url": record.source_url or None},
        }
        if record.announce_date:
            props["公告日"] = {"date": {"start": record.announce_date}}
        if record.quote_deadline:
            props["報價截止日"] = {"date": {"start": record.quote_deadline}}
        if not existing:
            props["首次發現"] = {"date": {"start": today}}
        if file_upload_id and record.zip_path:
            props["附件"] = {
                "files": [
                    {
                        "type": "file_upload",
                        "file_upload": {"id": file_upload_id},
                        "name": Path(record.zip_path).name,
                    }
                ]
            }

        if existing:
            page = await self.request(
                "PATCH",
                f"/pages/{existing['id']}",
                json_body={"properties": props},
            )
        else:
            page = await self.request(
                "POST",
                "/pages",
                json_body={
                    "parent": {"database_id": self.database_id},
                    "properties": props,
                },
            )
        await asyncio.sleep(NOTION_REQUEST_PAUSE)

        if has_attachment and record.zip_path:
            try:
                await self.sync_attachment_page_body(
                    page["id"],
                    Path(record.zip_path),
                    force=zip_changed,
                    zip_sha256=record.zip_sha256 or "",
                )
            except Exception:
                logger.exception(
                    "寫入頁面內容附件失敗 %s/%s",
                    record.tndsalno,
                    record.inqcnt,
                )
        return page

    async def upsert_many(self, records: list[CaseRecord]) -> list[dict | None]:
        pages: list[dict | None] = []
        for record in records:
            try:
                page = await self.upsert_case(record)
                pages.append(page)
                logger.info(
                    "Notion upsert ok %s -> %s",
                    record.case_key,
                    page.get("url"),
                )
            except Exception:
                logger.exception("Notion upsert 失敗 %s", record.case_key)
                record.status = "error"
                pages.append(None)
        return pages
