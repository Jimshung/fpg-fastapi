"""投標日曆 demo：用假資料跑兩次檢查，印出日曆事件與通知。不連網、不需要任何金鑰。

python -m app.scripts.demo_bid_calendar
"""
from __future__ import annotations

from datetime import datetime

from app.services.bid_calendar import TAIPEI, diff_events, quoted_events


def _case(case_id: str, due: str, due_time: str, price: str, qty: str, desc: str) -> dict:
    amount = float(price) * float(qty)
    return {
        "id": case_id, "cnt": "01", "col": "quoted", "due": due, "due_time": due_time,
        "place": "示範廠區", "state_at": "2026-12-04 10:12:00",
        "quote": {"currency": "TWD", "items": [
            {"material": "DEMO", "desc": desc, "price": price, "unit": "KG", "buy_qty": qty, "amount": amount},
        ]},
    }


def main() -> None:
    now = datetime(2026, 12, 7, 9, 0, tzinfo=TAIPEI)
    first = {
        "gen": {"cases": [
            _case("00-DEMO01", "2026-12-15", "17:00:00", "28.5", "12000", "廢鐵（假資料）"),
            _case("00-DEMO02", "2026-12-11", "12:00:00", "210", "800", "廢銅線（假資料）"),
        ]},
        "cmp": {"cases": [_case("00-DEMO03", "2026-12-18", "10:00:00", "6.2", "30000", "廢塑膠（假資料）")]},
    }
    # 第二次檢查：DEMO01 被提早、DEMO03 不見了
    second = {"gen": {"cases": [
        _case("00-DEMO01", "2026-12-09", "12:00:00", "28.5", "12000", "廢鐵（假資料）"),
        first["gen"]["cases"][1],
    ]}}

    calendar: list[dict] = []
    for label, overview in (("第一次檢查", first), ("一小時後", second)):
        current = quoted_events(overview)
        print(f"\n===== {label} =====")
        for change in diff_events(calendar, current, now):
            print(f"[{change.kind}] {change.event['summary']}  截止 {change.event['end']['dateTime'][:16]}")
            if change.message:
                print("  Telegram：\n    " + change.message.replace("\n", "\n    "))
        calendar = current

    print("\n===== 事件內容範例 =====")
    print(calendar[0]["description"])


if __name__ == "__main__":
    main()
