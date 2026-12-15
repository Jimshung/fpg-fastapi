from app.services.bid_watch import case_message, due_today, ranking_snippets, round_message


def test_ranking_snippets_none():
    assert ranking_snippets("<td>報價明細</td><td>不含稅單價 100</td>") == []


def test_ranking_snippets_found_and_merged():
    html = "<tr><td>目前排名</td><td>第 2 名</td><td>目前最高價</td><td>310,000</td></tr><script>排名</script>"
    out = ranking_snippets(html)
    assert len(out) == 1
    assert "第 2 名" in out[0] and "310,000" in out[0]


def test_due_today_needs_quoted():
    assert due_today({"due": "2026-12-15", "state": "已報價"}, "2026-12-15")
    assert not due_today({"due": "2026-12-15", "state": "已檢視"}, "2026-12-15")
    assert not due_today({"due": "2026-12-16", "state": "已報價"}, "2026-12-15")


def test_case_message():
    case = {
        "id": "02-AAAAAA", "due_time": "17:30:00",
        "quote": {"items": [{"amount": 1000.0}, {"amount": 250.5}, {"amount": None}]},
    }
    text = case_message(case, [], previous_due="17:00:00")
    assert "NT$ 1,250（2 項）" in text
    assert "17:00:00 → 17:30:00" in text
    assert "沒有排名" in text
    assert "沒有已報價" in round_message("16:00", [])
