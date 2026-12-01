"""FPG 登入回應判讀：全部用假網頁與假帳密，不連網。"""
import asyncio

import pytest

from app.services import fpg_http_client
from app.services.fpg_http_client import FpgHttpClient
from app.services.fpg_login import (
    LoginOutcome,
    classify_login_response,
    describe_login_response,
)

# 仿公開登入頁：前端檢查本身就含「帳號輸入錯誤」
LOGIN_PAGE = """<title>標售作業</title>
<script>function idchk(){ alert("帳號輸入錯誤"); }</script>
<form><input type="text" name="id"><input type="password" name="passwd">
<input type="text" name="vcode"></form>"""
SUCCESS_PAGE = "<a>標售公報</a><a>標案管理</a>"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        (LOGIN_PAGE, LoginOutcome.LOGIN_PAGE),
        (LOGIN_PAGE + '<script>alert("帳號輸入錯誤")</script>', LoginOutcome.CREDENTIALS),
        (LOGIN_PAGE + '<script>alert("驗證碼錯誤")</script>', LoginOutcome.CAPTCHA),
        ("<script>alert('無此帳號')</script>", LoginOutcome.CREDENTIALS),
        (SUCCESS_PAGE, LoginOutcome.SUCCESS),
        ("<p>系統忙碌中</p>", LoginOutcome.UNKNOWN),
    ],
)
def test_classify(html, expected):
    assert classify_login_response(html, LOGIN_PAGE) is expected


def test_login_page_without_comparable_baseline_is_not_credentials():
    outcome = classify_login_response(LOGIN_PAGE, "<p>首頁暫時異常</p>")
    assert outcome is LoginOutcome.LOGIN_PAGE


def test_diagnostics_redact_and_skip_page_body():
    html = (
        LOGIN_PAGE
        + "<p>PAGE-BODY-MARKER</p>"
        + '<script>alert("使用者 fakeuser fakepass someone@example.com '
        + '10.1.2.3 https://example.invalid/x?k=1 已鎖定")</script>'
    )
    line = describe_login_response(
        status=200,
        elapsed_s=0.214,
        html=html,
        login_page=LOGIN_PAGE,
        secrets=("FakeUser", "fakepass"),
    )
    assert "HTTP=200 耗時=0.21s" in line
    assert "是登入頁=是" in line
    assert "已鎖定" in line
    for leaked in ("fakeuser", "fakepass", "someone", "10.1.2.3", "https", "PAGE-BODY"):
        assert leaked not in line
    # 原本登入頁就有的提示不重複列出
    assert "新增提示=['帳號輸入錯誤'" not in line
    assert "\n" not in line


class _Captcha:
    async def solve_captcha(self, image):
        return "1234"


class _FakeClient(FpgHttpClient):
    def __init__(self, responses, **kwargs):
        super().__init__(captcha_service=_Captcha(), **kwargs)
        self.responses = list(responses)
        self.posts = 0
        self.resets = 0

    async def _get(self, url, **kwargs):
        return LOGIN_PAGE

    async def _fetch_captcha(self):
        return b""

    async def _post_login(self, url, data):
        self.posts += 1
        return 200, self.responses.pop(0)

    async def _reset_session(self):
        self.resets += 1


@pytest.fixture
def no_sleep(monkeypatch):
    async def _sleep(_):
        return None

    monkeypatch.setattr(fpg_http_client.asyncio, "sleep", _sleep)


def test_reserved_login_page_retries_with_new_session(no_sleep):
    client = _FakeClient([LOGIN_PAGE, SUCCESS_PAGE])
    asyncio.run(client.login())
    assert (client.posts, client.resets) == (2, 1)


@pytest.mark.parametrize("response", [LOGIN_PAGE, "<p>系統忙碌中</p>"])
def test_unaccepted_responses_are_bounded(no_sleep, response):
    client = _FakeClient([response] * 20)
    with pytest.raises(RuntimeError, match="未受理，原因不明"):
        asyncio.run(client.login())
    assert (client.posts, client.resets) == (2, 1)


def test_single_retry_budget_stops_after_one_submission(no_sleep):
    client = _FakeClient([LOGIN_PAGE], login_retries=1)
    with pytest.raises(RuntimeError, match="送出 1 次"):
        asyncio.run(client.login())
    assert (client.posts, client.resets) == (1, 0)


def test_credentials_error_never_retries(no_sleep):
    client = _FakeClient([LOGIN_PAGE + '<script>alert("密碼錯誤")</script>'] * 20)
    with pytest.raises(RuntimeError, match="帳號或密碼錯誤"):
        asyncio.run(client.login())
    assert (client.posts, client.resets) == (1, 0)


def test_wrong_captcha_keeps_session_and_retries(no_sleep):
    wrong = LOGIN_PAGE + '<script>alert("驗證碼錯誤")</script>'
    client = _FakeClient([wrong, wrong, wrong, SUCCESS_PAGE])
    asyncio.run(client.login())
    assert (client.posts, client.resets) == (4, 0)
