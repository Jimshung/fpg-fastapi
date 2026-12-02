"""清理 Gmail「寄件備份」裡過期的公告信（移到垃圾桶，Gmail 保留 30 天後才真正刪除）。

只動「寄給 MAIL_TO、且主旨以公告前綴開頭」的信，其他信件一律不碰。
"""
from __future__ import annotations

import imaplib
import re
from email.header import decode_header, make_header

IMAP_HOST = "imap.gmail.com"
ALL_MAIL = '"[Gmail]/All Mail"'
SUBJECT_PREFIXES = ("【FPG", "【PCC")


def decode_subject(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace")
    text = re.sub(r"^Subject:\s*", "", text.strip(), flags=re.I)
    text = re.sub(r"\r?\n\s+", " ", text)
    try:
        return str(make_header(decode_header(text)))
    except Exception:
        return text


def is_digest_subject(subject: str, prefixes=SUBJECT_PREFIXES) -> bool:
    return subject.strip().startswith(tuple(prefixes))


def search_query(days: int, recipient: str) -> str:
    return f"in:sent older_than:{days}d to:{recipient}"


def find_old_digests(conn, *, days: int, recipient: str, prefixes=SUBJECT_PREFIXES) -> list[bytes]:
    """回傳符合條件的郵件序號（IMAP message number）。"""
    status, _ = conn.select(ALL_MAIL, readonly=True)
    if status != "OK":
        raise RuntimeError("無法開啟 [Gmail]/All Mail")
    status, data = conn.search(None, "X-GM-RAW", f'"{search_query(days, recipient)}"')
    if status != "OK":
        raise RuntimeError("搜尋失敗")
    matched: list[bytes] = []
    for num in (data[0] or b"").split():
        status, parts = conn.fetch(num, "(BODY.PEEK[HEADER.FIELDS (SUBJECT)])")
        if status != "OK":
            continue
        raw = next((p[1] for p in parts if isinstance(p, tuple)), b"")
        if is_digest_subject(decode_subject(raw), prefixes):
            matched.append(num)
    return matched


def trash(conn, nums: list[bytes]) -> None:
    """重新開啟為可寫，並加上 Trash 標籤（Gmail 會把信移出寄件備份）。"""
    status, _ = conn.select(ALL_MAIL)
    if status != "OK":
        raise RuntimeError("無法開啟 [Gmail]/All Mail")
    for num in nums:
        conn.store(num, "+X-GM-LABELS", "\\Trash")


def cleanup(*, user: str, password: str, recipient: str, days: int,
            delete: bool, prefixes=SUBJECT_PREFIXES) -> int:
    """回傳符合的封數；delete=True 才真的移到垃圾桶。"""
    conn = imaplib.IMAP4_SSL(IMAP_HOST, timeout=120)
    try:
        conn.login(user, password)
        nums = find_old_digests(conn, days=days, recipient=recipient, prefixes=prefixes)
        if delete and nums:
            trash(conn, nums)
        return len(nums)
    finally:
        try:
            conn.logout()
        except Exception:
            pass
