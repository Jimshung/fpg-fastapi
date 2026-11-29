"""FPG 寄信：版面、分信、檔名編碼、附件完整性、寄送與標記。"""
import asyncio
import email
import hashlib
import io
import smtplib
import zipfile
from datetime import datetime
from email.header import decode_header, make_header

import pytest

from app.scripts import run_mail_digest as script
from app.services import notion_mail_source as source
from app.services.mail_digest import (
    OVERSIZE_NOTE,
    MailCase,
    build_message,
    pack,
    render,
    short_item,
    sort_cases,
)

CHINESE_NAME = "XX-TEST01_這是一個用來測試很長中文檔名的假附件(測試廠).png"


def _case(no, deadline="2026-12-04", files=()):
    return MailCase(
        page_id=f"id-{no}",
        case_no=no,
        announce_date="2026-11-27",
        deadline=deadline,
        items_text="<測試品名>｜10/KG",
        files=list(files),
    )


def _file(tmp_path, name, size=10):
    path = tmp_path / name
    path.write_bytes(b"x" * size)
    return path


def _zip_bytes(names):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name in names:
            zf.writestr(name, b"%PDF-1.4")
    return buffer.getvalue()


def test_sort_by_deadline_then_case_number():
    cases = [_case("B", "2026-12-10"), _case("C"), _case("A", "2026-12-10")]
    assert [c.case_no for c in sort_cases(cases)] == ["C", "A", "B"]


def test_pack_splits_by_size_and_drops_oversize(tmp_path):
    cases = [
        _case("A", files=[_file(tmp_path, "a.pdf", 60)]),
        _case("B", files=[_file(tmp_path, "b.pdf", 60)]),
        _case("C", files=[_file(tmp_path, "c.pdf", 200)]),
    ]
    groups = pack(cases, limit=100)
    assert [[c.case_no for c in g] for g in groups] == [["A"], ["B", "C"]]
    assert cases[2].files == []
    assert cases[2].note == OVERSIZE_NOTE


def test_short_item():
    assert short_item("<測試品名>｜10/KG") == "測試品名 10/KG"
    assert short_item("<甲>｜1/ST\n<乙>｜2/ST") == "甲（共 2 項）"


def test_render_escapes_and_lists_all_cases_only_in_first_email():
    first = _case("AA-1")
    first.vendor_notes = "<script>x</script>"
    cases = [first, _case("BB-2")]
    html_one, _ = render(cases, [first], 1, 2)
    html_two, _ = render(cases, [cases[1]], 2, 2)
    assert "<script>" not in html_one
    assert "BB-2" in html_one
    assert "AA-1" not in html_two


def test_chinese_attachment_name_uses_rfc2047(tmp_path):
    case = _case("XX-TEST01", files=[_file(tmp_path, CHINESE_NAME)])
    message = build_message(
        [case],
        [case],
        index=1,
        total=1,
        sender="a@example.com",
        recipient="b@example.com",
        sent_at=datetime(2026, 11, 27, 8, 5),
    )
    raw = message.as_bytes()
    assert b"filename*" not in raw
    assert b"=?UTF-8?B?" in raw
    names = [
        str(make_header(decode_header(p.get_filename())))
        for p in email.message_from_bytes(raw).walk()
        if p.get_filename()
    ]
    assert names == [CHINESE_NAME]
    assert str(make_header(decode_header(message["Subject"].encode()))).endswith("08:05")


def _page(files, *, sha="", has=True):
    return {
        "id": "p1",
        "properties": {
            "標售案號": {"type": "title", "title": [{"plain_text": "02-UT1"}]},
            "SHA-256": {"type": "rich_text", "rich_text": [{"plain_text": sha}]},
            "有附件": {"type": "checkbox", "checkbox": has},
            "附件": {"type": "files", "files": files},
        },
    }


ZIP_ITEM = {"type": "file", "file": {"url": "https://example.invalid/a.zip"}}


