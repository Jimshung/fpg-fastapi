"""買賣合約書 PDF → Notion 案件頁。

案件頁本文有一段「合約文件｜<合約批號>」（標題＋說明＋PDF 區塊）；
頁面的「合約簽章」欄位記錄每份合約已存到哪個狀態，當作去重依據：
台塑已簽章（合約完成）且欄位相同就不再下載；還沒簽完的每次都重做（文件還會變）。
"""
from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path

from app.services.contract_price import contract_price, format_price, pdf_text
from app.services.contract_terms import ContractTerms, format_terms, parse_terms, parse_terms_value
from app.services.fpg_contract_parser import ContractRow
from app.services.notion_zip_contents import block_plain_text

logger = logging.getLogger(__name__)

CONTRACT_PROPERTY = "合約簽章"
PRICE_PROPERTY = "合約金額"
TERMS_PROPERTY = "合約摘要"  # 履約期限與匯款資訊：`批號=起|迄|銀行|帳號|未稅|含稅|幣別`
NO_PRICE = "-v2"  # 讀不到（多品項或版面不同）：記下來，不要每天重抓；舊版解析留下的 "-" 會重讀一次
CONTRACT_HEADING_PREFIX = "合約文件｜"
STUB_CASE_TYPE = "合約存檔"
_DELETE_PAUSE = 0.2

DOC_LABELS = {
    "signed": "簽訂完成合約書（雙方簽章版）",
    "contract": "標售合約書（列印版）",
    "remit": "匯款通知單",
    "safety": "提運安全告知單",
}


def contract_heading(cntrbno: str) -> str:
    return f"{CONTRACT_HEADING_PREFIX}{cntrbno}"


def recorded_state(page: dict) -> dict[str, str]:
    """欄位內容 `批號=台塑簽章時間|文件` 以「；」分隔 → {批號: 狀態}。"""
    prop = (page.get("properties") or {}).get(CONTRACT_PROPERTY) or {}
    text = "".join(t.get("plain_text") or "" for t in prop.get("rich_text") or [])
    out: dict[str, str] = {}
    for part in text.split("；"):
        key, sep, value = part.partition("=")
        if sep and key.strip():
            out[key.strip()] = value.strip()
    return out


def state_text(row: ContractRow, kinds: list[str]) -> str:
    return f"{row.fpg_signed or '未簽完'}|{','.join(kinds)}"


def recorded_prices(page: dict) -> dict[str, str]:
    """欄位內容 `批號=123000 NTD` 以「；」分隔 → {批號: 價格文字（讀不到是 -）}。"""
    prop = (page.get("properties") or {}).get(PRICE_PROPERTY) or {}
    text = "".join(t.get("plain_text") or "" for t in prop.get("rich_text") or [])
    out: dict[str, str] = {}
    for part in text.split("；"):
        key, sep, value = part.partition("=")
        if sep and key.strip():
            out[key.strip()] = value.strip()
    return out


def needs_price(page: dict, row: ContractRow) -> bool:
    """台塑已簽章、而且還沒記過價格（含「讀不到」）的合約才需要補；舊版解析記的 "-" 重讀一次。"""
    return bool(row.fpg_signed) and recorded_prices(page).get(row.cntrbno, "-") == "-"


def merged_price_value(page: dict, row: ContractRow, docs: dict[str, bytes]) -> str:
    prices = recorded_prices(page)
    found = None
    for kind in ("signed", "contract"):
        if docs.get(kind):
            found = contract_price(docs[kind])
            if found:
                break
    prices[row.cntrbno] = format_price(*found) if found else NO_PRICE
    return "；".join(f"{k}={v}" for k, v in sorted(prices.items()))


async def sync_price(notion, page: dict, row: ContractRow, docs: dict[str, bytes]) -> str:
    """只更新「合約金額」欄位（不上傳 PDF）。回傳這份合約記下的價格文字。"""
    value = merged_price_value(page, row, docs)
    await notion.request(
        "PATCH", f"/pages/{page['id']}",
        json_body={"properties": {PRICE_PROPERTY: {"rich_text": [
            {"type": "text", "text": {"content": value[:2000]}}
        ]}}},
    )
    return recorded_prices({"properties": {PRICE_PROPERTY: {"rich_text": [{"plain_text": value}]}}})[row.cntrbno]


