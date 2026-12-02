"""把網頁加密成「輸入密碼才看得到」的單一 HTML（不做網路 I/O）。

密鑰：PBKDF2-HMAC-SHA256；加密：AES-256-GCM。瀏覽器端用內建 WebCrypto 解密，
不載入任何外部程式庫。加密後的檔案放在公開網址上，所以安全性完全取決於密碼強度。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ITERATIONS = 600_000
MIN_PASSWORD_LENGTH = 12
GATE_PLACEHOLDER = "/*__GATE_DATA__*/null"
# 固定、公開的鹽：換版面不會讓各裝置「記住密碼」失效；防的是密碼猜測，不是預先計算表
SALT = hashlib.sha256(b"fpg-fastapi-daily-site-v1").digest()[:16]


class WeakPasswordError(ValueError):
    pass


def derive_key(password: str, *, salt: bytes = SALT, iterations: int = ITERATIONS) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, 32)


def encrypt_page(page_html: str, password: str, gate_template: str) -> str:
    """回傳解鎖頁；案件內容只存在密文裡。"""
    if len((password or "").strip()) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError(f"密碼至少 {MIN_PASSWORD_LENGTH} 個字元")
    if gate_template.count(GATE_PLACEHOLDER) != 1:
        raise ValueError("解鎖頁範本缺少資料佔位符")
    iv = os.urandom(12)
    data = AESGCM(derive_key(password)).encrypt(iv, page_html.encode("utf-8"), None)
    payload = {
        "salt": base64.b64encode(SALT).decode(),
        "iter": ITERATIONS,
        "iv": base64.b64encode(iv).decode(),
        "data": base64.b64encode(data).decode(),
    }
    return gate_template.replace(
        GATE_PLACEHOLDER, json.dumps(payload, separators=(",", ":"))
    )


def encrypt_bytes(key: bytes, data: bytes) -> bytes:
    """附件用：回傳 iv(12 bytes) + 密文（含驗證標籤）。每個檔案用新的隨機 iv。"""
    iv = os.urandom(12)
    return iv + AESGCM(key).encrypt(iv, data, None)
