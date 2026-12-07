"""Notion API 基礎：節流與重試、共用小工具、帶連線的 client 基底類別。"""
from __future__ import annotations

import asyncio
import json
import logging
import random
from typing import Optional

import aiohttp

from app.core.config import settings

logger = logging.getLogger(__name__)

API = "https://api.notion.com/v1"


# Notion 約 3 req/s；上傳後稍候再接下一個請求
NOTION_REQUEST_PAUSE = 0.35


# 429／暫時性 5xx 重試：優先讀 Retry-After，否則指數退避（含 jitter）
NOTION_MAX_RETRIES = 5


NOTION_RETRY_STATUSES = frozenset({429, 502, 503, 504})


NOTION_BACKOFF_BASE = 1.0


NOTION_BACKOFF_MAX = 30.0


# 被限流後，後續每個請求額外放慢；成功則逐步衰減
NOTION_THROTTLE_STEP = 0.5


NOTION_THROTTLE_MAX = 3.0


def notion_retry_delay(attempt: int, retry_after: str | None = None) -> float:
    """第 attempt 次（從 0 起算）重試前的等待秒數。"""
    if retry_after:
        try:
            return min(max(float(retry_after), 0.0), NOTION_BACKOFF_MAX)
        except ValueError:
            pass
    base = min(NOTION_BACKOFF_BASE * (2**attempt), NOTION_BACKOFF_MAX)
    return base + random.uniform(0, base * 0.25)


class NotionThrottle:
    """遇到 429 就放慢後續請求，成功則逐步恢復。"""

    def __init__(self) -> None:
        self.extra_pause = 0.0

    def on_rate_limited(self) -> None:
        self.extra_pause = min(
            self.extra_pause + NOTION_THROTTLE_STEP, NOTION_THROTTLE_MAX
        )

    def on_success(self) -> None:
        self.extra_pause *= 0.8
        if self.extra_pause < 0.05:
            self.extra_pause = 0.0


async def notion_request(
    session: aiohttp.ClientSession,
    method: str,
    url: str,
    *,
    headers: dict,
    json_body: dict | None,
    throttle: NotionThrottle,
) -> dict:
    """送出 Notion 請求；429／502／503／504 會自動退避重試。"""
    for attempt in range(NOTION_MAX_RETRIES + 1):
        if throttle.extra_pause:
            await asyncio.sleep(throttle.extra_pause)
        async with session.request(
            method, url, headers=headers, json=json_body
        ) as resp:
            text = await resp.text()
            try:
                data = json.loads(text) if text else {}
            except json.JSONDecodeError:
                data = {"raw": text}
            status = resp.status
            retry_after = resp.headers.get("Retry-After")
        if status < 400:
            throttle.on_success()
            return data
        if status in NOTION_RETRY_STATUSES and attempt < NOTION_MAX_RETRIES:
            if status == 429:
                throttle.on_rate_limited()
            delay = notion_retry_delay(attempt, retry_after)
            logger.warning(
                "Notion %s %s -> %s，%.1fs 後重試 (%d/%d)",
                method,
                url,
                status,
                delay,
                attempt + 1,
                NOTION_MAX_RETRIES,
            )
            await asyncio.sleep(delay)
            continue
        raise RuntimeError(
            f"{method} {url} -> {status}: "
            f"{json.dumps(data, ensure_ascii=False)[:900]}"
        )
    raise RuntimeError(f"{method} {url}: retries exhausted")  # pragma: no cover


def normalize_db_id(raw: str) -> str:
    raw = raw.replace("-", "")
    if len(raw) != 32:
        raise ValueError(f"invalid database id length: {raw}")
    return f"{raw[0:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:32]}"


def rich_text(content: str) -> list[dict]:
    return [{"type": "text", "text": {"content": (content or "")[:1800]}}]


class NotionClient:
    """token、資料庫 ID、session 與帶重試的 request。"""

    def __init__(
        self,
        *,
        token: Optional[str] = None,
        database_id: Optional[str] = None,
        notion_version: Optional[str] = None,
        file_upload_version: Optional[str] = None,
    ) -> None:
        self.token = (token or settings.NOTION_TOKEN or "").strip().strip('"')
        raw_id = (database_id or settings.NOTION_DATABASE_ID or "").strip().strip('"')
        if not self.token or not raw_id:
            raise RuntimeError("缺少 NOTION_TOKEN 或 NOTION_DATABASE_ID")
        self.database_id = normalize_db_id(raw_id)
        self.notion_version = notion_version or settings.NOTION_VERSION
        self.file_upload_version = (
            file_upload_version or settings.NOTION_FILE_UPLOAD_VERSION
        )
        self._session: Optional[aiohttp.ClientSession] = None
        self._throttle = NotionThrottle()

    async def __aenter__(self) -> "NotionArchiveService":
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=120)
        )
        return self

    async def __aexit__(self, *exc) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    @property
    def session(self) -> aiohttp.ClientSession:
        if not self._session:
            raise RuntimeError("NotionArchiveService 尚未進入 async context")
        return self._session

    def _headers(self, version: Optional[str] = None, *, json_body: bool = True) -> dict:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Notion-Version": version or self.notion_version,
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        version: str | None = None,
    ) -> dict:
        url = path if path.startswith("http") else f"{API}{path}"
        return await notion_request(
            self.session,
            method,
            url,
            headers=self._headers(version, json_body=True),
            json_body=json_body,
            throttle=self._throttle,
        )
