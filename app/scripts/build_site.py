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
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import aiohttp

from app.core.config import settings
from app.services import fpg_board
from app.services import notion_mail_source as source
from app.services.fpg_http_client import FpgHttpClient
from app.services.notion_archive_service import NotionArchiveService
from app.services.notion_contract_record import PRICE_PROPERTY, TERMS_PROPERTY
from app.services.notion_ledger import load_ledger
from app.services.pcc_notion_archive_service import PccNotionArchiveService
from app.services.site_app import copy_app_files, load_template
from app.services.site_crypto import WeakPasswordError, derive_key, encrypt_page
from app.services.site_files import ATTACH_DAYS, MAX_TOTAL_BYTES, big_notice, write_encrypted
from app.services.site_data import (
    TAIPEI,
    attach_previous,
    build_payload,
    attach_contract_prices,
    contract_items,
    contract_prices,
    merge_contract_wins,
    merge_ledger,
    overview_payload,
    relisted_ids,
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
BIG_NOTICE_FILE = "big_attachments.txt"  # 在專案根目錄，不在 site/，不會被部署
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


async def fetch_rounds(ids: list[str]) -> list[dict]:
    """重新公告案件的歷次公告頁（上一次通常早於網頁的日期範圍）。"""
    pages: list[dict] = []
    async with NotionArchiveService() as notion:
        for start in range(0, len(ids), 100):  # Notion 一組條件最多 100 個
            query = {"or": [{"property": "標售案號", "title": {"equals": i}} for i in ids[start : start + 100]]}
            pages += await source.query_pages(notion, query)
    return pages


async def attach_files(
    payload: dict, fpg_pages: list[dict], key: bytes, out_dir: Path, today: datetime
) -> tuple[int, int, int]:
    """下載、解壓並逐檔加密最近幾天的附件。回傳 (成功案數, 失敗案數, 位元組)。"""
    cutoff = (today.date() - timedelta(days=ATTACH_DAYS - 1)).isoformat()
    due_today = set(payload.get("today") or [])  # 今日截止的案件不論公告日都帶附件
    pages = {p["id"]: p for p in fpg_pages}
    shutil.rmtree(out_dir / "f", ignore_errors=True)
    done = failed = used = 0
    timeout = aiohttp.ClientTimeout(total=180)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for record in payload["cases"]:
            recent = record["ann"] >= cutoff or record["id"] in due_today
            if record["src"] != "fpg" or not record["files"] or not recent:
                continue
            page = pages.get(record["pid"])
            try:
                with tempfile.TemporaryDirectory(prefix="fpg_site_") as tmp:
                    files = await source.collect_attachments(session, page, Path(tmp))
                    record["att"], size = write_encrypted(
                        record["id"], files, key, out_dir, budget=MAX_TOTAL_BYTES - used
                    )
                    used += size
                done += 1
            except source.AttachmentError:
                # 訊息不含下載網址；網頁會提示改到 Notion 看
                record["attErr"] = True
                failed += 1
    return done, failed, used


OVERVIEW_TIMEOUT_S = 600
RECOMMENDED_PASSWORD_LENGTH = 16


async def fetch_overview() -> dict:
    """登入 FPG 抓標案／競標管理首頁、歷史報價、得標通知。

    驗證碼重試次數壓低，別拖慢整個建置。後兩項失敗只少那一塊，不影響其他。
    """
    async with FpgHttpClient(login_retries=6) as client:
        await client.login()
        raw = await client.fetch_bid_overview()
        for key, fetch in (("history", client.fetch_history), ("wins", client.fetch_wins)):
            try:
                raw[key] = await fetch()
            except Exception as exc:  # noqa: BLE001
                logger.warning("%s取得失敗，網頁不顯示：%s", key, type(exc).__name__)
        # 得標通知有時漏發：用買賣合約書補上；取不到就維持得標通知原樣
        try:
            contracts = await client.fetch_contracts()
            before = len(raw.get("wins") or [])
            raw["wins"] = merge_contract_wins(raw.get("wins") or [], contracts)
            logger.info("合約書補得標：%s 筆", len(raw["wins"]) - before)
        except Exception as exc:  # noqa: BLE001
            logger.warning("合約書取得失敗，得標只看通知：%s", type(exc).__name__)
        return raw


async def add_ledger(raw: dict, now: datetime) -> dict:
    """把 Notion 累積的歷史報價併進來（台塑網只留六個月）；讀不到就維持原樣，不讓建置失敗。"""
    try:
        async with NotionArchiveService() as notion:
            entries, stats = await load_ledger(notion)
            merged = merge_ledger(raw, entries, stats, now.date().isoformat())
            logger.info("歷史報價：累積 %s 筆、合併後 %s 筆", len(entries), len(merged["history"]["quoted"]))
            try:
                pages = await source.query_pages(
                    notion, {"property": PRICE_PROPERTY, "rich_text": {"is_not_empty": True}}
                )
                prices = contract_prices(pages)
                attach_contract_prices(merged["history"], prices)
                logger.info("合約價：%s 案", len(prices))
            except Exception as exc:  # noqa: BLE001
                logger.warning("合約金額讀取失敗，維持報價價：%s", type(exc).__name__)
        return merged
    except Exception as exc:  # noqa: BLE001
        logger.warning("累積的歷史報價讀取失敗，只顯示台塑網現有六個月：%s", type(exc).__name__)
        return raw


async def fetch_contract_items() -> list[dict]:
    """合約管理頁：Notion 已存的合約（履約期限、匯款資訊）。讀不到就不顯示該頁，不讓建置失敗。"""
    try:
        async with NotionArchiveService() as notion:
            pages = await source.query_pages(
                notion, {"property": TERMS_PROPERTY, "rich_text": {"is_not_empty": True}}
            )
        items = contract_items(pages)
        logger.info("合約管理：%s 份", len(items))
        return items
    except Exception as exc:  # noqa: BLE001
        logger.warning("合約摘要讀取失敗，網頁不顯示合約管理：%s", type(exc).__name__)
        return []


async def run(args: argparse.Namespace) -> int:
    if not settings.NOTION_TOKEN or not settings.NOTION_DATABASE_ID:
        logger.error("請設定 NOTION_TOKEN / NOTION_DATABASE_ID")
        return 2
    password = (settings.SITE_PASSWORD or "").strip()
    if not args.plain and not password:
        logger.error("請設定 SITE_PASSWORD（至少 12 字元）；只在本機預覽可加 --plain")
        return 2
    if password and len(password) < RECOMMENDED_PASSWORD_LENGTH:
        # 只警告不擋：擋掉會讓網站停止更新。公開網址上的密文可被離線猜密碼，越長越安全
        logger.warning("SITE_PASSWORD 不到 %s 字元，建議換成更長的隨機密碼", RECOMMENDED_PASSWORD_LENGTH)
    now = datetime.now(TAIPEI)
    since = window_start(now)
    fpg_pages = await fetch_pages(NotionArchiveService, since, "公告日")
    if settings.PCC_NOTION_DATABASE_ID:
        pcc_pages = await fetch_pages(PccNotionArchiveService, since, "公告日期")
    else:
        logger.warning("未設定 PCC_NOTION_DATABASE_ID，網頁不含政府變賣")
        pcc_pages = []
    payload = build_payload(fpg_pages, pcc_pages, now)
    try:
        attach_previous(payload["cases"], await fetch_rounds(relisted_ids(payload["cases"])))
    except Exception as exc:  # noqa: BLE001
        logger.warning("上次公告讀取失敗，網頁只標次數：%s", type(exc).__name__)
    # 今日截止以台塑公報頁為準；抓不到時退回歸檔的截止日，不讓整個網頁失敗
    try:
        rows = await asyncio.to_thread(lambda: fpg_board.parse_board(fpg_board.fetch_html()))
        if not rows:
            raise ValueError("公報頁解析不到案件")
        due_n = fpg_board.apply_board(payload, rows, now.date().isoformat())
        logger.info("公報：台灣案 %s 件，今日截止 %s 案", len(rows), due_n)
    except Exception as exc:  # noqa: BLE001
        logger.warning("公報頁取得失敗，今日截止改用歸檔資料：%s", type(exc).__name__)
    # 只有明確開啟才登入 FPG（網頁建置預設不登入）；失敗不影響其他內容
    if os.environ.get("SITE_FETCH_OVERVIEW") == "true":
        try:
            raw = await asyncio.wait_for(fetch_overview(), OVERVIEW_TIMEOUT_S)
            raw = await add_ledger(raw, now)
            payload["overview"] = overview_payload(raw, now)
        except Exception as exc:  # noqa: BLE001
            logger.warning("標案管理首頁統計取得失敗，網頁不顯示：%s", type(exc).__name__)
    payload["contracts"] = await fetch_contract_items()
    out_dir = Path(args.out)
    if not args.plain:
        done, failed, used = await attach_files(
            payload, fpg_pages, derive_key(password), out_dir, now
        )
        logger.info(
            "附件：%s 案已加密、%s 案取得失敗、%.0f MB", done, failed, used / 1048576
        )
        # 太大的附件清單寫到網站資料夾之外，交給 workflow 發 Telegram（不印進公開紀錄）
        notice = big_notice(payload["cases"])
        Path(BIG_NOTICE_FILE).unlink(missing_ok=True)
        if notice:
            Path(BIG_NOTICE_FILE).write_text(notice, encoding="utf-8")
            logger.info("有 %s 個附件太大，已寫入通知檔", notice.count("\n"))
    for record in payload["cases"]:
        record.pop("pid", None)
    inner = page = render_site(load_template(TEMPLATE), payload)
    if not args.plain:
        try:
            page = encrypt_page(page, password, load_template(GATE_TEMPLATE))
        except WeakPasswordError as exc:
            logger.error("%s", exc)
            return 2
    target = write_site(out_dir, page, "" if args.plain else inner)
    copy_app_files(out_dir)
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
