"""FPG 買賣合約書清單與 PDF 下載。"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta

from app.services.fpg_contract_parser import (
    ContractRow,
    merge_contracts,
    parse_contract_list,
    parse_hidden_fields,
    parse_signed_list,
)
from app.services.fpg_session import FpgSession, _TAIPEI
from app.services.fpg_urls import (
    CONTRACT_PAGE_PATH,
    CONTRACT_PDF_PATH,
    CONTRACT_POST_PATH,
    CONTRACT_SIGNED_PAGE_PATH,
    fpg_url,
)

logger = logging.getLogger(__name__)


class FpgContractMixin(FpgSession):
    """合約書查詢與下載。"""

    # ── 買賣合約書 ─────────────────────────────────────────────
    async def fetch_contracts(self, *, deep: bool = False) -> list[ContractRow]:
        """合約書簽署＋簽訂完成合約書兩份清單（只讀 goList），以合約批號合併。

        「依狀態」查詢只列最近約一年的合約；deep=True 再用「通知日區間」逐段（每段最長六個月）
        往前查七年（台塑網的保存上限），把更早的合約也撈出來。
        """
        signing: list[ContractRow] = []
        signed: list[ContractRow] = []
        for page_path, parser, out in (
            (CONTRACT_PAGE_PATH, parse_contract_list, signing),
            (CONTRACT_SIGNED_PAGE_PATH, parse_signed_list, signed),
        ):
            page = fpg_url(page_path)
            html = await self._get(page)
            from_jsp = re.search(r"FROMJSP\"? value=\"?([A-Z0-9]+)", html)
            links = []
            for blocid, dpid, status in re.findall(
                r"goListWithStatus\(document\.thisform,'([^']*)','([^']*)','([^']*)'\)", html
            ):
                if (blocid, dpid, status) not in links:
                    links.append((blocid, dpid, status))
            if not from_jsp or not links:
                raise RuntimeError("合約書頁面解析不到查詢表單")
            queries = [
                {"srh_kd": "bysts", "srh_blocid": blocid, "srh_dpid": dpid, "srh_sts": status}
                for blocid, dpid, status in links
            ]
            if deep:
                end = datetime.now(_TAIPEI).date()
                floor = end - timedelta(days=365 * 7 - 5)
                while end > floor:
                    start = max(end - timedelta(days=175), floor)
                    queries.append({
                        "srh_kd": "bydate", "srh_blocid": "", "srh_dpid": "", "srh_sts": "",
                        "ntidate1": start.strftime("%Y%m%d"), "ntidate2": end.strftime("%Y%m%d"),
                    })
                    end = start - timedelta(days=1)
            for query in queries:
                await self._get(page)  # 伺服器會沿用上一次的查詢，每次先回首頁
                html = await self._post_form(
                    fpg_url(CONTRACT_POST_PATH),
                    {"FROMJSP": from_jsp.group(1), "BTN": "goList", "srh_cntrno": "", **query},
                    referer=page,
                )
                out.extend(parser(html))
        rows = merge_contracts(signing, signed)
        logger.info("合約書：簽署清單 %s 筆、簽訂完成 %s 筆、合併 %s 筆", len(signing), len(signed), len(rows))
        return rows

    @staticmethod
    def _is_pdf(body: bytes) -> bool:
        return body[:5] == b"%PDF-"

    async def _fetch_pdf_post(self, data: dict) -> bytes | None:
        async with self.session.post(
            fpg_url(CONTRACT_POST_PATH),
            data=data,
            headers={"Referer": fpg_url(CONTRACT_POST_PATH)},
        ) as resp:
            body = await resp.read()
        return body if self._is_pdf(body) else None

    async def download_contract_docs(self, row: ContractRow) -> dict[str, bytes]:
        """回傳 {signed, contract, remit, safety} 中抓得到的 PDF。

        - signed：簽訂完成清單的「下載」（雙方簽章版），GET 即可。
        - contract／remit／safety：詳細頁的列印合約書／匯款通知單／提運安全告知單（goReport 1／3／4）。
          只對「已檢視」的合約開詳細頁（未檢視的一開就會被標成已檢視）；絕不送出「執行簽章」。
        沒有該文件時（例如提運安全告知單常回 HTML）就不放進結果。
        """
        docs: dict[str, bytes] = {}
        if row.pdf_name:
            await self._get(fpg_url(CONTRACT_SIGNED_PAGE_PATH))
            url = fpg_url(
                f"{CONTRACT_PDF_PATH}?fn1={row.blocid}&fn2={row.dpid}&fn3={row.cntrbno}"
                f"&fn4={row.ntidat}&fn5={row.pdf_name}"
            )
            async with self.session.get(url) as resp:
                body = await resp.read()
            if self._is_pdf(body):
                docs["signed"] = body
            else:
                logger.warning("合約 %s 簽訂完成 PDF 下載不到", row.cntrbno)
        if not row.viewed:
            logger.info("合約 %s 尚未檢視，略過詳細頁（避免替你標成已檢視）", row.cntrbno)
            return docs

        page = fpg_url(CONTRACT_PAGE_PATH)
        await self._get(page)
        base = {
            "FROMJSP": "FJ202CNTR01", "BTN": "goList", "srh_kd": "bysts",
            "srh_blocid": row.blocid, "srh_dpid": row.dpid, "srh_sts": "Y", "srh_cntrno": "",
        }
        await self._post_form(fpg_url(CONTRACT_POST_PATH), base, referer=page)
        detail = await self._post_form(
            fpg_url(CONTRACT_POST_PATH),
            {**base, "FROMJSP": "FJ202CNTR02", "BTN": "goDtl", "srh_cntrno": row.cntrno,
             "srh_cntrbno": row.cntrbno, "isFileExists": "true"},
            referer=fpg_url(CONTRACT_POST_PATH),
        )
        fields = parse_hidden_fields(detail)
        if fields.get("cntrbno") != row.cntrbno:
            logger.warning("合約 %s 詳細頁開不起來", row.cntrbno)
            return docs
        for kind, num in (("contract", "1"), ("remit", "3"), ("safety", "4")):
            body = await self._fetch_pdf_post(
                {**fields, "BTN": "goReport", "flnm_num": num, "FROMJSP": "FJ202CNTR02"}
            )
            if body:
                docs[kind] = body
            await asyncio.sleep(0.5)
        return docs
