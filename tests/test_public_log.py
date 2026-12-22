import logging
import subprocess
import sys

import pytest

from app.utils.public_log import Public, PublicLogFormatter

SECRET = "02-UT2897/02"


def _format(msg, *args, exc_info=None):
    record = logging.LogRecord("t", logging.INFO, __file__, 1, msg, args, exc_info)
    return PublicLogFormatter("%(message)s").format(record), record


def test_masks_case_data_but_keeps_counts_and_dates() -> None:
    out, record = _format(
        "擷取 %s/%s：%s 耗時 %.1fs %s 截止 %s", 1, 9, SECRET, 2.5, [SECRET], "2026/12/22 08:01:02"
    )
    assert out == "擷取 1/9：*** 耗時 2.5s *** 截止 2026/12/22 08:01:02"
    assert SECRET in record.getMessage()  # 不影響其他 handler


def test_keeps_range_error_name_and_public_text() -> None:
    out, _ = _format("%s %s %s", "2026/12/08~2026/12/22", "TimeoutError", Public("HTTP 503"))
    assert out == "2026/12/08~2026/12/22 TimeoutError HTTP 503"
    assert _format("%s", "2026-12-22 王小明")[0] == "***"


def test_exception_messages_are_hidden_including_cause() -> None:
    try:
        try:
            raise ValueError(SECRET)
        except ValueError as inner:
            raise RuntimeError(f"寫入失敗 {SECRET}") from inner
    except RuntimeError as exc:
        out, _ = _format("中斷：%s", exc, exc_info=(type(exc), exc, exc.__traceback__))
    assert SECRET not in out
    assert "RuntimeError" in out and "ValueError" in out and "test_public_log.py" in out


@pytest.mark.parametrize("in_actions", [True, False])
def test_setup_logging_masks_only_in_actions(in_actions) -> None:
    code = (
        "import logging; from app.utils.public_log import setup_logging; setup_logging();"
        f"logging.info('案 %s', '{SECRET}'); raise RuntimeError('{SECRET}')"
    )
    env = {"GITHUB_ACTIONS": "true"} if in_actions else {}
    done = subprocess.run(
        [sys.executable, "-c", code], env={**env, "PYTHONIOENCODING": "utf-8"},
        capture_output=True, encoding="utf-8", check=False,
    )
    assert done.returncode == 1
    assert (SECRET in done.stderr) is not in_actions
