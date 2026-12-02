"""網頁加密：用假案件與假密碼，不連網。"""
import base64
import json
import re
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.services.site_crypto import (
    ITERATIONS,
    SALT,
    WeakPasswordError,
    derive_key,
    encrypt_page,
)
from app.services.site_data import build_payload, render_site
from tests.test_site_data import NOW, fpg_page

GATE = Path("app/site/gate.template.html").read_text(encoding="utf-8")
TEMPLATE = Path("app/site/index.template.html").read_text(encoding="utf-8")
PASSWORD = "correct horse battery staple"


def payload_of(html: str) -> dict:
    raw = re.search(r"const G=(\{.*?\});", html, re.S).group(1)
    return json.loads(raw)


def decrypt(html: str, password: str) -> str:
    p = payload_of(html)
    key = derive_key(password, salt=base64.b64decode(p["salt"]), iterations=p["iter"])
    data = AESGCM(key).decrypt(
        base64.b64decode(p["iv"]), base64.b64decode(p["data"]), None
    )
    return data.decode("utf-8")


def test_roundtrip_and_no_plaintext_leak():
    page = render_site(TEMPLATE, build_payload([fpg_page("SECRET-CASE-77")], [], NOW))
    gate = encrypt_page(page, PASSWORD, GATE)
    assert decrypt(gate, PASSWORD) == page
    for leaked in ("SECRET-CASE-77", "範例石化", "廢鐵", "notion.so"):
        assert leaked not in gate
    assert payload_of(gate)["iter"] == ITERATIONS


def test_wrong_password_fails():
    gate = encrypt_page("<p>x</p>", PASSWORD, GATE)
    with pytest.raises(InvalidTag):
        decrypt(gate, "wrong password entirely")


def test_each_build_uses_new_iv_but_same_key():
    a = encrypt_page("<p>x</p>", PASSWORD, GATE)
    b = encrypt_page("<p>x</p>", PASSWORD, GATE)
    assert payload_of(a)["iv"] != payload_of(b)["iv"]
    assert payload_of(a)["salt"] == base64.b64encode(SALT).decode()


@pytest.mark.parametrize("password", ["", "short", " " * 20])
def test_weak_password_rejected(password):
    with pytest.raises(WeakPasswordError):
        encrypt_page("<p>x</p>", password, GATE)


def test_gate_template_needs_one_placeholder():
    with pytest.raises(ValueError):
        encrypt_page("<p>x</p>", PASSWORD, "<p>no placeholder</p>")
