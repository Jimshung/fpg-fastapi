"""補建 Notion 缺的案件頁：台塑網「歷史資料」裡你報過價、Notion 卻沒有正常案件頁的案子。

歷史資料只留六個月，越早補越好。補完請接著跑投標紀錄存報價單截圖：
  python -m app.scripts.run_history_backfill --dry-run
  python -m app.scripts.run_history_backfill
  python -m app.scripts.run_bid_history --from 2026-06-08 --to 2026-12-06
"""
from __future__ import annotations

import argparse
import asyncio
import logging

from app.services.fpg_http_client import FpgHttpClient
from app.services.notion_archive_service import NotionArchiveService
from app.services.notion_history_backfill import backfill_case, classify

logger = logging.getLogger(__name__)
_LABEL = {"create": "新建", "stub": "補合約存檔空頁", "near": "疑似標題被改過（略過）", "ok": "已有"}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="用台塑網歷史資料補建缺的 Notion 案件頁")
    parser.add_argument("--dry-run", action="store_true", help="只列出會處理的案件，不寫入")
    parser.add_argument("--login-retries", type=int, default=1)
    return parser.parse_args()


async def run(args: argparse.Namespace) -> int:
    async with (
        FpgHttpClient(login_retries=args.login_retries) as fpg,
        NotionArchiveService() as notion,
    ):
        await fpg.login()
        history = await fpg.fetch_history(missed_detail_days=0)
        todo, near = [], []
        for q in history["quoted"]:
            action, page = await classify(notion, q)
            if action in ("create", "stub"):
                todo.append((q, action, page))
            elif action == "near":
                near.append((q, page))
        for q, page in near:
            title = "".join(t.get("plain_text", "") for t in page["properties"]["標售案號"]["title"])
            logger.warning("略過 %s/%s：Notion 有疑似同一案的頁「%s」，請確認標題", q["id"], q["cnt"], title)
        logger.info("歷史已報價 %s 筆；要補 %s 筆（新建 %s、補空頁 %s）；疑似標題被改 %s 筆",
                    len(history["quoted"]), len(todo),
                    sum(1 for t in todo if t[1] == "create"), sum(1 for t in todo if t[1] == "stub"), len(near))
        for q, action, _ in todo:
            logger.info("%s %s/%s 公告 %s 截止 %s %s", "[dry-run]" if args.dry_run else "補建",
                        q["id"], q["cnt"], q["ann"], q["due"], _LABEL[action])
        if args.dry_run:
            return 0
        failures = 0
        for q, _, page in todo:
            try:
                await backfill_case(notion, q, page)
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception("補建失敗 %s/%s", q["id"], q["cnt"])
                failures += 1
        return 1 if failures else 0


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    raise SystemExit(asyncio.run(run(_parse_args())))


if __name__ == "__main__":
    main()
