"""FPG 電子市集 HTTP client（登入／搜尋／讀詢價與報價／下載附件）。"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

from app.models.case_record import CaseRecord
from app.services.fpg_claim_client import FpgClaimMixin
from app.services.fpg_contract_client import FpgContractMixin
from app.services.fpg_history_client import FpgHistoryMixin
from app.services.fpg_parser import (
    fill_missing_announce_dates,
    merge_records,
    parse_bid_go_detail,
    parse_bulletin_case_keys,
    parse_bulletin_cases,
    parse_bulletin_itemnum,
    parse_bulletin_total_pages,
    parse_fromjsp,
    parse_inquiry_form,
    parse_quote_form,
)
from app.services.fpg_session import _bid_channels
from app.services.fpg_urls import (
    BULLETIN_PAGE_PATH,
    BULLETIN_POST_PATH,
    fpg_base_url,
    fpg_url,
)

logger = logging.getLogger(__name__)


class FpgHttpClient(
    FpgHistoryMixin,
    FpgContractMixin,
    FpgClaimMixin,
):
    """對外的 FPG client；這裡放公告搜尋、案件明細與附件下載。"""

    async def search_bulletin_by_announce_date(
        self,
        start_date: str,
        end_date: str,
    ) -> list[CaseRecord]:
        """依公告日搜尋，回傳公報摘要 CaseRecord（已去重）。"""
        bulletin_page = fpg_url(BULLETIN_PAGE_PATH)
        bulletin_post = fpg_url(BULLETIN_POST_PATH)
        await self._get(bulletin_page)
        first = await self._bulletin_list(start_date, end_date, page="1", itemnum="")
        records = parse_bulletin_cases(first)
        # 若細部 parser 漏案，至少保留案號
        for tnd, inq in parse_bulletin_case_keys(first):
            if not any(r.tndsalno == tnd and r.inqcnt == inq for r in records):
                records.append(CaseRecord(tndsalno=tnd, inqcnt=inq))
        pages = parse_bulletin_total_pages(first)
        itemnum = parse_bulletin_itemnum(first)
        logger.info(
            "公報搜尋 %s~%s：第 1/%s 頁，本頁 %s 案，itemnum=%s",
            start_date,
            end_date,
            pages,
            len(records),
            itemnum,
        )
        seen = {(r.tndsalno, r.inqcnt) for r in records}
        for page in range(2, pages + 1):
            html = await self._bulletin_list(
                start_date,
                end_date,
                page=str(page),
                itemnum=itemnum,
                btn="goPage",
            )
            page_records = parse_bulletin_cases(html)
            for tnd, inq in parse_bulletin_case_keys(html):
                if not any(r.tndsalno == tnd and r.inqcnt == inq for r in page_records):
                    page_records.append(CaseRecord(tndsalno=tnd, inqcnt=inq))
            logger.info("公報第 %s 頁：%s 案", page, len(page_records))
            for record in page_records:
                key = (record.tndsalno, record.inqcnt)
                if key in seen:
                    continue
                seen.add(key)
                records.append(record)
        for record in records:
            record.source_url = bulletin_post
        filled = fill_missing_announce_dates(records, start_date, end_date)
        if filled:
            logger.info(
                "單一公告日 %s：補上空白公告日 %s 筆",
                start_date,
                filled,
            )
        return records

    async def enrich_case(self, base: CaseRecord) -> CaseRecord:
        """以標案／競標管理詢價／報價明細 enrichment；找不到則保留公報摘要。"""
        channels = _bid_channels()
        primary = base.bid_channel if base.bid_channel in channels else "gen"
        fallback = "cmp" if primary == "gen" else "gen"
        last_error = ""
        for channel in (primary, fallback):
            try:
                enriched = await self._enrich_via_channel(base, channel)
            except Exception as exc:
                last_error = str(exc)
                logger.exception(
                    "%s擷取案件失敗 %s/%s",
                    channels[channel].label,
                    base.tndsalno,
                    base.inqcnt,
                )
                continue
            if enriched is not None:
                return enriched
        if last_error:
            base.status = "error"
            base.error = last_error
            base.mark_incomplete_shell()
            return base
        logger.info(
            "標案／競標管理皆無報價單，使用公報摘要 %s/%s",
            base.tndsalno,
            base.inqcnt,
        )
        if base.mark_incomplete_shell():
            logger.warning(
                "公報摘要亦為空殼，略過當成功案 %s/%s",
                base.tndsalno,
                base.inqcnt,
            )
            return base
        base.status = "new"
        if not base.error:
            base.error = ""
        return base

    async def _enrich_via_channel(
        self,
        base: CaseRecord,
        channel: str,
    ) -> CaseRecord | None:
        cfg = _bid_channels()[channel]
        record = CaseRecord(
            tndsalno=base.tndsalno,
            inqcnt=base.inqcnt,
            bid_channel=channel,
        )
        record.source_url = cfg.post
        await self._get(cfg.page)
        list_html = await self._post_form(
            cfg.post,
            {
                "FROMJSP": cfg.from_search,
                "BTN": "goList",
                "srh_kd": "bytndsalno",
                "srh_blocid": "",
                "srh_sts": "",
                "srh_tndsalno": base.tndsalno,
                "srh_begdat": "",
                "srh_enddat": "",
                "dateradio": "ntidat",
                "stsradio": "ntidat",
            },
            referer=cfg.page,
        )
        detail = parse_bid_go_detail(list_html)
        if not detail:
            logger.info(
                "%s無報價單 %s/%s",
                cfg.label,
                base.tndsalno,
                base.inqcnt,
            )
            return None

        blocid, tnd, inq = detail
        record.blocid = blocid
        record.tndsalno = tnd
        record.inqcnt = inq

        page_html = await self._post_form(
            cfg.post,
            {
                "FROMJSP": cfg.from_list,
                "BTN": "goQuo",
                "blocid": blocid,
                "tndsalno": tnd,
                "inqcnt": inq,
                "status": "",
                "inqdeldat": "",
                "inqpur": "",
                "inqexpire": "",
                "quo_from_page": "prc_bid_gen_lst",
            },
            referer=cfg.post,
        )
        fromjsp = parse_fromjsp(page_html) or cfg.from_detail

        inquiry_html = page_html
        quote_html = page_html
        if "七、報價明細" not in page_html:
            quote_html = await self._post_form(
                cfg.post,
                {
                    "FROMJSP": fromjsp,
                    "BTN": "goQuo",
                    "blocid": blocid,
                    "tndsalno": tnd,
                    "inqcnt": inq,
                },
                referer=cfg.post,
            )
        if "委託公司" not in inquiry_html and "二、委託公司" not in inquiry_html:
            inquiry_html = await self._post_form(
                cfg.post,
                {
                    "FROMJSP": parse_fromjsp(quote_html) or fromjsp,
                    "BTN": "goInq",
                    "blocid": blocid,
                    "tndsalno": tnd,
                    "inqcnt": inq,
                },
                referer=cfg.post,
            )

        parse_inquiry_form(inquiry_html, record)
        parse_quote_form(quote_html, record)

        if record.zip_url:
            zip_path = await self.download_zip(record.zip_url, tnd)
            if zip_path:
                record.zip_path = str(zip_path)
                record.zip_sha256 = hashlib.sha256(
                    zip_path.read_bytes()
                ).hexdigest()
        record.status = "new"
        logger.info(
            "%s enrichment 成功 %s/%s items=%s",
            cfg.label,
            tnd,
            inq,
            len(record.items),
        )
        return merge_records(base, record)

    async def download_zip(self, zip_url: str, tndsalno: str) -> Optional[Path]:
        url = urljoin(fpg_base_url(), zip_url)
        self.download_dir.mkdir(parents=True, exist_ok=True)
        path = self.download_dir / f"{tndsalno}.ZIP"
        try:
            async with self.session.get(url) as resp:
                if resp.status != 200:
                    logger.warning("ZIP 下載失敗 %s status=%s", url, resp.status)
                    return None
                data = await resp.read()
            if not data.startswith(b"PK"):
                logger.warning("ZIP 內容不像 zip: %s", url)
                return None
            path.write_bytes(data)
            logger.info("ZIP 已存 %s (%s bytes)", path, len(data))
            return path
        except Exception:
            logger.exception("ZIP 下載例外 %s", url)
            return None

    async def fetch_cases(
        self,
        bases: list[CaseRecord],
        *,
        delay_seconds: float = 0.4,
    ) -> list[CaseRecord]:
        records: list[CaseRecord] = []
        for index, base in enumerate(bases, start=1):
            logger.info(
                "擷取案件 %s/%s：%s/%s",
                index,
                len(bases),
                base.tndsalno,
                base.inqcnt,
            )
            records.append(await self.enrich_case(base))
            if delay_seconds:
                await asyncio.sleep(delay_seconds)
        return records
