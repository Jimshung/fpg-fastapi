"""網頁的撥號按鈕：從聯絡人文字找出電話。號碼全是假的；用 node 執行樣板裡的 phones()。"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

TEMPLATE = Path("app/site/index.template.html").read_text(encoding="utf-8")

CASES = [
    # 台塑
    ("王 / 05-1234567", ["tel:051234567"]),
    ("王 / 05-1234567#", ["tel:051234567"]),
    ("王 / 05-1234567-", ["tel:051234567"]),
    ("王 / 051234567#662", ["tel:051234567 分機 662"]),
    ("王 / 02-2123-4567#1231", ["tel:0221234567 分機 1231"]),
    ("王 / 03.1234567", ["tel:031234567"]),
    ("王 / 03-1234567-3", ["tel:031234567 分機 3"]),
    ("王 / 02-21234567-260", ["tel:0221234567 分機 260"]),
    ("王 / 02-21234567轉2702", ["tel:0221234567 分機 2702"]),
    ("王 / 0912345678", ["tel:0912345678"]),
    ("王 / 05-12345678#528", ["tel:0512345678 分機 528"]),  # 原文多一碼，照原文
    # 廠內短號、沒有區碼、碼數不足：不能撥
    ("王 / 435-1234;4", []),
    ("王 / 1234", []),
    ("王 / 6812345", []),
    ("王 / 05-681#5704", []),
    ("", []),
    # 政府變賣
    ("王 / ( 02 ) 21234567 分機 3540", ["tel:0221234567 分機 3540"]),
    ("王 / ( 04 ) 7123456 分機 205", ["tel:047123456 分機 205"]),
    ("王 / ( 049 ) 2123456", ["tel:0492123456"]),
    ("王 / ( 49 ) 2123456 分機 13", ["tel:0492123456 分機 13"]),
    ("王 / ( 836 ) 12345 分機 1512", ["tel:083612345 分機 1512"]),
    ("王 / ( 0912 ) 345678", ["tel:0912345678"]),
    ("王089-123456轉分機224 / ( 089 ) 123456 分機 224", ["tel:089123456 分機 224"]),
    ("王（089）123456＃871829-30", ["tel:089123456 分機 871829"]),
    ("甲(07-1234567)/乙(07-7654321#6737) / ( 07 ) 7654321",
     ["tel:071234567", "tel:077654321 分機 6737"]),
    ("甲061234567/乙067654321 / ( 06 ) 1234567", ["tel:061234567", "tel:067654321"]),
    ("甲(分機1621)、乙(#433) / ( 02 ) 21234567 分機 1513", ["tel:0221234567 分機 1513"]),
    ("王 / 05-1234567 0912345678", ["tel:051234567", "tel:0912345678"]),
]


def run_phones(texts):
    node = shutil.which("node")
    if not node:
        pytest.skip("沒有 node")
    func = re.search(r"^function phones\(text\)\{.*?^\}", TEMPLATE, re.S | re.M).group(0)
    script = f"{func}\nconsole.log(JSON.stringify({json.dumps(texts)}.map(phones)))"
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True, encoding="utf-8")
    return json.loads(out.stdout)


def test_phones_from_contact_text():
    got = run_phones([text for text, _ in CASES])
    assert [(t, [p["href"] + (f' 分機 {p["ext"]}' if p["ext"] else "") for p in g["list"]]) for (t, _), g in zip(CASES, got)] == CASES


def test_phone_labels_and_leftover_text():
    ext, mobile, mixed = run_phones(["( 049 ) 2123456 分機 13", "0912345678", "05-1234567、435-1234"])
    assert ext["list"][0]["label"] == "049-2123456 分機 13" and ext["rest"] == ""
    assert ext["list"][0]["href"] == "tel:0492123456"  # 只撥主號，分機自己按
    assert mobile["list"][0]["label"] == "0912-345-678"
    assert mixed["rest"] == "435-1234"  # 不能撥的短號要留著給人看
