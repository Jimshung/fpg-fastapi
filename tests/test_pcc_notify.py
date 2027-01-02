import asyncio

from app.scripts import run_pcc_notify as notify
from app.services.pcc_mail_digest import PccMailCase


def _case(name, deadline="2027-01-07T17:00:00+08:00"):
    return PccMailCase(page_id=name, name=name, deadline=deadline, org_name="某機關")


def test_no_new_cases_still_reports():
    text = notify.build_text([], checked=95, keywords=("廢鐵",), mail_ok=True)
    assert "查 95 件" in text and "沒有新案" in text


def test_keyword_cases_come_first_and_mail_failure_is_shown():
    cases = [_case("舊衣回收", "2027-01-06"), _case("廢鐵一批", "2027-01-14")]
    text = notify.build_text(cases, checked=10, keywords=("廢鐵",), mail_ok=False)
    assert "新案 2 件" in text
    assert text.index("⭐ 01/14 截止") < text.index("・01/06")
    assert "沒有寄成功" in text


def test_long_list_is_cut():
    cases = [_case(f"案{i}") for i in range(20)]
    text = notify.build_text(cases, checked=20, keywords=(), mail_ok=True)
    assert "另有 5 件" in text and len(text) < 4096


def test_run_mails_only_when_there_are_new_cases(monkeypatch, tmp_path):
    sent = []

    async def cases(since):
        return [_case("廢鐵")]

    async def digest(args, folder):
        sent.append(args.source)
        return 0

    monkeypatch.setattr(notify.settings, "PCC_MAIL_START_DATE", "2026-12-01")
    monkeypatch.setattr(notify, "unsent_cases", cases)
    monkeypatch.setattr(notify.mail, "run_mail_digest", digest)
    out = tmp_path / "d.txt"
    args = type("A", (), {"checked": 3, "digest_file": str(out)})
    assert asyncio.run(notify.run(args)) == 0
    assert sent == ["pcc"] and "新案 1 件" in out.read_text()
