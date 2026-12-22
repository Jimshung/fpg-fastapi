"""買賣合約書存檔：把合約 PDF（簽訂完成版、列印版、匯款通知單、提運安全告知單）存進 Notion 案件頁。

台塑網只留七年內的合約資料，PDF 能留多久不確定；這裡每天備份一次。
只讀台塑網（絕不執行簽章），已存好且台塑已簽章的合約不會重抓。

用法：
  python -m app.scripts.run_contract_archive --dry-run
  python -m app.scripts.run_contract_archive [--since 2026-01-01] [--limit 5] [--force]
  python -m app.scripts.run_contract_archive --deep     # 往前查七年（補存一年前的舊合約）
"""
from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import date

from app.services.fpg_http_client import FpgHttpClient
from app.services.notion_archive_service import NotionArchiveService
from app.services.notion_contract_record import (
    NO_PRICE, ensure_page, needs_contract, needs_price, needs_terms, sync_contract, sync_extras, sync_terms,
)
from app.utils.public_log import setup_logging

logger = logging.getLogger(__name__)
ROW_ATTEMPTS = 3
ROW_RETRY_PAUSE = 5.0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FPG 買賣合約書 → Notion")
    parser.add_argument("--since", type=date.fromisoformat, default=None, help="通知日起（YYYY-MM-DD，預設全部）")
    parser.add_argument("--limit", type=int, default=0, help="最多處理幾份（0＝不限；第一次可先小量試）")
    parser.add_argument("--dry-run", action="store_true", help="只列出會處理的合約，不下載不寫入")
    parser.add_argument("--deep", action="store_true", help="用通知日區間往前查七年（平常的狀態查詢只列最近一年）")
    parser.add_argument("--terms-only", action="store_true",
                        help="只補「合約摘要」欄：已有案件頁的合約才處理，不傳 PDF、不建空頁、不動其他欄位（--limit 套用）")
    parser.add_argument("--force", action="store_true", help="已存過也重做")
    parser.add_argument("--login-retries", type=int, default=1, help="登入（驗證碼）最多嘗試次數")
    return parser.parse_args()


async def _archive_one(fpg, notion, row, page) -> bool:
    for attempt in range(1, ROW_ATTEMPTS + 1):
        try:
            docs = await fpg.download_contract_docs(row)
            if not docs:
                logger.warning("合約 %s 一份 PDF 都沒抓到", row.cntrbno)
                return False
            kinds = await sync_contract(notion, page, row, docs)
            logger.info("已存 %s：%s", row.cntrbno, "、".join(kinds))
            return True
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("合約存檔失敗 %s（第 %s/%s 次）", row.cntrbno, attempt, ROW_ATTEMPTS)
            if attempt < ROW_ATTEMPTS:
                await asyncio.sleep(ROW_RETRY_PAUSE)
    return False


async def _extras_one(fpg, notion, row, page) -> bool:
    """已存過 PDF 的舊合約：只讀合約金額、履約期限與匯款資訊寫進欄位，不重傳檔案。"""
    try:
        docs = await fpg.download_contract_docs(row)
        if not docs:
            logger.warning("合約 %s 一份 PDF 都沒抓到", row.cntrbno)
            return False
        wrote = await sync_extras(notion, page, row, docs)
        for name, value in wrote.items():
            logger.info("%s %s：%s", name, row.cntrbno, "讀不到" if value.endswith(("=-", NO_PRICE)) else "已讀到")
        return True
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("合約補欄位失敗 %s", row.cntrbno)
        return False


async def _terms_one(fpg, notion, row, page) -> bool:
    try:
        docs = await fpg.download_contract_docs(row)
        if not docs:
            logger.warning("合約 %s 一份 PDF 都沒抓到", row.cntrbno)
            return False
        value = await sync_terms(notion, page, row, docs)
        logger.info("合約摘要 %s：%s", row.cntrbno, "讀不到" if value == "-" else "已讀到")
        return True
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("合約摘要失敗 %s", row.cntrbno)
        return False


async def _run_terms_only(fpg, notion, rows, args) -> int:
    todo = []
    for row in rows:
        page = await notion.find_page(row.tndsalno, row.inqcnt)
        if page is not None and needs_terms(page, row):
            todo.append((row, page))
    if args.limit:
        todo = todo[: args.limit]
    logger.info("只補合約摘要：%s 份（共 %s 份）", len(todo), len(rows))
    if args.dry_run:
        for row, _ in todo:
            logger.info("[dry-run] %s 通知日 %s", row.cntrbno, row.notice_date)
        return 0
    failures = 0
    for row, page in todo:
        if not await _terms_one(fpg, notion, row, page):
            failures += 1
    return 1 if failures else 0


async def run(args: argparse.Namespace) -> int:
    failures = 0
    async with (
        FpgHttpClient(login_retries=args.login_retries) as fpg,
        NotionArchiveService() as notion,
    ):
        await fpg.login()
        rows = await fpg.fetch_contracts(deep=args.deep)
        if args.since:
            rows = [r for r in rows if r.notice_date >= args.since.isoformat()]
        await notion.ensure_schema()
        if args.terms_only:
            return await _run_terms_only(fpg, notion, rows, args)

        pending = []
        extras_only = []
        for row in rows:
            page = await notion.find_page(row.tndsalno, row.inqcnt)
            if page is None:
                if not args.dry_run:
                    page = await ensure_page(notion, row)
                pending.append((row, page))
            elif needs_contract(page, row, force=args.force):
                pending.append((row, page))
            elif needs_price(page, row) or needs_terms(page, row):
                extras_only.append((row, page))
        if args.limit:
            pending = pending[: args.limit]
        logger.info("待存合約：%s 份（共 %s 份）", len(pending), len(rows))
        for row, page in pending:
            logger.info(
                "%s %s 通知日 %s 台塑簽章 %s%s", "[dry-run]" if args.dry_run else "待存",
                row.cntrbno, row.notice_date, row.fpg_signed or "未簽完",
                "" if page else "（Notion 沒有案件頁，會新建合約存檔頁）",
            )
        if args.dry_run:
            return 0
        logger.info("只補合約金額／履約期限：%s 份", len(extras_only))
        for row, page in pending:
            if not await _archive_one(fpg, notion, row, page):
                failures += 1
        for row, page in extras_only:
            if not await _extras_one(fpg, notion, row, page):
                failures += 1
    return 1 if failures else 0


def main() -> None:
    setup_logging("%(asctime)s - %(levelname)s - %(message)s")
    raise SystemExit(asyncio.run(run(_parse_args())))


if __name__ == "__main__":
    main()
