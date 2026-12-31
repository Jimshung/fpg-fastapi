import asyncio
import json

import pytest

from app.core.config import Settings
from app.services.pcc_http_client import (
    PccHttpClient,
    PccUnreachableError,
    PccWafBlockedError,
)


def run(coro):
    return asyncio.run(coro)


def make(**kw):
    return PccHttpClient(
        request_pause=0, proxy_url="https://script.google.com/x/exec", proxy_key="k", **kw
    )


def test_proxy_settings_are_read_from_env_file(monkeypatch, tmp_path):
    for name in ("PCC_PROXY_URL", "PCC_PROXY_KEY"):
        monkeypatch.delenv(name, raising=False)
    env_file = tmp_path / ".env"
    # Settings 有三個必填欄位；測試自備假值，不依賴本機或 CI 的環境變數
    env_file.write_text(
        "LOGIN_URL=https://example.invalid/login\nFPG_USERNAME=u\nFPG_PASSWORD=p\n"
        "PCC_PROXY_URL=https://example.invalid/exec\nPCC_PROXY_KEY=dummy-key\n"
    )
    monkeypatch.setattr(
        "app.services.pcc_http_client.settings", Settings(_env_file=env_file)
    )
    c = PccHttpClient()
    assert (c.proxy_url, c.proxy_key) == ("https://example.invalid/exec", "dummy-key")


def test_proxy_skips_csrf_and_searches_via_get(monkeypatch):
    c = make()
    seen = []

    async def fake_relay(url):
        seen.append(url)
        return 200, "<td>查無任何資料</td>共有 0 筆資料"

    monkeypatch.setattr(c, "_relay_get", fake_relay)
    assert run(c._refresh_csrf()) == ""
    run(c._search(label="t", notice_begin="2026/01/01", notice_end="2026/01/02"))
    assert len(seen) == 1
    assert "readAspam?" in seen[0]
    assert "searchBeginNoticeDate=2026%2F01%2F01" in seen[0]
    assert "_csrf" not in seen[0]


def fake_session(payload):
    class Resp:
        status = 200

        async def text(self, **_):
            return payload if isinstance(payload, str) else json.dumps(payload)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    class Sess:
        def get(self, *_, **__):
            return Resp()

    return Sess()


URL = "https://web.pcc.gov.tw/opas/aspam/public/readAspam"


def test_relay_waf_body_raises():
    c = make()
    c._session = fake_session({"status": 500, "body": "Web Page Blocked! x"})
    with pytest.raises(PccWafBlockedError):
        run(c._relay_get(URL))


def test_relay_proxy_error_raises():
    c = make()
    c._session = fake_session({"status": 403, "error": "forbidden"})
    with pytest.raises(RuntimeError, match="forbidden"):
        run(c._relay_get(URL))


def test_relay_non_json_retries_then_shows_snippet(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr("app.services.pcc_http_client.asyncio.sleep", no_sleep)
    calls = []
    sess = fake_session("<html>Exception: Service invoked too many times</html>")
    orig = sess.get
    sess.get = lambda *a, **k: (calls.append(1), orig(*a, **k))[1]
    c = make()
    c._session = sess
    with pytest.raises(RuntimeError, match="Service invoked too many times"):
        run(c._relay_get(URL))
    assert len(calls) == 3


def test_relay_empty_body_reports_empty(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr("app.services.pcc_http_client.asyncio.sleep", no_sleep)
    c = make()
    c._session = fake_session("")
    with pytest.raises(RuntimeError, match="空內容"):
        run(c._relay_get(URL))


def test_relay_unreachable_pcc_has_short_reason_without_url():
    c = make()
    c._session = fake_session(
        {"status": 502, "error": f"fetch failed: Exception: 無法開啟網址：{URL}?a=1&b=2"}
    )
    with pytest.raises(PccUnreachableError, match="代理連不上 PCC") as info:
        run(c._relay_get(URL))
    assert "http" not in str(info.value)
