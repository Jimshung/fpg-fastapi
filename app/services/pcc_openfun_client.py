"""openfun 標案 API（pcc-api.openfun.app）：PCC 連不上時的備援來源。

限制（2026-12 實測）：
- 只涵蓋約三分之二的財物變賣案，缺的可能是不刊登公報者；不能取代 PCC。
- 訪客約連續 10 次請求就回 429，所以放慢請求，重試後仍被限流就停手。
- 「更正公告」（FAS-2）只有部分欄位，需與同一 PK 的原公告合併。
- 少數案件沒有機關代碼，查不到明細。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

import aiohttp

from app.models.pcc_asset_record import PccAssetRecord
from app.services.pcc_parser import BASE, roc_to_iso
from app.utils.public_log import Public

logger = logging.getLogger(__name__)

API = "https://pcc-api.openfun.app/api"
REQUEST_PAUSE = 3.0
RETRY_DELAYS = (30.0, 60.0)
MAX_RETRY_AFTER = 120.0
# FAS-<1 公告｜2 更正>-<PCC 系統 pk>
_FILENAME = re.compile(r"^FAS-\d+-(\d+)$")
_PREFIX = "標案內容:"


class OpenfunError(RuntimeError):
    """openfun 無法取得資料。"""


class OpenfunRateLimitedError(OpenfunError):
    """重試後仍被限流；應停止後續請求。"""


@dataclass
class OpenfunCase:
    pk: str
    case_no: str
    unit_id: str
    org_name: str
    assets_name: str
    announce_date: str  # YYYY-MM-DD

    @property
    def source_url(self) -> str:
        return f"{BASE}/opas/aspam/public/readOneAspamDetailOld?pk={self.pk}"


@dataclass
class OpenfunResult:
    records: list[PccAssetRecord] = field(default_factory=list)
    unresolved: list[OpenfunCase] = field(default_factory=list)


def _pk_of(item: dict) -> str:
    m = _FILENAME.match(item.get("filename") or "")
    return m.group(1) if m else ""


def _iso_day(raw) -> str:
    text = str(raw or "")
    return f"{text[:4]}-{text[4:6]}-{text[6:8]}" if len(text) == 8 else ""


def parse_day_list(data: dict) -> list[OpenfunCase]:
    """單日清單 → 財物變賣案（含更正公告）；出租等其他類型略過。"""
    cases: list[OpenfunCase] = []
    for item in data.get("records") or []:
        brief = item.get("brief") or {}
        pk = _pk_of(item)
        if not pk or not (brief.get("type") or "").startswith("財物變賣"):
            continue
        cases.append(
            OpenfunCase(
                pk=pk,
                case_no=item.get("job_number") or "",
                unit_id=item.get("unit_id") or "",
                org_name=item.get("unit_name") or "",
                assets_name=brief.get("title") or "",
                announce_date=_iso_day(item.get("date")),
            )
        )
    return cases


def parse_tender(data: dict, case: OpenfunCase) -> PccAssetRecord:
    """明細 → 紀錄。同一案號可能有多次公告，只取相同 PK，後公告的非空欄位優先。"""
    same = [r for r in data.get("records") or [] if _pk_of(r) == case.pk]
    merged: dict[str, str] = {}
    for item in sorted(same, key=lambda r: (r.get("date") or 0, r["filename"])):
        for key, value in (item.get("detail") or {}).items():
            if isinstance(value, str) and value.strip():
                merged[key] = re.sub(r"\s+", " ", value).strip()

    def get(name: str) -> str:
        return merged.get(_PREFIX + name, "")

    deadline = roc_to_iso(get("截標時間"))
    if not deadline:
        # 沒有截止日的案件寫進 Notion 反而會被當成已歸檔，之後不會再補
        raise OpenfunError("明細沒有截止投標")
    return PccAssetRecord(
        pk=case.pk,
        case_no=get("標案案號") or case.case_no,
        announce_seq=get("公告次數"),
        org_name=get("機關名稱") or case.org_name,
        org_id=case.unit_id,
        org_address=get("機關地址"),
        assets_name=get("財物名稱") or case.assets_name,
        contact=get("聯絡人"),
        email=get("電子郵件信箱"),
        phone=get("聯絡電話"),
        announce_date=case.announce_date,
        tender_deadline=deadline,
        open_time=roc_to_iso(get("開標時間")),
        open_place=get("開標地點"),
        location=get("變賣標的所在地"),
        # PCC 頁面的底價不含「元」，對齊既有資料
        reserve_price=get("底價金額").removesuffix("元").strip(),
        qualification=get("投標資格摘要"),
        document_howto=get("招標文件領取方式及地點"),
        extra_notes=get("附加說明"),
        detail_kind="old",
        source_url=case.source_url,
        status="ok",
    )


class PccOpenfunClient:
    def __init__(
        self,
        *,
        request_pause: float = REQUEST_PAUSE,
        retry_delays: tuple[float, ...] = RETRY_DELAYS,
    ) -> None:
        self.request_pause = request_pause
        self.retry_delays = retry_delays
        self._session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self) -> "PccOpenfunClient":
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=90)
        )
        return self

    async def __aexit__(self, *exc) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    async def _request(self, path: str, params: dict) -> tuple[int, str, str]:
        """回傳 (狀態碼, Retry-After, 內文)。"""
        if not self._session:
            raise RuntimeError("PccOpenfunClient 尚未進入 async context")
        async with self._session.get(f"{API}/{path}", params=params) as resp:
            return (
                resp.status,
                resp.headers.get("Retry-After", ""),
                await resp.text(errors="replace"),
            )

    async def _get(self, path: str, params: dict) -> dict:
        await asyncio.sleep(self.request_pause)
        attempts = len(self.retry_delays) + 1
        for attempt in range(1, attempts + 1):
            wait = self.retry_delays[attempt - 1] if attempt < attempts else 0.0
            error: OpenfunError
            try:
                status, retry_after, text = await self._request(path, params)
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                error = OpenfunError(f"openfun 連線失敗：{type(exc).__name__}")
            else:
                if status == 429:
                    error = OpenfunRateLimitedError("openfun 限流（HTTP 429）")
                    if retry_after.isdigit():
                        if int(retry_after) > MAX_RETRY_AFTER:
                            raise error
                        wait = max(wait, float(retry_after))
                elif status == 403 and "challenges.cloudflare.com" in text:
                    # 站方開了 Cloudflare 真人驗證，程式無法通過，重試也沒用
                    raise OpenfunError(
                        "openfun 要求真人驗證（Cloudflare），不開放程式存取"
                    )
                elif 400 <= status < 500:
                    raise OpenfunError(f"openfun HTTP {status}")
                elif status >= 500:
                    error = OpenfunError(f"openfun HTTP {status}")
                else:
                    try:
                        data = json.loads(text)
                    except ValueError:
                        data = None
                    if isinstance(data, dict) and isinstance(
                        data.get("records"), list
                    ):
                        return data
                    error = OpenfunError("openfun 回應格式不符")
            if attempt >= attempts:
                raise error
            logger.warning(
                "%s (%d/%d)，%.0f 秒後重試", Public(error), attempt, attempts, wait
            )
            await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    async def list_cases(self, start: date, end: date) -> list[OpenfunCase]:
        """公告日區間內的案件；同一 PK 只留最新一次公告。"""
        latest: dict[str, OpenfunCase] = {}
        day = start
        while day <= end:
            data = await self._get("listbydate", {"date": day.strftime("%Y%m%d")})
            cases = parse_day_list(data)
            logger.info("openfun %s：財物變賣 %s 筆", day, len(cases))
            for case in cases:
                old = latest.get(case.pk)
                if old and not case.unit_id:
                    case.unit_id = old.unit_id
                latest[case.pk] = case
            day += timedelta(days=1)
        return list(latest.values())

    async def fetch_cases(self, cases: list[OpenfunCase]) -> OpenfunResult:
        """逐案抓明細；拿不到的放 unresolved，不寫入也不當成已歸檔。"""
        result = OpenfunResult()
        for i, case in enumerate(cases):
            if not case.unit_id or not case.case_no:
                logger.warning("openfun 缺機關代碼或案號，無法查明細 pk=%s", case.pk)
                result.unresolved.append(case)
                continue
            try:
                data = await self._get(
                    "tender", {"unit_id": case.unit_id, "job_number": case.case_no}
                )
                result.records.append(parse_tender(data, case))
            except OpenfunRateLimitedError as exc:
                logger.error("%s，停止擷取剩餘 %s 筆", exc, len(cases) - i)
                result.unresolved.extend(cases[i:])
                break
            except OpenfunError as exc:
                logger.warning("openfun 明細失敗 pk=%s：%s", case.pk, exc)
                result.unresolved.append(case)
        return result
