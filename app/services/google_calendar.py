"""用服務帳號讀寫一個 Google 日曆。錯誤訊息只帶狀態碼（執行紀錄是公開的）。"""
from __future__ import annotations

import base64
import json
import time
from datetime import datetime
from urllib.parse import quote

import aiohttp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/calendar/v3/calendars"
SCOPE = "https://www.googleapis.com/auth/calendar.events"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def signed_jwt(key: dict, now: int) -> str:
    claims = {"iss": key["client_email"], "scope": SCOPE, "aud": TOKEN_URL, "iat": now, "exp": now + 3600}
    body = ".".join(_b64(json.dumps(part).encode()) for part in ({"alg": "RS256", "typ": "JWT"}, claims))
    private = serialization.load_pem_private_key(key["private_key"].encode(), password=None)
    return f"{body}.{_b64(private.sign(body.encode(), padding.PKCS1v15(), hashes.SHA256()))}"


class GoogleCalendar:
    def __init__(self, key_json: str, calendar_id: str) -> None:
        self._key = json.loads(key_json)
        self._events = f"{API}/{quote(calendar_id.strip())}/events"

    async def __aenter__(self) -> "GoogleCalendar":
        self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        try:
            form = {
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": signed_jwt(self._key, int(time.time())),
            }
            async with self._http.post(TOKEN_URL, data=form) as res:
                if res.status != 200:
                    raise RuntimeError(f"Google 授權失敗 HTTP {res.status}")
                token = (await res.json())["access_token"]
        except BaseException:
            await self._http.close()
            raise
        self._http.headers["Authorization"] = f"Bearer {token}"
        return self

    async def __aexit__(self, *exc) -> None:
        await self._http.close()

    async def _request(self, method: str, url: str, **kwargs) -> tuple[int, dict]:
        async with self._http.request(method, url, **kwargs) as res:
            if res.status >= 400 and res.status != 409:
                raise RuntimeError(f"Google 日曆 {method} 失敗 HTTP {res.status}")
            return res.status, {} if res.status == 204 else await res.json()

    async def list_events(self, since: datetime) -> list[dict]:
        """since 之後結束、由本程式建立的事件（手動新增的不碰）。"""
        params = {"timeMin": since.isoformat(), "singleEvents": "true", "maxResults": "2500"}
        events: list[dict] = []
        while True:
            _, data = await self._request("GET", self._events, params=params)
            events += data.get("items", [])
            if not (token := data.get("nextPageToken")):
                break
            params["pageToken"] = token
        return [e for e in events if e.get("extendedProperties", {}).get("private", {}).get("case")]

    async def delete(self, event_id: str) -> None:
        await self._request("DELETE", f"{self._events}/{event_id}")

    async def upsert(self, event: dict) -> None:
        status, _ = await self._request("POST", self._events, json=event)
        if status == 409:  # 同一個 id 已存在
            await self._request("PUT", f"{self._events}/{event['id']}", json=event)
