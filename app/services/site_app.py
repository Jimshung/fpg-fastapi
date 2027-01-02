"""讓網站能加到手機主畫面：圖示、主題色、manifest（不做網路 I/O）。

網站在 Cloudflare Access 後面，所以：
- manifest 的連結要帶 crossorigin="use-credentials"，否則瀏覽器不帶登入 cookie，只會拿到登入頁。
- iPhone 抓主畫面圖示時不帶登入 cookie，所以圖示直接內嵌在網頁裡（Safari 26 起支援）。
解鎖頁與內層頁都要有這些標籤：解鎖後整頁會被內層頁改寫。
"""
from __future__ import annotations

import base64
import shutil
from pathlib import Path

SITE_DIR = Path(__file__).resolve().parents[1] / "site"
HEAD_PLACEHOLDER = "<!--__APP_HEAD__-->"
PUBLIC_FILES = ("manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png")


def load_template(path: Path) -> str:
    """讀網頁範本並填入共用的主畫面標籤。"""
    text = path.read_text(encoding="utf-8")
    if text.count(HEAD_PLACEHOLDER) != 1:
        raise ValueError(f"{path.name} 缺少主畫面標籤佔位符")
    icon = base64.b64encode((SITE_DIR / "icons/icon-180.png").read_bytes()).decode()
    head = (SITE_DIR / "app_head.html").read_text(encoding="utf-8").strip()
    return text.replace(HEAD_PLACEHOLDER, head.replace("__TOUCH_ICON__", icon))


def copy_app_files(out_dir: Path) -> None:
    for name in PUBLIC_FILES:
        target = out_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SITE_DIR / name, target)
