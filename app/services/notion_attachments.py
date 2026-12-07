"""Notion 檔案上傳，以及把附件 ZIP 展開寫進案件頁內容。"""
from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path

import aiohttp

from app.services.notion_api import API, NOTION_REQUEST_PAUSE, NotionClient
from app.services.notion_zip_contents import (
    ATTACHMENT_MARKER_PREFIX,
    block_plain_text,
    build_attachment_heading_blocks,
    build_media_block,
    managed_attachment_block_ids,
    prepare_zip_members,
)

logger = logging.getLogger(__name__)

NOTION_UPLOAD_PAUSE = 0.25


NOTION_DELETE_PAUSE = 0.2


class NotionAttachmentsMixin(NotionClient):
    """上傳與頁面附件區段。"""

    async def upload_zip(self, zip_path: Path) -> str:
        return await self.upload_file(
            zip_path,
            filename=zip_path.name,
            content_type="application/zip",
        )

    async def upload_file(
        self,
        path: Path,
        *,
        filename: str | None = None,
        content_type: str = "application/octet-stream",
    ) -> str:
        filename = filename or path.name
        data = path.read_bytes()
        last_error = None
        upload_id = ""
        send_url = ""
        used_version = self.file_upload_version
        for version in (self.file_upload_version, "2025-09-03", "2022-06-28"):
            async with self.session.post(
                f"{API}/file_uploads",
                headers=self._headers(version, json_body=True),
                json={
                    "filename": filename,
                    "content_type": content_type,
                },
            ) as resp:
                body = await resp.json()
                if resp.status < 400:
                    upload_id = body["id"]
                    send_url = (
                        body.get("upload_url")
                        or f"{API}/file_uploads/{upload_id}/send"
                    )
                    used_version = version
                    break
                last_error = (resp.status, body)
        else:
            raise RuntimeError(f"create file_upload failed: {last_error}")

        form = aiohttp.FormData()
        form.add_field(
            "file",
            data,
            filename=filename,
            content_type=content_type,
        )
        async with self.session.post(
            send_url,
            headers=self._headers(used_version, json_body=False),
            data=form,
        ) as resp:
            body = await resp.json()
            if resp.status >= 400:
                raise RuntimeError(f"send file failed {resp.status}: {body}")
        return upload_id

    async def _list_block_children(self, block_id: str) -> list[dict]:
        results: list[dict] = []
        cursor = None
        version = self.file_upload_version
        while True:
            path = f"/blocks/{block_id}/children?page_size=100"
            if cursor:
                path += f"&start_cursor={cursor}"
            data = await self.request("GET", path, version=version)
            results.extend(data.get("results") or [])
            if not data.get("has_more"):
                break
            cursor = data.get("next_cursor")
            if not cursor:
                break
        return results

    async def _page_has_expanded_attachments(
        self,
        page_id: str,
        zip_sha256: str = "",
    ) -> bool:
        needle = (zip_sha256 or "")[:16]
        for block in await self._list_block_children(page_id):
            if block.get("type") != "paragraph":
                continue
            text = block_plain_text(block)
            if ATTACHMENT_MARKER_PREFIX not in text:
                continue
            if not needle or needle in text:
                return True
        return False

    async def _clear_managed_attachment_blocks(self, page_id: str) -> None:
        """只刪除「標售附件」區段（從標題／標記到頁尾），不碰其他手動內容。"""
        children = await self._list_block_children(page_id)
        for block_id in managed_attachment_block_ids(children):
            await self.request(
                "DELETE",
                f"/blocks/{block_id}",
                version=self.file_upload_version,
            )
            await asyncio.sleep(NOTION_DELETE_PAUSE)

    async def sync_attachment_page_body(
        self,
        page_id: str,
        zip_path: Path,
        *,
        force: bool = False,
        zip_sha256: str = "",
    ) -> None:
        """解壓 ZIP，把 PDF／圖片等內容寫進詳細頁內容區。"""
        if not force and await self._page_has_expanded_attachments(page_id, zip_sha256):
            logger.info("頁面內容已展開附件，略過 %s", zip_path.name)
            return

        with tempfile.TemporaryDirectory(prefix="fpg_zip_") as tmp:
            members = prepare_zip_members(zip_path, Path(tmp))
            if not members:
                logger.warning("ZIP 無可用內容 %s", zip_path)
                return

            children = build_attachment_heading_blocks(
                zip_sha256=zip_sha256,
                zip_name=zip_path.name,
                member_count=len(members),
            )
            for member in members:
                upload_id = await self.upload_file(
                    member.path,
                    filename=member.upload_filename,
                    content_type=member.content_type,
                )
                children.append(build_media_block(member, upload_id))
                await asyncio.sleep(NOTION_UPLOAD_PAUSE)

            await self._clear_managed_attachment_blocks(page_id)
            await self.request(
                "PATCH",
                f"/blocks/{page_id}/children",
                version=self.file_upload_version,
                json_body={"children": children},
            )
            await asyncio.sleep(NOTION_REQUEST_PAUSE)
            logger.info(
                "已展開寫入頁面附件內容 %s（%s 檔）",
                zip_path.name,
                len(members),
            )
