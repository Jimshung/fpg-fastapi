"""FPG 唯讀查詢：歷史資料、得標通知、標案／競標首頁。"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timedelta

from app.services.fpg_bid_list_parser import BidListRow, parse_bid_list
from app.services.fpg_history_parser import BidHistoryRow, parse_bid_history
from app.services.fpg_notice_parser import parse_notice_links, parse_notice_list
from app.services.fpg_overview_parser import parse_bid_overview

from app.services.fpg_quote_detail_parser import parse_quote_detail

from app.services.fpg_session import BidChannelConfig, FpgSession, _TAIPEI, _bid_channels
from app.services.fpg_urls import (
    CMP_WIN_PAGE_PATH,
    HISTORY_PAGE_PATH,
    HISTORY_POST_PATH,
    WIN_PAGE_PATH,
    fpg_url,
)

logger = logging.getLogger(__name__)

HISTORY_DAYS = 180  # 歷史資料頁只提供六個月內
WIN_DAYS = 730


class FpgHistoryMixin(FpgSession):
    """歷史報價、得標通知、投標首頁（不送出任何資料）。"""

    async def _history_html(self, start_date: str, end_date: str, radiostatus: str) -> str:
        """歷史資料頁（依報價截止日）。radiostatus：1 已報價、2 未報價、3 全部。"""
        page_url = fpg_url(HISTORY_PAGE_PATH)
        await self._get(page_url)
        return await self._post_form(
            fpg_url(HISTORY_POST_PATH),
            {
                "FROMJSP": "FJ202HI01",
                "BTN": "goList",
                "querytype": "3",
                "tndsalno": "",
                "podat1": "",
                "podat2": "",
                "iqdat1": start_date,
                "iqdat2": end_date,
                "radiostatus": radiostatus,
            },
            referer=page_url,
        )

    async def search_bid_history(
        self,
        start_date: str,
        end_date: str,
    ) -> list[BidHistoryRow]:
        """歷史資料：依報價截止日（YYYY/MM/DD）查「已報價」案件。

        實測「報價日期」篩選會漏案（規則不明，同截止日的案件有的查得到有的查不到），
        「報價截止日」則穩定：回傳案件的截止日必落在區間內。
        """
        html = await self._history_html(start_date, end_date, "1")
        rows = [r for r in parse_bid_history(html) if r.status_text == "已報價"]
        logger.info("歷史資料（截止日）%s~%s：已報價 %s 筆", start_date, end_date, len(rows))
        return rows

    async def fetch_history(self, *, days: int = HISTORY_DAYS, missed_detail_days: int = 45) -> dict:
        """歷史資料（網站只提供六個月內）：已報價案件含報價單，以及已截止沒報價的案件。

        只讀。missed 的逐案清單只留最近 missed_detail_days 天，更早的只給每月統計。
        """
        today = datetime.now(_TAIPEI).date()
        start, end = (today - timedelta(days=days)).strftime("%Y/%m/%d"), today.strftime("%Y/%m/%d")

        html = await self._history_html(start, end, "1")
        params = {(r.tndsalno, r.inqcnt): r for r in parse_bid_history(html) if r.status_text == "已報價"}
        quoted: list[dict] = []
        for row in parse_bid_list(html):
            hist = params.get((row.id, row.cnt))
            if row.state != "已報價" or hist is None:
                continue
            quote = None
            try:
                quote = parse_quote_detail(await self.fetch_bid_detail_html(hist))
            except Exception as exc:  # noqa: BLE001
                logger.warning("歷史報價單取得失敗：%s", type(exc).__name__)
            if quote is not None and not quote["items"]:
                logger.warning("歷史報價單解析不到明細")
                quote = None
            item = row.as_dict()
            item["quote"] = quote
            quoted.append(item)
        logger.info("歷史報價：%s 筆（報價單取得 %s 筆）", len(quoted), sum(1 for q in quoted if q["quote"]))

        html = await self._history_html(start, end, "2")
        cutoff = (today - timedelta(days=missed_detail_days)).isoformat()
        months: Counter = Counter()
        viewed_months: Counter = Counter()
        missed: list[dict] = []
        for row in parse_bid_list(html):
            month = row.due[:7]
            months[month] += 1
            viewed = row.state == "已檢視"
            viewed_months[month] += viewed
            if row.due >= cutoff:
                missed.append({**row.as_dict(), "viewed": viewed})
        logger.info("歷史未報價：%s 筆（近 %s 天逐案 %s 筆）", sum(months.values()), missed_detail_days, len(missed))
        return {
            "from": start.replace("/", "-"),
            "to": end.replace("/", "-"),
            "quoted": quoted,
            "missed": missed,
            "missedByMonth": {m: [months[m], viewed_months[m]] for m in sorted(months)},
        }

    async def fetch_wins(self, *, since_days: int = WIN_DAYS) -> list[dict]:
        """熱訊「得標通知」（標案、競標管理）：只讀清單。

        絕不開通知的「詳細」：網站會因此把未檢視的通知標成已檢視。
        """
        since = (datetime.now(_TAIPEI).date() - timedelta(days=since_days)).isoformat()
        cfgs = _bid_channels()
        pages = {"gen": (WIN_PAGE_PATH, "FJ202C1PW01"), "cmp": (CMP_WIN_PAGE_PATH, "FJ202C2PW01")}
        out: list[dict] = []
        for key, (path, fromjsp) in pages.items():
            page = fpg_url(path)
            links = parse_notice_links(await self._get(page))
            for blocid, status in links:
                await self._get(page)
                html = await self._post_form(
                    cfgs[key].post,
                    {
                        "FROMJSP": fromjsp,
                        "BTN": "goList",
                        "srh_blocid": blocid,
                        "srh_status": status,
                        "srh_tndsalno": "",
                    },
                    referer=page,
                )
                rows = [r for r in parse_notice_list(html) if r.date >= since]
                out.extend({**r.as_dict(), "ch": key} for r in rows)
        logger.info(
            "得標通知：%s 筆（未檢視 %s 筆）", len(out), sum(1 for w in out if not w["seen"])
        )
        return out

    async def fetch_bid_overview(self) -> dict[str, dict]:
        """標案管理／競標管理：首頁各供應商統計，加上每個數字點進去的案件清單。

        只讀（goList）。清單頁上有「撤銷報價」等按鈕，這裡絕不送出。
        回傳 {"gen": {"suppliers": [...], "cases": [...]}, "cmp": {...}}。
        """
        out: dict[str, dict] = {}
        # 已報價案件的報價單原始 HTML，供事後截圖存檔；不放進 cases（那份會輸出到日曆與網頁）
        self.quoted_html = {}
        for key, cfg in _bid_channels().items():
            html = await self._get(cfg.page)
            suppliers = parse_bid_overview(html)
            if not suppliers:
                raise RuntimeError(f"{cfg.label}首頁解析不到統計表")
            cases: list[dict] = []
            for sup in suppliers:
                for column, code in sup.codes:
                    # 每次先回到首頁再送：直接連續送出時，伺服器會沿用上一次的查詢
                    await self._get(cfg.page)
                    page = await self._post_form(
                        cfg.post,
                        {
                            "FROMJSP": cfg.from_search,
                            "BTN": "goList",
                            "srh_kd": "bysts",
                            "srh_blocid": sup.blocid,
                            "srh_sts": code,
                            "srh_tndsalno": "",
                            "srh_begdat": "",
                            "srh_enddat": "",
                            "stsradio": "ntidat",
                        },
                        referer=cfg.page,
                    )
                    rows = parse_bid_list(page)
                    expected = getattr(sup, column)
                    if len(rows) != expected:
                        logger.warning(
                            "%s %s：首頁 %s 案、清單 %s 案，數字對不起來",
                            cfg.label, column, expected, len(rows),
                        )
                    for row in rows:
                        case = {**row.as_dict(), "sup": sup.name, "col": column}
                        if column == "quoted":
                            case["quote"] = await self._quoted_detail(cfg, sup.blocid, row, key)
                        cases.append(case)
            out[key] = {"suppliers": [s.as_dict() for s in suppliers], "cases": cases}
            logger.info("%s：%s 家供應商、%s 筆案件清單", cfg.label, len(suppliers), len(cases))
        return out

    async def _quoted_detail(
        self, cfg: BidChannelConfig, blocid: str, row: BidListRow, key: str = ""
    ) -> dict | None:
        """已報價案件的報價單（「詳細」按鈕，只讀）。須緊接在該狀態清單之後呼叫。失敗回傳 None。"""
        try:
            html = await self._post_form(
                cfg.post,
                {
                    "FROMJSP": cfg.from_list,
                    "BTN": "goDetail",
                    "blocid": blocid,
                    "tndsalno": row.id,
                    "inqcnt": row.cnt,
                    "status": row.flag,
                    "inqdeldat": row.deldat,
                    "inqpur": "",
                    "inqexpire": row.expire,
                    "quo_from_page": "prc_bid_gen_lst",
                },
                referer=cfg.post,
            )
            detail = parse_quote_detail(html)
            self.quoted_html[(key, row.id, row.cnt)] = html
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s報價單取得失敗：%s", cfg.label, type(exc).__name__)
            return None
        if not detail["items"]:
            logger.warning("%s報價單解析不到明細", cfg.label)
            return None
        return detail

    async def fetch_bid_detail_html(self, row: BidHistoryRow) -> str:
        """歷史資料「詳細」：回傳報價單頁 HTML（需先 search_bid_history）。"""
        post_url = fpg_url(HISTORY_POST_PATH)
        return await self._post_form(
            post_url,
            {
                "FROMJSP": "FJ202HI02",
                "BTN": "goDetail",
                "blocid": row.blocid,
                "tndsalno": row.tndsalno,
                "inqcnt": row.inqcnt,
                "status": row.status_flag,
                "inqdeldat": row.inqdeldat,
                "inqpur": "",
                "inqexpire": row.inqexpire,
                "quo_from_page": "prc_bid_gen_lst",
            },
            referer=post_url,
        )
