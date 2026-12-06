"""歷史報價累積：台塑網只留六個月，每天把報價資料存回 Notion，超過六個月也查得到。

- 每筆已報價案件的完整報價（品項、價格、有效期限、得標通知日）→ 案件頁的「報價資料」欄位
- 沒有案件頁的（歸檔漏抓、歸檔上線前的案子）先用歷史資料補建
- 每月「看過沒報價」統計 → 系統頁「__歷史統計」
網站建置時會讀回來，和台塑網現有資料合併（見 site_data.merge_ledger）。

用法：
  python -m app.scripts.run_history_ledger --dry-run
  python -m app.scripts.run_history_ledger
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from app.services import notion_mail_source as source
from app.services.fpg_http_client import FpgHttpClient
from app.services.notion_archive_service import NotionArchiveService
from app.services.notion_history_backfill import backfill_case, classify
from app.services.notion_ledger import (
    LEDGER_PROPERTY,
    dump,
    ensure_stats_page,
    ledger_entry,
    page_title,
    read_text,
    save_text,
)
from app.services.site_data import merge_missed

logger = logging.getLogger(__name__)
_TAIPEI = timezone(timedelta(hours=8))


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="歷史報價累積到 Notion")
    parser.add_argument("--dry-run", action="store_true", help="只列出會寫入的案件，不寫入")
    parser.add_argument("--login-retries", type=int, default=1)
    return parser.parse_args()


def first_wins(wins: list[dict]) -> dict[str, dict]:
    """同一案號多筆得標通知時取最早的一筆（大小寫不分）。"""
    out: dict[str, dict] = {}
    for w in sorted(wins, key=lambda w: w["date"]):
        out.setdefault(w["id"].upper(), w)
    return out


async def run(args: argparse.Namespace) -> int:
    failures = written = skipped = 0
    async with (
        FpgHttpClient(login_retries=args.login_retries) as fpg,
        NotionArchiveService() as notion,
    ):
        await fpg.login()
        history = await fpg.fetch_history(missed_detail_days=0)
        try:
            wins = first_wins(await fpg.fetch_wins())
        except Exception as exc:  # noqa: BLE001
            logger.warning("得標通知取得失敗，這次不更新得標日：%s", type(exc).__name__)
            wins = {}
        await notion.ensure_schema()  # 第一次會多一個「報價資料」欄位

        existing: dict[tuple[str, str], tuple[dict, str]] = {}
        stats_text = ""
        for page in await source.query_pages(
            notion, {"property": LEDGER_PROPERTY, "rich_text": {"is_not_empty": True}}
        ):
            cnt = "".join(t.get("plain_text", "") for t in page["properties"].get("公告次數", {}).get("rich_text", []))
            existing[(page_title(page).upper(), cnt)] = (page, read_text(page))

        for q in history["quoted"]:
            entry = ledger_entry(q, wins.get(q["id"].upper()))
            text = dump(entry)
            page, saved = existing.get((q["id"].upper(), q["cnt"]), (None, ""))
            if saved:
                # 已存的得標日不會因為這次沒抓到得標通知而被洗掉
                try:
                    old = json.loads(saved)
                except ValueError:
                    old = {}
                if "win" not in entry and old.get("win"):
                    entry["win"], entry["wch"] = old["win"], old.get("wch", "gen")
                    text = dump(entry)
            if saved == text:
                skipped += 1
                continue
            logger.info("%s %s/%s 報價資料%s", "[dry-run]" if args.dry_run else "寫入", q["id"], q["cnt"],
                        "（更新）" if saved else "（新）")
            if args.dry_run:
                written += 1
                continue
            try:
                if page is None:
                    action, page = await classify(notion, q)
                    if action in ("create", "stub"):
                        page = await backfill_case(notion, q, page)
                await save_text(notion, page["id"], text)
                written += 1
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception("報價資料寫入失敗 %s/%s", q["id"], q["cnt"])
                failures += 1

        # 每月統計
        today = datetime.now(_TAIPEI).date()
        start_month = (today - timedelta(days=180)).isoformat()[:7]
        stats_page = None if args.dry_run else await ensure_stats_page(notion)
        if stats_page is not None:
            try:
                stats_text = read_text(stats_page)
                stored = json.loads(stats_text).get("missedByMonth", {}) if stats_text else {}
            except ValueError:
                stored = {}
            merged = merge_missed(stored, history["missedByMonth"], start_month)
            new_text = dump({"missedByMonth": merged})
            if new_text != stats_text:
                await save_text(notion, stats_page["id"], new_text)
                logger.info("每月統計已更新（%s 個月）", len(merged))
        logger.info("報價資料：寫入 %s 筆、沒變 %s 筆、失敗 %s 筆（歷史已報價 %s 筆）",
                    written, skipped, failures, len(history["quoted"]))
    return 1 if failures else 0


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    raise SystemExit(asyncio.run(run(_parse_args())))


if __name__ == "__main__":
    main()
