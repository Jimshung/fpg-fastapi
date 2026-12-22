"""PCC Telegram 速覽：追蹤品項排前面標 ⭐，筆數以字數上限為準。"""
from __future__ import annotations

from app.models.pcc_asset_record import PccAssetRecord
from app.services.bid_pending import keywords_for, pcc_keywords
from app.utils.telegram_digest import DIGEST_CHAR_LIMIT, build_pcc_digest


def _record(n: int, assets: str = "報廢財物一批") -> PccAssetRecord:
    return PccAssetRecord(
        pk=str(70000000 + n),
        case_no=f"CASE-{n:03d}",
        org_name="某某機關",
        assets_name=assets,
        source_url=f"https://web.pcc.gov.tw/prkms/tender/detail?pk={70000000 + n}",
    )


def _digest(records, **kwargs) -> str:
    return build_pcc_digest(
        range_label="x", records=records, ok=len(records), err=0, elapsed_s=1, **kwargs
    )


def test_tracked_items_come_first_with_star() -> None:
    records = [_record(n) for n in range(1, 41)] + [_record(41, "bopp 膜機"), _record(42, "儲槽")]
    text = _digest(records, keywords=("BOPP", "儲槽"))
    assert "1. ⭐ CASE-041" in text
    assert "2. ⭐ CASE-042" in text
    assert "3. CASE-001" in text
    assert text.count("⭐") == 2


def test_lists_more_than_ten_and_counts_the_rest() -> None:
    assert "其餘" not in _digest([_record(n) for n in range(20)])
    text = _digest([_record(n) for n in range(60)])
    shown = text.count("採購網: ")
    assert len(text) <= DIGEST_CHAR_LIMIT
    assert f"…其餘 {60 - shown} 筆" in text
    assert "⭐" not in text


def test_pcc_keywords_add_to_categories() -> None:
    assert pcc_keywords("E", " 空調、銅,鋁 ，白鐵 ") == keywords_for("E") + ("空調", "銅", "鋁", "白鐵")
    assert pcc_keywords("E", "") == keywords_for("E")