def _collect(monkeypatch, tmp_path, page, data=b""):
    async def fake_download(session, url):
        return data

    monkeypatch.setattr(source, "download", fake_download)
    return asyncio.run(source.collect_attachments(None, page, tmp_path / "out"))


def test_collect_extracts_every_member_with_case_prefix(monkeypatch, tmp_path):
    data = _zip_bytes(["清單.pdf", "規範.pdf"])
    page = _page([ZIP_ITEM], sha=hashlib.sha256(data).hexdigest())
    files = _collect(monkeypatch, tmp_path, page, data)
    assert [f.name for f in files] == ["02-UT1_清單.pdf", "02-UT1_規範.pdf"]


def test_collect_without_attachment(monkeypatch, tmp_path):
    assert _collect(monkeypatch, tmp_path, _page([], has=False)) == []


@pytest.mark.parametrize(
    "page, data",
    [
        (_page([]), b""),  # 標示有附件但欄位空
        (_page([ZIP_ITEM], sha="0" * 64), _zip_bytes(["a.pdf"])),
        (_page([ZIP_ITEM]), b"not a zip"),
        (_page([ZIP_ITEM]), _zip_bytes([])),
    ],
)
def test_collect_rejects_incomplete_attachment(monkeypatch, tmp_path, page, data):
    with pytest.raises(source.AttachmentError):
        _collect(monkeypatch, tmp_path, page, data)


def test_unsent_filter():
    conditions = source.unsent_filter("2026-12-01")["and"]
    assert {"property": "寄信時間", "date": {"is_empty": True}} in conditions
    assert len(source.unsent_filter("2026-12-01", has_sent_property=False)["and"]) == 2


class _Notion:
    database_id = "db"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def ensure_schema(self):
        return {}


@pytest.fixture
def run(monkeypatch, tmp_path):
    """跑寄信流程：兩案、各自一封；回傳 (結束碼, 已標記的 page id)。"""
    marked = []

    def _run(send, *, argv=(), skipped=0):
        async def yes(notion):
            return True

        async def pages(notion, query):
            return [{}]

        async def prepare(found, folder):
            return [_case("A"), _case("B")], skipped

        async def mark(notion, page_id, sent_at):
            marked.append(page_id)

        for name, value in [
            ("GMAIL_ADDRESS", "a@example.com"),
            ("GMAIL_APP_PASSWORD", "pw"),
            ("MAIL_TO", "b@example.com"),
            ("MAIL_START_DATE", "2026-11-01"),
        ]:
            monkeypatch.setattr(script.settings, name, value)
        monkeypatch.setattr(script, "NotionArchiveService", _Notion)
        monkeypatch.setattr(script.source, "has_sent_property", yes)
        monkeypatch.setattr(script.source, "query_pages", pages)
        monkeypatch.setattr(script.source, "mark_sent", mark)
        monkeypatch.setattr(script, "prepare_cases", prepare)
        monkeypatch.setattr(script, "pack", lambda cases: [[c] for c in cases])
        monkeypatch.setattr(script, "send_message", send)
        args = script.parse_args(list(argv))
        return asyncio.run(script.run_mail_digest(args, tmp_path)), marked

    return _run


def test_marks_every_sent_case(run):
    assert run(lambda m, **kw: None) == (0, ["id-A", "id-B"])


def test_failed_email_is_not_marked_and_address_not_logged(run, caplog):
    calls = []

    def send(message, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise smtplib.SMTPRecipientsRefused({"b@example.com": (550, b"no")})

    assert run(send) == (1, ["id-A"])
    assert "example.com" not in caplog.text


def test_dry_run_neither_sends_nor_marks(run, tmp_path):
    def send(message, **kw):
        raise AssertionError("dry-run 不可寄信")

    assert run(send, argv=["--dry-run"]) == (0, [])
    assert (tmp_path / "preview_2.eml").exists()


def test_skipped_case_makes_run_fail(run):
    code, marked = run(lambda m, **kw: None, skipped=1)
    assert code == 1 and len(marked) == 2
