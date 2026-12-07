"""台塑網 HTML 解析共用的小工具。"""
from __future__ import annotations

import html as htmllib
import re

_TAG_RE = re.compile(r"<[^>]+>")


def cell_text(cell: str) -> str:
    """表格儲存格轉純文字：標籤換成空格、解開 HTML 實體、連續空白併成一個。"""
    text = htmllib.unescape(_TAG_RE.sub(" ", cell)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()
