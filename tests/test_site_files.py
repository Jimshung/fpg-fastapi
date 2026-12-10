"""網頁附件加密：全部用假檔案與假密碼，不連網。"""
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import app.services.site_files as site_files
from app.services.site_crypto import derive_key
from app.services.site_files import (
    display_name,
    encrypted_path,
    mime_of,
    write_encrypted,
)

KEY = derive_key("correct horse battery staple")


def make(tmp_path, name, data):
    path = tmp_path / "src" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return path


def test_display_name_and_mime():
    assert display_name("DEMO-1", "DEMO-1_圖面.pdf") == "圖面.pdf"
    assert display_name("DEMO-1", "別的.pdf") == "別的.pdf"
    assert mime_of("a.pdf") == "application/pdf"
    assert mime_of("noext") == "application/octet-stream"


def test_encrypted_file_roundtrip_and_hidden_name(tmp_path):
    secret = b"%PDF-1.4 confidential drawing"
    path = make(tmp_path, "DEMO-1_secret-plan.pdf", secret)
    entries, used = write_encrypted("DEMO-1", [path], KEY, tmp_path / "out", budget=10**9)
    entry = entries[0]
    blob = (tmp_path / "out" / entry["path"]).read_bytes()
    assert secret not in blob and b"secret-plan" not in entry["path"].encode()
    assert AESGCM(KEY).decrypt(blob[:12], blob[12:], None) == secret
    assert (entry["name"], entry["size"], used) == ("secret-plan.pdf", len(secret), len(secret))


def test_each_file_gets_its_own_path_and_iv(tmp_path):
    a = make(tmp_path, "DEMO-1_a.txt", b"same")
    b = make(tmp_path, "DEMO-1_b.txt", b"same")
    entries, _ = write_encrypted("DEMO-1", [a, b], KEY, tmp_path / "out", budget=10**9)
    assert entries[0]["path"] != entries[1]["path"]
    blobs = [(tmp_path / "out" / e["path"]).read_bytes() for e in entries]
    assert blobs[0][:12] != blobs[1][:12]


def test_oversize_and_budget_keep_only_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(site_files, "MAX_FILE_BYTES", 10)
    big = make(tmp_path, "DEMO-1_big.bin", b"x" * 11)
    ok = make(tmp_path, "DEMO-1_ok.bin", b"x" * 5)
    entries, used = write_encrypted("DEMO-1", [big, ok], KEY, tmp_path / "out", budget=4)
    assert entries[0]["big"] and "path" not in entries[0]
    assert entries[1]["big"] and used == 0  # 剩餘額度不夠
    assert not (tmp_path / "out" / "f").exists()


def test_encrypted_path_is_stable():
    assert encrypted_path("DEMO-1", 0, "a.pdf") == encrypted_path("DEMO-1", 0, "a.pdf")
    assert encrypted_path("DEMO-1", 0, "a.pdf").startswith("f/")


def test_big_notice_lists_only_big_attachments():
    cases = [
        {"id": "A1", "att": [{"name": "ok.pdf", "size": 1024}, {"name": "huge.zip", "size": 30 * 1048576, "big": True}]},
        {"id": "A2", "att": []},
        {"id": "A3"},
    ]
    text = site_files.big_notice(cases)
    assert "A1 huge.zip（30.0 MB）" in text and "ok.pdf" not in text and text.startswith("📎 1 個")
    assert site_files.big_notice(cases[1:]) == ""
