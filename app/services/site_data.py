"""每日標售網頁的資料整理（不做網路 I/O）。

輸出是公開 repo 不可保存的真實案件資料，只會寫進 build 出來的網頁。
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.services.contract_price import parse_price_value
from app.services.mail_digest import parse_items
from app.services.notion_contract_record import recorded_prices, recorded_state, recorded_terms_parsed
from app.services.notion_ledger import carry_history
from app.services.notion_mail_source import prop_text
from app.services.pcc_mail_digest import split_when

TAIPEI = timezone(timedelta(hours=8))
WINDOW_DAYS = 14
PLACEHOLDER = "/*__SITE_DATA__*/null"
HASHES_PLACEHOLDER = "__SCRIPT_HASHES__"

_PLACES = (
    "台北 新北 基隆 桃園 新竹 苗栗 台中 彰化 南投 雲林 嘉義 台南 高雄 屏東 "
    "宜蘭 花蓮 台東 澎湖 金門 連江"
).split()


def extract_area(*texts: str) -> str:
    """從地址文字找縣市；找不到回傳「其他」。臺／台視為相同。"""
    for text in texts:
        normalized = (text or "").replace("臺", "台")
        for place in _PLACES:
            if place in normalized:
                return place
    return "其他"


def file_count(page: dict) -> int:
    return len(((page.get("properties") or {}).get("附件") or {}).get("files") or [])


def _round(page: dict) -> int:
    """公告次數（"01"、"02"…）；沒填或不是數字回傳 0。"""
    text = prop_text(page, "公告次數").strip()
    return int(text) if text.isdigit() else 0


def relisted_ids(records: list[dict]) -> list[str]:
    """重新公告（第 2 次以上）的台塑案號。"""
    return sorted({r["id"] for r in records if r["src"] == "fpg" and r["cnt"] >= 2})


def attach_previous(records: list[dict], pages: list[dict]) -> None:
    """同案號的上一次公告（次數較小者中最大的那次）放進 record["prev"]。"""
    rounds: dict[str, dict[int, dict]] = {}
    for page in pages:
        cnt = _round(page)
        if cnt:
            rounds.setdefault(prop_text(page, "標售案號").upper(), {})[cnt] = {
                "cnt": cnt,
                "ann": prop_text(page, "公告日")[:10],
                "due": prop_text(page, "報價截止日")[:10],
            }
    for r in records:
        if r["src"] != "fpg" or r["cnt"] < 2:
            continue
        older = {n: v for n, v in rounds.get(r["id"].upper(), {}).items() if n < r["cnt"]}
        if older:
            r["prev"] = older[max(older)]


def fpg_record(page: dict) -> dict:
    location = prop_text(page, "提貨地點")
    company = prop_text(page, "委託公司")
    return {
        "src": "fpg",
        "pid": page.get("id", ""),
        "id": prop_text(page, "標售案號"),
        "cnt": _round(page),
        "ann": prop_text(page, "公告日")[:10],
        "due": prop_text(page, "報價截止日")[:10],
        "type": prop_text(page, "案件類型"),
        "org": company,
        # 台塑地點多半只寫廠名，抓不到縣市；篩選改用委託公司
        "group": company or "未列",
        "place": location,
        "pickup": prop_text(page, "提貨期限"),
        "contact": prop_text(page, "廠區聯絡人"),
        "items": [list(i) for i in parse_items(prop_text(page, "品名規格/標售數量"))],
        "quality": prop_text(page, "品質說明"),
        "notes": prop_text(page, "廠商配合事項"),
        "files": file_count(page),
        "url": page.get("url", ""),
    }


QUAL_LIMIT = 400


def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def pcc_record(page: dict) -> dict:
    props = page.get("properties") or {}
    extra = prop_text(page, "附加說明")
    # 底價只有數字沒有單位；附加說明明寫單價報價＋每公斤時才補單位
    unit = "每公斤" if ("單價" in extra and "每公斤" in extra) else ""
    place = prop_text(page, "變賣標的所在地")
    org = prop_text(page, "機關名稱")
    due, due_time = split_when(prop_text(page, "截止投標"))
    open_day, open_time = split_when(prop_text(page, "開標時間"))
    return {
        "src": "pcc",
        "id": prop_text(page, "標案案號"),
        "name": prop_text(page, "財物名稱") or prop_text(page, "標案案號"),
        "ann": prop_text(page, "公告日期")[:10],
        "due": due,
        "dueTime": due_time,
        "open": f"{open_day} {open_time}".strip(),
        "price": prop_text(page, "底價金額"),
        "priceUnit": unit,
        "openPlace": prop_text(page, "開標地點"),
        "qual": _clip(prop_text(page, "投標資格摘要"), QUAL_LIMIT),
        "org": org,
        "group": extract_area(place, org),
        "place": place,
        "contact": prop_text(page, "聯絡人"),
        "url": page.get("url", ""),
        "source": (props.get("來源 URL") or {}).get("url") or "",
    }


def _pick(rows: list[dict], keys: tuple[str, ...]) -> list[dict]:
    return [{f: r[f] for f in keys if f in r} for r in rows]


def overview_payload(raw: dict, now: datetime) -> dict:
    """標案／競標管理、歷史報價、得標通知。不帶供應商代號，只留網頁要顯示的欄位。"""
    sup_keys = ("name", "unviewed", "viewed", "quoted")
    case_keys = ("id", "cnt", "ann", "due", "due_time", "place", "state", "state_at", "active", "sup", "col", "quote")
    out: dict = {}
    for key in ("gen", "cmp"):
        if key in raw:
            out[key] = {
                "suppliers": _pick(raw[key]["suppliers"], sup_keys),
                "cases": _pick(raw[key]["cases"], case_keys),
            }
    if hist := raw.get("history"):
        out["history"] = {
            "from": hist["from"],
            "to": hist["to"],
            "quoted": _pick(hist["quoted"], ("id", "cnt", "ann", "due", "due_time", "place", "state_at", "active", "quote", "contract", "past")),
            "missed": _pick(hist["missed"], ("id", "cnt", "ann", "due", "due_time", "place", "viewed", "active")),
            "missedByMonth": hist["missedByMonth"],
        }
    if "wins" in raw:
        out["wins"] = _pick(raw["wins"], ("ch", "id", "cnt", "date", "seen", "seen_at"))
    out["at"] = now.astimezone(TAIPEI).isoformat("T", "minutes")
    return out


def merge_contract_wins(wins: list[dict], contracts: list) -> list[dict]:
    """得標通知漏掉的得標，用買賣合約書補上（有合約就代表得標；同案號已有通知就不重複）。

    台塑網有些案子（例如多次詢價）合約已產生，得標通知清單卻沒有。合約沒有標案／競標之分，一律算標案管理。
    """
    out = list(wins)
    have = {w["id"].upper() for w in out}
    for c in contracts:
        key = c.tndsalno.upper()
        if key in have or not c.notice_date:
            continue
        have.add(key)
        out.append({"ch": "gen", "id": c.tndsalno, "cnt": c.inqcnt, "date": c.notice_date, "seen": c.viewed, "seen_at": ""})
    return out


def contract_prices(pages: list[dict]) -> dict[tuple[str, str], dict]:
    """Notion「合約金額」欄位 → {(案號大寫, 次數): {"price", "cur"}}。

    批號長得像 `99-UTAAAA-04-00`（公司-案號-次數-批次）。同一案同一次有多個批次時單價無法合併，略過。
    """
    found: dict[tuple[str, str], list[tuple[float, str]]] = {}
    for page in pages:
        for batch, text in recorded_prices(page).items():
            price = parse_price_value(text)
            parts = batch.split("-")
            if not price or len(parts) < 4:
                continue
            key = ("-".join(parts[:2]).upper(), parts[2])
            found.setdefault(key, []).append(price)
    return {k: {"price": v[0][0], "cur": v[0][1]} for k, v in found.items() if len(v) == 1}


def contract_items(pages: list[dict]) -> list[dict]:
    """Notion「合約摘要」「合約簽章」欄位 → 合約管理頁的清單（一個合約批號一筆）。

    批號 `XJ-US0180-01-00`＝公司-案號-次數-批次；履約期限＝合約書的合約期限迄日。
    不帶 Notion 頁面 id；PDF 只給 Notion 連結。
    """
    out: list[dict] = []
    for page in pages:
        state = recorded_state(page)
        prices = recorded_prices(page)
        items = [list(i) for i in parse_items(prop_text(page, "品名規格/標售數量"))]
        for batch, terms in recorded_terms_parsed(page).items():
            signed = state.get(batch, "").split("|", 1)[0]
            price = parse_price_value(prices.get(batch, ""))
            out.append({
                "id": batch,
                "case": prop_text(page, "標售案號"),
                "name": items[0][0] if items else "",
                "more": max(len(items) - 1, 0),
                "org": prop_text(page, "委託公司"),
                "place": prop_text(page, "提貨地點"),
                "start": terms.start,
                "end": terms.end,
                "signed": "" if signed in ("", "未簽完") else signed[:10],
                "bank": terms.bank,
                "acct": terms.account,
                "amt": terms.amount,
                "tot": terms.total,
                "cur": terms.currency or "NTD",
                "unit": {"price": price[0], "cur": price[1]} if price else None,
                "url": page.get("url", ""),
            })
    out.sort(key=lambda c: (c["end"] or "9999", c["id"]))
    return out


def attach_contract_prices(history: dict, prices: dict[tuple[str, str], dict]) -> None:
    for q in history.get("quoted") or []:
        hit = prices.get((q["id"].upper(), q.get("cnt", "")))
        if hit:
            q["contract"] = hit


def merge_missed(stored: dict, live: dict, start_month: str) -> dict:
    """每月「看過沒報價」統計：台塑網現有的六個月優先；視窗起點那個月只有一部分在窗內，取較大值。"""
    out = {m: list(v) for m, v in (stored or {}).items()}
    for month, value in (live or {}).items():
        if month in out and month <= start_month:
            out[month] = [max(a, b) for a, b in zip(out[month], value)]
        else:
            out[month] = list(value)
    return dict(sorted(out.items()))


def merge_ledger(raw: dict, entries: list[dict], stats: dict, today: str) -> dict:
    """把 Notion 累積的歷史報價併進這次抓到的資料（同案號＋次數以台塑網現有的為準）。

    台塑網取得失敗（raw 沒有 history）時也能只靠累積資料顯示。
    """
    hist = dict(raw.get("history") or {"from": today, "to": today, "quoted": [], "missed": [], "missedByMonth": {}})
    live_keys = {(q["id"].upper(), q["cnt"]) for q in hist["quoted"]}
    saved = {(e["id"].upper(), e.get("cnt", "")): e for e in entries}
    # 台塑網現有的為準，但改價紀錄只有 Notion 有；Notion 還沒更新時，舊價在這裡就先接上
    live = [
        carry_history(dict(q), saved[(q["id"].upper(), q["cnt"])])
        if (q["id"].upper(), q["cnt"]) in saved else q
        for q in hist["quoted"]
    ]
    old = [
        {k: v for k, v in e.items() if k not in ("win", "wch", "trunc")}
        for e in entries
        if (e["id"].upper(), e.get("cnt", "")) not in live_keys
    ]
    quoted = live + old
    live_from = hist["from"]
    hist["quoted"] = quoted
    dues = [q["due"] for q in quoted if q.get("due")]
    hist["from"] = min([live_from, *dues]) if dues else live_from
    hist["missedByMonth"] = merge_missed(stats.get("missedByMonth", {}), hist.get("missedByMonth", {}), live_from[:7])
    merged = {**raw, "history": hist}
    wins = list(raw.get("wins") or [])
    have = {w["id"].upper() for w in wins}
    for e in entries:
        if e.get("win") and e["id"].upper() not in have:
            wins.append({"ch": e.get("wch", "gen"), "id": e["id"], "cnt": e.get("cnt", ""),
                         "date": e["win"], "seen": True, "seen_at": ""})
            have.add(e["id"].upper())
    if wins or "wins" in raw:
        merged["wins"] = wins
    return merged


def window_start(today: datetime, days: int = WINDOW_DAYS) -> str:
    return (today.date() - timedelta(days=days - 1)).isoformat()


def build_payload(
    fpg_pages: list[dict], pcc_pages: list[dict], now: datetime
) -> dict:
    now = now.astimezone(TAIPEI)
    records = [fpg_record(p) for p in fpg_pages] + [pcc_record(p) for p in pcc_pages]
    records = [r for r in records if r["id"] and r["ann"]]
    records.sort(key=lambda r: (r["ann"], r["due"], r["id"]))
    return {
        "generatedAt": now.isoformat("T", "minutes"),
        "windowDays": WINDOW_DAYS,
        "cases": records,
    }


def render_site(template: str, payload: dict) -> str:
    if template.count(PLACEHOLDER) != 1:
        raise ValueError("網頁範本缺少資料佔位符")
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # 避免資料裡的 </script> 或 HTML 註解提早結束區塊
    for raw, safe in (("<", "\\u003c"), (" ", "\\u2028"), (" ", "\\u2029")):
        data = data.replace(raw, safe)
    return template.replace(PLACEHOLDER, data)


def script_hash(page_html: str) -> str:
    """頁面唯一一段 script 的 CSP 雜湊；沒有 script 回傳空字串。

    資料也在 script 裡，所以每次建置都要用最後輸出的內容重算。
    數量或寫法不符就報錯：寧可這次不更新，也不要發布一個被瀏覽器擋住的空白頁。
    """
    bodies = re.findall(r"<script>(.*?)</script>", page_html, re.S)
    if len(bodies) != len(re.findall(r"<script\b", page_html, re.I)) or len(bodies) > 1:
        raise ValueError("每頁只能有一段不帶屬性的 <script>")
    if not bodies:
        return ""
    digest = hashlib.sha256(bodies[0].encode("utf-8")).digest()
    return f"'sha256-{base64.b64encode(digest).decode()}'"


def write_site(out_dir: Path, page_html: str, inner_html: str = "") -> Path:
    """inner_html：加密前的內層頁。解鎖後它沿用同一份安全標頭，script 也要列入允許。"""
    hashes = " ".join(filter(None, map(script_hash, (page_html, inner_html)))) or "'none'"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "index.html"
    target.write_text(page_html, encoding="utf-8")
    # 不讓搜尋引擎收錄
    headers = Path(__file__).resolve().parents[1] / "site" / "_headers"
    text = headers.read_text(encoding="utf-8")
    if text.count(HASHES_PLACEHOLDER) != 1:
        raise ValueError("安全標頭範本缺少 script 雜湊佔位符")
    (out_dir / "_headers").write_text(text.replace(HASHES_PLACEHOLDER, hashes), encoding="utf-8")
    (out_dir / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    return target
