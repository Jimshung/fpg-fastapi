"""FPG 連線層：session、GET/POST、驗證碼登入，以及標案／競標頻道設定。"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import timedelta, timezone
from pathlib import Path
from typing import Optional

import aiohttp

from app.core.config import settings

from app.services.captcha_service import CaptchaService

from app.services.fpg_login import (
    LoginOutcome,
    classify_login_response,
    describe_login_response,
)
from app.services.fpg_urls import (
    BID_PAGE_PATH,
    BID_POST_PATH,
    BULLETIN_PAGE_PATH,
    BULLETIN_POST_PATH,
    CAPTCHA_PATH,
    CMP_BID_PAGE_PATH,
    CMP_BID_POST_PATH,
    LOGIN_SERVLET_PATH,
    fpg_base_url,
    fpg_url,
)
from app.utils.public_log import Public

logger = logging.getLogger(__name__)

# 網站沒受理（又回登入頁／看不懂的回應）時，單次 login() 最多送出幾次
MAX_UNACCEPTED_LOGINS = 2


UNACCEPTED_COOLDOWN_S = 15


@dataclass(frozen=True)
class BidChannelConfig:
    page: str
    post: str
    from_search: str
    from_list: str
    from_detail: str
    label: str


def _bid_channels() -> dict[str, BidChannelConfig]:
    return {
        "gen": BidChannelConfig(
            page=fpg_url(BID_PAGE_PATH),
            post=fpg_url(BID_POST_PATH),
            from_search="FJ202C1PB01",
            from_list="FJ202C1PB02",
            from_detail="FJ202C1PB03",
            label="標案管理",
        ),
        "cmp": BidChannelConfig(
            page=fpg_url(CMP_BID_PAGE_PATH),
            post=fpg_url(CMP_BID_POST_PATH),
            from_search="FJ202C2PB01",
            from_list="FJ202C2PB02",
            from_detail="FJ202C2PB03",
            label="競標管理",
        ),
    }


_TAIPEI = timezone(timedelta(hours=8))


class FpgSession:
    """登入後共用的連線；各功能的 mixin 都建在它上面。"""

    def __init__(
        self,
        *,
        captcha_service: Optional[CaptchaService] = None,
        download_dir: Optional[Path] = None,
        login_retries: int = 20,
    ) -> None:
        self.captcha_service = captcha_service or CaptchaService()
        self.download_dir = download_dir or Path("app/utils/screenshots/archive_downloads")
        self.login_retries = login_retries
        self._session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self) -> "FpgHttpClient":
        self._session = self._new_session()
        return self

    def _new_session(self) -> aiohttp.ClientSession:
        timeout = aiohttp.ClientTimeout(total=120)
        return aiohttp.ClientSession(
            cookie_jar=aiohttp.CookieJar(unsafe=True),
            timeout=timeout,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/150.0.0.0 Safari/537.36"
                ),
                "Origin": fpg_base_url(),
            },
        )

    async def _reset_session(self) -> None:
        """丟掉 cookie 與連線，下一次登入從全新 session 開始。"""
        if self._session:
            await self._session.close()
        self._session = self._new_session()

    async def __aexit__(self, *exc) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    @property
    def session(self) -> aiohttp.ClientSession:
        if not self._session:
            raise RuntimeError("FpgHttpClient 尚未進入 async context")
        return self._session

    async def _get(self, url: str, **kwargs) -> str:
        async with self.session.get(url, **kwargs) as resp:
            return await resp.text(errors="replace")

    async def _post_form(self, url: str, data: dict, *, referer: str) -> str:
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": referer,
        }
        async with self.session.post(url, data=data, headers=headers) as resp:
            return await resp.text(errors="replace")

    async def _post_login(self, url: str, data: dict) -> tuple[int, str]:
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": settings.LOGIN_URL,
        }
        async with self.session.post(url, data=data, headers=headers) as resp:
            return resp.status, await resp.text(errors="replace")

    async def _fetch_captcha(self) -> bytes:
        url = f"{fpg_url(CAPTCHA_PATH)}?rrr={int(time.time() * 1000)}"
        async with self.session.get(url) as resp:
            return await resp.read()

    async def login(self) -> None:
        login_page = await self._get(settings.LOGIN_URL)
        login_servlet = fpg_url(LOGIN_SERVLET_PATH)
        unaccepted = 0
        for attempt in range(1, self.login_retries + 1):
            image = await self._fetch_captcha()
            code = await self.captcha_service.solve_captcha(image)
            logger.info("登入驗證碼 attempt=%s ocr=%r", attempt, code)
            if not code or code == "error" or len(str(code)) != 4:
                await asyncio.sleep(1)
                continue
            started = time.monotonic()
            status, html = await self._post_login(
                login_servlet,
                {
                    "FROMJSP": "FJ2XXMG01",
                    "BTN": "",
                    "Lang": "",
                    "logonstate": "",
                    "id": settings.FPG_USERNAME,
                    "passwd": settings.FPG_PASSWORD,
                    "vcode": str(code),
                },
            )
            elapsed = time.monotonic() - started
            outcome = classify_login_response(html, login_page)
            if outcome is LoginOutcome.SUCCESS:
                logger.info("FPG 登入成功（回應耗時 %.2fs）", elapsed)
                return
            if outcome is LoginOutcome.CAPTCHA:
                logger.info("網站回應驗證碼錯誤 attempt=%s 耗時=%.2fs", attempt, elapsed)
                await asyncio.sleep(2)
                continue
            logger.warning(
                "登入未成功 attempt=%s 判讀=%s %s",
                attempt,
                Public(outcome.value),
                Public(describe_login_response(
                    status=status,
                    elapsed_s=elapsed,
                    html=html,
                    login_page=login_page,
                    secrets=(settings.FPG_USERNAME, settings.FPG_PASSWORD),
                )),
            )
            if outcome is LoginOutcome.CREDENTIALS:
                # 帳密錯誤不重試，避免帳號被鎖
                raise RuntimeError(
                    "FPG 登入失敗：網站回應帳號或密碼錯誤（請檢查 FPG_USERNAME / FPG_PASSWORD）"
                )
            unaccepted += 1
            if unaccepted >= MAX_UNACCEPTED_LOGINS or attempt == self.login_retries:
                raise RuntimeError(
                    f"FPG 登入未受理，原因不明（送出 {unaccepted} 次，最後判讀={outcome.value}）"
                )
            await asyncio.sleep(UNACCEPTED_COOLDOWN_S)
            await self._reset_session()
            login_page = await self._get(settings.LOGIN_URL)
        raise RuntimeError("FPG 登入失敗：驗證碼重試耗盡")

    async def _bulletin_list(
        self,
        start_date: str,
        end_date: str,
        *,
        page: str,
        itemnum: str,
        btn: str = "goList",
    ) -> str:
        form = {
            "FROMJSP": "FJ202C1PA01" if page == "1" and btn == "goList" else "FJ202C1PA02",
            "BTN": btn,
            "bcgno": "",
            "bcgnm": "",
            "mcgno": "",
            "mcgnm": "",
            "inqno_or_class": "sel_complex",
            "inqno_or_class_blocid": "",
            "keyword": "all",
            "selSort": "ntidat",
            "selArea": "T",
            "GpBlocid": "all",
            "mk": "srh",
            "page": page,
            "itemnum": itemnum,
            "radio": "radio2",
            "tndsalno": "",
            "date_f": start_date,
            "date_e": end_date,
            "radiodate": "ntidat",
            "mtkd": "X",
            "spec": "",
            "casestyle": "case3",
            "selectBlocid": "75708007",
        }
        return await self._post_form(
            fpg_url(BULLETIN_POST_PATH),
            form,
            referer=fpg_url(BULLETIN_PAGE_PATH),
        )
