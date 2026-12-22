"""GitHub Actions 上的 log 遮蔽。

repo 是公開的，Actions 的執行紀錄任何人都能看，不可出現案號、聯絡人、合約、Notion 連結。
在 Actions 上，文字參數預設一律印成 ***，只留筆數、秒數、日期；本機執行照常印完整內容。
新增 log 時請把案件資料放在參數（logger.info("已存 %s", 案號)），不要用 f-string。
"""
from __future__ import annotations

import copy
import logging
import os
import re
import sys
import traceback
from datetime import date

MASK = "***"
_DATE = r"\d{4}[-/]\d{2}[-/]\d{2}( \d{2}:\d{2}:\d{2})?"
_DATE_RANGE = re.compile(rf"{_DATE}(~{_DATE})?")
_ERROR_NAME = re.compile(r"[A-Za-z]+(Error|Exception)")


class Public(str):
    """確定不含案件資料、可以公開的文字（例如 HTTP 狀態、登入診斷）。"""


def is_public_ci() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


def _mask(value):
    if value is None or isinstance(value, (int, float, date, Public)):
        return value
    if isinstance(value, BaseException):
        return type(value).__name__
    if isinstance(value, str) and (
        _DATE_RANGE.fullmatch(value) or _ERROR_NAME.fullmatch(value)
    ):
        return value
    return MASK


def _safe_traceback(exc: BaseException | None) -> str:
    """只留例外類別與程式位置；例外訊息可能帶網址或案件內容。"""
    parts: list[str] = []
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        parts.append(f"{type(exc).__name__}（訊息已遮蔽）")
        parts.extend(
            f"  {frame.filename}:{frame.lineno} {frame.name}"
            for frame in traceback.extract_tb(exc.__traceback__)
        )
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return "\n".join(parts)


class PublicLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        safe = copy.copy(record)
        if isinstance(record.args, dict):
            safe.args = {k: _mask(v) for k, v in record.args.items()}
        elif record.args:
            safe.args = tuple(_mask(v) for v in record.args)
        safe.exc_text = None  # 別的 handler 可能已快取完整 traceback
        return super().format(safe)

    def formatException(self, ei) -> str:
        return _safe_traceback(ei[1])


def _public_excepthook(exc_type, exc, tb) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    print(_safe_traceback(exc), file=sys.stderr)


def setup_logging(fmt: str = "%(asctime)s - %(levelname)s - %(name)s - %(message)s") -> None:
    """取代 logging.basicConfig；在 Actions 上自動遮蔽。"""
    if not is_public_ci():
        logging.basicConfig(level=logging.INFO, format=fmt)
        return
    handler = logging.StreamHandler()
    handler.setFormatter(PublicLogFormatter(fmt))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    sys.excepthook = _public_excepthook
