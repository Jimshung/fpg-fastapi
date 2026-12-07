"""NotionArchiveService 的行為：記錄實際送出的 API 請求。拆檔前後都要通過。"""
import asyncio
import zipfile
from datetime import date

import pytest

from app.models.case_record import CaseRecord
from app.services.notion_archive_service import NotionArchiveService


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def _sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", _sleep)


class Notion(NotionArchiveService):
    def __init__(self, replies=None):
        super().__init__(token="t", database_id="0" * 32, notion_version="v1", file_upload_version="v2")
        self.calls, self.uploads = [], []
        self.replies = replies or (lambda method, path, body: {})

    async def request(self, method, path, *, json_body=None, version=None):
        self.calls.append((method, path, json_body))
        return self.replies(method, path, json_body)

    async def upload_file(self, path, *, filename=None, content_type="application/octet-stream"):
        self.uploads.append((filename, content_type))
        return f"up{len(self.uploads)}"


def record(**over):
    return CaseRecord(**{"tndsalno": "T1", "inqcnt": "01", "location": "L",
                         "quote_deadline": "2026-02-01", **over})


def test_upsert_creates_then_updates():
    def replies(existing):
        def inner(method, path, body):
            if path.endswith("/query"):
                return {"results": existing}
            return {"id": "p1"}
        return inner

    new = Notion(replies([]))
    run(new.upsert_case(record()))
    method, path, body = new.calls[-1]
    assert (method, path) == ("POST", "/pages")
    assert body["properties"]["狀態"]["select"]["name"] == "new"
    assert "首次發現" in body["properties"] and "附件" not in body["properties"]

    old = Notion(replies([{"id": "p1", "properties": {}}]))
    run(old.upsert_case(record()))
    method, path, body = old.calls[-1]
    assert (method, path) == ("PATCH", "/pages/p1")
    assert body["properties"]["狀態"]["select"]["name"] == "updated"
    assert "首次發現" not in body["properties"]


def test_upsert_skips_upload_when_zip_unchanged(tmp_path):
    zip_path = tmp_path / "T1.ZIP"
    zip_path.write_bytes(b"PK")
    page = {"id": "p1", "properties": {"SHA-256": {"rich_text": [{"plain_text": "abc"}]}}}

    def replies(method, path, body):
        if path.endswith("/query"):
            return {"results": [page]}
        if "/children" in path:
            return {"results": [{"type": "paragraph", "paragraph": {"rich_text": []}}]}
        return {"id": "p1"}

    notion = Notion(replies)
    run(notion.upsert_case(record(zip_path=str(zip_path), zip_sha256="abc")))
    assert ("T1.ZIP", "application/zip") not in notion.uploads


def test_upsert_many_survives_one_failure():
    class Flaky(Notion):
        async def upsert_case(self, rec):
            if rec.tndsalno == "BAD":
                raise RuntimeError("x")
            return {"id": rec.tndsalno}

    bad = record(tndsalno="BAD")
    assert run(Flaky().upsert_many([bad, record()])) == [None, {"id": "T1"}]
    assert bad.status == "error"


def test_attachment_body_uploads_clears_then_appends(tmp_path):
    zip_path = tmp_path / "T1.ZIP"
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr("a.pdf", b"%PDF-1.4")
    notion = Notion(lambda *a: {"results": []})
    run(notion.sync_attachment_page_body("p1", zip_path, force=True, zip_sha256="f" * 64))
    assert len(notion.uploads) == 1
    method, path, body = notion.calls[-1]
    assert (method, path) == ("PATCH", "/blocks/p1/children") and body["children"]


def test_ensure_schema_patches_only_missing():
    existing = {"標售案號": {"type": "title"}, "公告日": {"type": "date"}}
    notion = Notion(lambda *a: {"properties": existing})
    run(notion.ensure_schema())
    patched = notion.calls[-1][2]["properties"]
    assert "公告日" not in patched and "標售案號" not in patched
    assert "報價資料" in patched and "合約簽章" in patched


def test_month_views_filter_this_and_next_month():
    def replies(method, path, body):
        return {"id": "v1", "filter": {"x": 1}}

    notion = Notion(replies)
    run(notion.ensure_month_views(version="v2", data_source_id="d", name_to_id={"公告日": "a"},
                                  configs=[], existing_by_name={}, today=date(2026, 12, 7)))
    created = [body for method, path, body in notion.calls if method == "POST" and path == "/views"]
    assert [b["name"] for b in created] == ["12 月", "1 月"]
    assert created[1]["filter"]["and"][0]["date"]["on_or_after"] == "2027-01-01"


def test_configure_table_skips_when_columns_missing():
    def replies(method, path, body):
        if path.startswith("/databases/"):
            return {"data_sources": [{"id": "d"}]}
        return {"properties": {}}

    notion = Notion(replies)
    run(notion.configure_desktop_table())
    assert [c[0] for c in notion.calls] == ["GET", "GET"]


def test_upload_file_falls_back_to_older_api_version(tmp_path):
    class _Resp:
        def __init__(self, status):
            self.status = status

        async def json(self):
            return {"id": "u1"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Session:
        statuses = [400, 200, 200]
        versions = []

        def post(self, url, headers=None, **_):
            self.versions.append(headers["Notion-Version"])
            return _Resp(self.statuses.pop(0))

    notion = NotionArchiveService(token="t", database_id="0" * 32, file_upload_version="v2")
    notion._session = _Session()
    path = tmp_path / "a.txt"
    path.write_text("x")
    assert run(notion.upload_file(path)) == "u1"
    assert _Session.versions == ["v2", "2025-09-03", "2025-09-03"]