def recorded_terms(page: dict) -> dict[str, str]:
    """欄位內容 `批號=起|迄|…` 以「；」分隔 → {批號: 摘要文字（讀不到是 -）}。"""
    prop = (page.get("properties") or {}).get(TERMS_PROPERTY) or {}
    text = "".join(t.get("plain_text") or "" for t in prop.get("rich_text") or [])
    out: dict[str, str] = {}
    for part in text.split("；"):
        key, sep, value = part.partition("=")
        if sep and key.strip():
            out[key.strip()] = value.strip()
    return out


def recorded_terms_parsed(page: dict) -> dict[str, ContractTerms]:
    return {k: t for k, v in recorded_terms(page).items() if (t := parse_terms_value(v))}


def needs_terms(page: dict, row: ContractRow) -> bool:
    """有簽章或已檢視（抓得到文件）、而且還沒記過摘要（含「讀不到」）的合約才需要補。"""
    return bool(row.fpg_signed or row.viewed) and row.cntrbno not in recorded_terms(page)


def merged_terms_value(page: dict, row: ContractRow, docs: dict[str, bytes]) -> str:
    """合約書（優先雙方簽章版）讀履約期限，匯款單讀帳號與金額。"""
    terms = recorded_terms(page)
    contract = next((pdf_text(docs[k]) for k in ("signed", "contract") if docs.get(k)), "")
    remit = pdf_text(docs["remit"]) if docs.get("remit") else ""
    terms[row.cntrbno] = format_terms(parse_terms(contract, remit))
    return "；".join(f"{k}={v}" for k, v in sorted(terms.items()))


def _text_prop(value: str) -> dict:
    return {"rich_text": [{"type": "text", "text": {"content": value[:2000]}}]}


async def sync_extras(notion, page: dict, row: ContractRow, docs: dict[str, bytes]) -> dict[str, str]:
    """已存過 PDF 的舊合約：只補「合約金額」「合約摘要」缺的欄位（不上傳 PDF）。回傳補了哪些欄位的內容。"""
    props: dict = {}
    wrote: dict[str, str] = {}
    if needs_price(page, row):
        wrote[PRICE_PROPERTY] = merged_price_value(page, row, docs)
    if needs_terms(page, row):
        wrote[TERMS_PROPERTY] = merged_terms_value(page, row, docs)
    for name, value in wrote.items():
        props[name] = _text_prop(value)
    if props:
        await notion.request("PATCH", f"/pages/{page['id']}", json_body={"properties": props})
    return wrote


async def sync_terms(notion, page: dict, row: ContractRow, docs: dict[str, bytes]) -> str:
    """只更新「合約摘要」一個欄位（不傳 PDF、不碰其他欄位與本文）。回傳這份合約記下的摘要文字。"""
    value = merged_terms_value(page, row, docs)
    await notion.request("PATCH", f"/pages/{page['id']}", json_body={"properties": {TERMS_PROPERTY: _text_prop(value)}})
    return recorded_terms({"properties": {TERMS_PROPERTY: {"rich_text": [{"plain_text": value}]}}})[row.cntrbno]


def needs_contract(page: dict, row: ContractRow, *, force: bool = False) -> bool:
    if force or not row.fpg_signed:
        return True
    saved = recorded_state(page).get(row.cntrbno, "")
    return saved.split("|", 1)[0] != row.fpg_signed


def merged_state_value(page: dict, row: ContractRow, kinds: list[str]) -> str:
    state = recorded_state(page)
    state[row.cntrbno] = state_text(row, kinds)
    return "；".join(f"{k}={v}" for k, v in sorted(state.items()))


