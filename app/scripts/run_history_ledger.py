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
    parse_json,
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


async def load_saved(notion: NotionArchiveService) -> dict[tuple[str, str], tuple[dict, str]]:
    """已存的報價資料，以 JSON 裡的案號＋次數為鍵（頁面標題被手改過也對得上）。"""
    saved: dict[tuple[str, str], tuple[dict, str]] = {}
    for page in await source.query_pages(
        notion, {"property": LEDGER_PROPERTY, "rich_text": {"is_not_empty": True}}
    ):
        text = source.prop_text(page, LEDGER_PROPERTY)
        data = parse_json(text)
        if data.get("id"):
            saved[(data["id"].upper(), data.get("cnt", ""))] = (page, text)
    return saved


def entry_text(q: dict, win: dict | None, saved: str) -> str:
    """要寫入的內容；已存的得標日不會因為這次沒抓到得標通知而被洗掉。"""
    entry = ledger_entry(q, win)
    old = parse_json(saved)
    if "win" not in entry and old.get("win"):
        entry["win"], entry["wch"] = old["win"], old.get("wch", "gen")
    return dump(entry)


async def page_for(notion: NotionArchiveService, q: dict) -> dict:
    """報價資料要寫在哪一頁；沒有案件頁就先補建。"""
    action, page = await classify(notion, q)
    if action in ("create", "stub"):
        return await backfill_case(notion, q, page)
    if action == "near":
        title = source.prop_text(page, "標售案號")
        logger.warning("%s/%s 寫到疑似同一案的頁「%s」，請確認標題", q["id"], q["cnt"], title)
    return page


async def save_quotes(
    notion: NotionArchiveService, quoted: list[dict], wins: dict[str, dict], dry_run: bool
) -> int:
    """逐案寫入有變動的報價資料，回傳失敗筆數。"""
    saved = await load_saved(notion)
    written = skipped = failures = 0
    for q in quoted:
        page, old_text = saved.get((q["id"].upper(), q["cnt"]), (None, ""))
        text = entry_text(q, wins.get(q["id"].upper()), old_text)
        if text == old_text:
            skipped += 1
            continue
        logger.info("%s %s/%s 報價資料%s", "[dry-run]" if dry_run else "寫入", q["id"], q["cnt"],
                    "（更新）" if old_text else "（新）")
        try:
            if not dry_run:
                page = page or await page_for(notion, q)
                await save_text(notion, page["id"], text)
            written += 1
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("報價資料寫入失敗 %s/%s", q["id"], q["cnt"])
            failures += 1
    logger.info("報價資料：寫入 %s 筆、沒變 %s 筆、失敗 %s 筆（歷史已報價 %s 筆）",
                written, skipped, failures, len(quoted))
    return failures


async def save_stats(notion: NotionArchiveService, missed_by_month: dict) -> None:
    """每月「看過沒報價」統計併進系統頁。"""
    today = datetime.now(_TAIPEI).date()
    start_month = (today - timedelta(days=180)).isoformat()[:7]
    page = await ensure_stats_page(notion)
    old_text = source.prop_text(page, LEDGER_PROPERTY)
    merged = merge_missed(parse_json(old_text).get("missedByMonth", {}), missed_by_month, start_month)
    new_text = dump({"missedByMonth": merged})
    if new_text != old_text:
        await save_text(notion, page["id"], new_text)
        logger.info("每月統計已更新（%s 個月）", len(merged))


async def run(args: argparse.Namespace) -> int:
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
        failures = await save_quotes(notion, history["quoted"], wins, args.dry_run)
        if not args.dry_run:
            await save_stats(notion, history["missedByMonth"])
    return 1 if failures else 0


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    raise SystemExit(asyncio.run(run(_parse_args())))


if __name__ == "__main__":
    main()
