"""每日標售網頁的附件：逐檔加密後放進網站（不做網路 I/O）。

附件只能以密文存在；網頁在使用者按下時才在瀏覽器解密。
"""
from __future__ import annotations

import hashlib
import mimetypes
from pathlib import Path

from app.services.site_crypto import encrypt_bytes

ATTACH_DAYS = 7  # 只放最近幾天的附件
MAX_FILE_BYTES = 24 * 1024 * 1024  # 單檔上限（Cloudflare 靜態資產單檔 25 MiB，超過整個部署會失敗；加密多 28 bytes）
MAX_TOTAL_BYTES = 600 * 1024 * 1024  # 全部上限（目前約 70 MB，留餘裕）


def big_notice(cases: list[dict]) -> str:
    """附件太大沒放進網站的清單（給 Telegram）；沒有就回空字串。內容含案號與檔名，只能寫進私人通知，不能印在紀錄裡。"""
    lines = []
    for case in cases:
        for att in case.get("att") or []:
            if att.get("big"):
                lines.append(f"・{case['id']} {att['name']}（{att['size'] / 1048576:.1f} MB）")
    if not lines:
        return ""
    head = f"📎 {len(lines)} 個附件太大，網頁上只列檔名，要到 Notion 看（單檔上限 {MAX_FILE_BYTES // 1048576} MB）"
    return "\n".join([head, *lines])


def display_name(case_no: str, filename: str) -> str:
    """去掉信件用的案號前綴：02-XXXX_圖面.pdf → 圖面.pdf。"""
    prefix = f"{case_no}_"
    return filename[len(prefix):] if filename.startswith(prefix) else filename


def mime_of(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def encrypted_path(case_id: str, index: int, name: str) -> str:
    token = hashlib.sha256(f"{case_id}\0{index}\0{name}".encode()).hexdigest()[:24]
    return f"f/{token}.bin"


def write_encrypted(
    case_id: str,
    files: list[Path],
    key: bytes,
    out_dir: Path,
    *,
    budget: int,
) -> tuple[list[dict], int]:
    """加密寫出；回傳 (附件清單, 用掉的位元組)。超過上限的檔案只留名稱與大小。"""
    entries: list[dict] = []
    used = 0
    for index, path in enumerate(files):
        name = display_name(case_id, path.name)
        size = path.stat().st_size
        entry = {"name": name, "size": size, "mime": mime_of(name)}
        if size > MAX_FILE_BYTES or used + size > budget:
            entry["big"] = True
        else:
            target = out_dir / encrypted_path(case_id, index, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(encrypt_bytes(key, path.read_bytes()))
            entry["path"] = encrypted_path(case_id, index, name)
            used += size
        entries.append(entry)
    return entries, used