def build_contract_blocks(row: ContractRow, uploads: list[tuple[str, str]]) -> list[dict]:
    def text(content: str) -> list[dict]:
        return [{"type": "text", "text": {"content": content[:2000]}}]

    info = [f"合約編號：{row.cntrbno}", f"通知日：{row.notice_date or '—'}"]
    if row.vendor_signed:
        info.append(f"廠商簽章：{row.vendor_signed}")
    info.append(f"台塑簽章：{row.fpg_signed}" if row.fpg_signed else "台塑簽章：尚未完成")
    blocks: list[dict] = [
        {"object": "block", "type": "heading_2",
         "heading_2": {"rich_text": text(contract_heading(row.cntrbno))}},
        {"object": "block", "type": "paragraph",
         "paragraph": {"rich_text": text("｜".join(info))}},
    ]
    for kind, upload_id in uploads:
        blocks.append({
            "object": "block", "type": "pdf",
            "pdf": {"type": "file_upload", "file_upload": {"id": upload_id},
                    "caption": text(DOC_LABELS.get(kind, kind))},
        })
    return blocks


def contract_section_block_ids(children: list[dict], cntrbno: str) -> list[str]:
    """這份合約的區段：標題起，到下一個標題前為止；不碰其他內容。"""
    start = next(
        (i for i, b in enumerate(children) if block_plain_text(b) == contract_heading(cntrbno)),
        None,
    )
    if start is None:
        return []
    ids = [children[start]["id"]]
    for block in children[start + 1:]:
        if block.get("type") == "heading_2":
            break
        if block.get("id"):
            ids.append(block["id"])
    return ids


async def ensure_page(notion, row: ContractRow) -> dict:
    """找案件頁；沒有就建一張只放合約的空頁（沒有公告日，網站與寄信都不會撈到）。"""
    page = await notion.find_page(row.tndsalno, row.inqcnt)
    if page:
        return page
    return await notion.request(
        "POST", "/pages",
        json_body={
            "parent": {"database_id": notion.database_id},
            "properties": {
                "標售案號": {"title": [{"type": "text", "text": {"content": row.tndsalno}}]},
                "公告次數": {"rich_text": [{"type": "text", "text": {"content": row.inqcnt}}]},
                "案件類型": {"select": {"name": STUB_CASE_TYPE}},
            },
        },
    )


async def sync_contract(notion, page: dict, row: ContractRow, docs: dict[str, bytes]) -> list[str]:
    """上傳 PDF → 換掉舊區段 → 最後才更新欄位（中途失敗下次會重做）。回傳已存的文件種類。"""
    page_id = page["id"]
    uploads: list[tuple[str, str]] = []
    with tempfile.TemporaryDirectory(prefix="fpg_cntr_") as tmp:
        for kind in ("signed", "contract", "remit", "safety"):
            body = docs.get(kind)
            if not body:
                continue
            path = Path(tmp) / f"{row.cntrbno}_{kind}.pdf"
            path.write_bytes(body)
            upload_id = await notion.upload_file(
                path, filename=path.name, content_type="application/pdf"
            )
            uploads.append((kind, upload_id))
    children = await notion._list_block_children(page_id)  # pylint: disable=protected-access
    for block_id in contract_section_block_ids(children, row.cntrbno):
        await notion.request("DELETE", f"/blocks/{block_id}", version=notion.file_upload_version)
        await asyncio.sleep(_DELETE_PAUSE)
    await notion.request(
        "PATCH", f"/blocks/{page_id}/children", version=notion.file_upload_version,
        json_body={"children": build_contract_blocks(row, uploads)},
    )
    kinds = [k for k, _ in uploads]
    await notion.request(
        "PATCH", f"/pages/{page_id}",
        json_body={"properties": {
            CONTRACT_PROPERTY: {"rich_text": [
                {"type": "text", "text": {"content": merged_state_value(page, row, kinds)}}
            ]},
            **({PRICE_PROPERTY: _text_prop(merged_price_value(page, row, docs))} if row.fpg_signed else {}),
            TERMS_PROPERTY: _text_prop(merged_terms_value(page, row, docs)),
        }},
    )
    return kinds
