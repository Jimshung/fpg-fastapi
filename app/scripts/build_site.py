"""產生每日標售網頁（單一 HTML，資料直接內嵌，再用 SITE_PASSWORD 加密）。

用法:
  python -m app.scripts.build_site                 # 加密後輸出到 site/
  python -m app.scripts.build_site --plain         # 不加密（只供本機預覽）
  python -m app.scripts.build_site --out DIR

案件資料含聯絡人：加密檔才可放到公開網址；不加密的輸出不可 commit、
不可上傳，紀錄也不可印出案件內容。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime
from pathlib import Path

from app.core.config import settings
from app.services import notion_mail_source as source
from app.services.notion_archive_service import NotionArchiveService
from app.services.pcc_notion_archive_service import PccNotionArchiveService
from app.services.site_crypto import WeakPasswordError, encrypt_page
from app.services.site_data import (
    TAIPEI,
    build_payload,
    render_site,
    window_start,
    write_site,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
)
logger = logging.getLogger(__name__)

SITE_DIR = Path(__file__).resolve().parents[1] / "site"
TEMPLATE = SITE_DIR / "index.template.html"
GATE_TEMPLATE = SITE_DIR / "gate.template.html"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="產生每日標售網頁")
    parser.add_argument("--out", default="site", help="輸出資料夾（預設 site）")
    parser.add_argument(
        "--plain", action="store_true", help="不加密（只供本機預覽，不可公開）"
    )
    return parser.parse_args(argv)


async def fetch_pages(service, since: str, date_property: str) -> list[dict]:
    query = {
        "and": [
            {"property": date_property, "date": {"on_or_after": since}},
            {"property": "狀態", "select": {"does_not_equal": "error"}},
        ]
    }
    async with service() as notion:
        return await source.query_pages(notion, query)


async def run(args: argparse.Namespace) -> int:
    if not settings.NOTION_TOKEN or not settings.NOTION_DATABASE_ID:
        logger.error("請設定 NOTION_TOKEN / NOTION_DATABASE_ID")
        return 2
    password = (settings.SITE_PASSWORD or "").strip()
    if not args.plain and not password:
        logger.error("請設定 SITE_PASSWORD（至少 12 字元）；只在本機預覽可加 --plain")
        return 2
    now = datetime.now(TAIPEI)
    since = window_start(now)
    fpg_pages = await fetch_pages(NotionArchiveService, since, "公告日")
    if settings.PCC_NOTION_DATABASE_ID:
        pcc_pages = await fetch_pages(PccNotionArchiveService, since, "公告日期")
    else:
        logger.warning("未設定 PCC_NOTION_DATABASE_ID，網頁不含政府變賣")
        pcc_pages = []
    payload = build_payload(fpg_pages, pcc_pages, now)
    page = render_site(TEMPLATE.read_text(encoding="utf-8"), payload)
    if not args.plain:
        try:
            page = encrypt_page(page, password, GATE_TEMPLATE.read_text(encoding="utf-8"))
        except WeakPasswordError as exc:
            logger.error("%s", exc)
            return 2
    target = write_site(Path(args.out), page)
    # 只記數量，不記案件內容
    logger.info(
        "已產生網頁（%s）：台塑 %s 案、政府變賣 %s 案、%.0f KB",
        "未加密" if args.plain else "已加密",
        len(fpg_pages),
        len(pcc_pages),
        target.stat().st_size / 1024,
    )
    return 0


def main(argv: list[str] | None = None) -> None:
    raise SystemExit(asyncio.run(run(parse_args(argv))))


if __name__ == "__main__":
    main(sys.argv[1:])
