"""FPG 投標紀錄：把歷史頁的報價單截圖寫進 Notion 案件頁面。

頁面本文有一段獨立區段：標題「投標紀錄（報價單截圖）」，底下每次報價各一組（報價時間段落＋截圖），
重新報價只會往下加一組，舊的報價單不刪。「報價時間」欄位記最新一次，同時是去重依據。
"""
from __future__ import annotations

import logging
from pathlib import Path

from app.services.notion_zip_contents import (
    ATTACHMENT_HEADING,
    ATTACHMENT_MARKER_PREFIX,
    BID_RECORD_HEADING,
    block_plain_text,
)

logger = logging.getLogger(__name__)

BID_TIME_PROPERTY = "報價時間"
BID_TIME_LABEL = "報價時間："


def recorded_quote_time(page: dict) -> str:
    prop = (page.get("properties") or {}).get(BID_TIME_PROPERTY) or {}
    texts = prop.get("rich_text") or []
    return "".join(t.get("plain_text") or "" for t in texts).strip()


def needs_record(page: dict, quote_time: str, *, force: bool = False) -> bool:
    return force or recorded_quote_time(page) != quote_time


def entry_blocks(quote_time: str, upload_id: str, summary: str = "") -> list[dict]:
    """一次報價：「報價時間：…（單價摘要）」＋截圖。"""
    label = f"{BID_TIME_LABEL}{quote_time}" + (f"　{summary}" if summary else "")
    return [
        {
            "object": "block",
            "type": "paragraph",
            "paragraph": {"rich_text": _text(label)},
        },
        {
            "object": "block",
            "type": "image",
            "image": {"type": "file_upload", "file_upload": {"id": upload_id}},
        },
    ]


def _text(content: str) -> list[dict]:
    return [{"type": "text", "text": {"content": content}}]


def build_bid_blocks(quote_time: str, upload_id: str, summary: str = "") -> list[dict]:
    """第一次報價：區段標題＋該次報價。"""
    heading = {
        "object": "block",
        "type": "heading_2",
        "heading_2": {"rich_text": _text(BID_RECORD_HEADING)},
    }
    return [heading, *entry_blocks(quote_time, upload_id, summary)]


def bid_section_block_ids(children: list[dict]) -> list[str]:
    """投標紀錄區段：標題起，到下一個標題／附件區段前為止；不碰其他內容。"""
    start = None
    for index, block in enumerate(children):
        if block_plain_text(block) == BID_RECORD_HEADING:
            start = index
            break
    if start is None:
        return []
    ids = [children[start]["id"]]
    for block in children[start + 1 :]:
        text = block_plain_text(block)
        if (
            block.get("type") == "heading_2"
            or ATTACHMENT_HEADING in text
            or ATTACHMENT_MARKER_PREFIX in text
        ):
            break
        if block.get("id"):
            ids.append(block["id"])
    return ids


def recorded_times(children: list[dict]) -> set[str]:
    """頁面本文已經記錄過的報價時間（含舊格式的單筆紀錄）。"""
    out = set()
    for block in children:
        text = block_plain_text(block)
        if text.startswith(BID_TIME_LABEL):
            out.add(text[len(BID_TIME_LABEL) :].split("　")[0].strip())
    return out


async def _append(notion, page_id: str, blocks: list[dict], after_id: str | None) -> None:
    """接在 after_id 之後；Notion 不接受該參數時退回接在頁尾。"""
    body: dict = {"children": blocks}
    if after_id:
        body["position"] = {"type": "after_block", "after_block": {"id": after_id}}
    try:
        await notion.request(
            "PATCH", f"/blocks/{page_id}/children",
            version=notion.file_upload_version, json_body=body,
        )
    except Exception:  # pylint: disable=broad-exception-caught
        if not after_id:
            raise
        logger.warning("Notion 不接受指定位置，改接在頁尾")
        await notion.request(
            "PATCH", f"/blocks/{page_id}/children",
            version=notion.file_upload_version, json_body={"children": blocks},
        )


async def sync_bid_record(
    notion, page: dict, quote_time: str, image_path: Path, summary: str = ""
) -> None:
    """新增這次報價的截圖（舊的保留）→ 最後才更新「報價時間」欄位（中途失敗下次會重試）。"""
    page_id = page["id"]
    children = await notion._list_block_children(page_id)  # pylint: disable=protected-access
    if quote_time not in recorded_times(children):
        upload_id = await notion.upload_file(
            image_path,
            filename=f"bid-{image_path.stem}-{quote_time.replace('/', '').replace(':', '').replace(' ', '-')}.jpg",
            content_type="image/jpeg",
        )
        section = bid_section_block_ids(children)
        if section:
            await _append(notion, page_id, entry_blocks(quote_time, upload_id, summary), section[-1])
        else:
            await _append(notion, page_id, build_bid_blocks(quote_time, upload_id, summary), None)
    await notion.request(
        "PATCH",
        f"/pages/{page_id}",
        json_body={
            "properties": {
                BID_TIME_PROPERTY: {
                    "rich_text": [{"type": "text", "text": {"content": quote_time}}]
                }
            }
        },
    )
