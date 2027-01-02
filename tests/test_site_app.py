"""加到手機主畫面用的標籤、manifest 與圖示。"""
import json
from pathlib import Path

import pytest
from PIL import Image

from app.services.site_app import SITE_DIR, copy_app_files, load_template


@pytest.mark.parametrize("name", ["index.template.html", "gate.template.html"])
def test_both_pages_get_app_tags(name):
    html = load_template(SITE_DIR / name)
    assert "__APP_HEAD__" not in html and "__TOUCH_ICON__" not in html
    # 少了 use-credentials，Cloudflare Access 會把 manifest 導到登入頁
    assert '<link rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials">' in html
    # iPhone 抓圖示不帶登入 cookie，必須內嵌
    assert 'rel="apple-touch-icon" sizes="180x180" href="data:image/png;base64,iVBOR' in html


def test_template_without_placeholder_is_rejected(tmp_path):
    page = tmp_path / "x.html"
    page.write_text("<html></html>", encoding="utf-8")
    with pytest.raises(ValueError):
        load_template(page)


def test_manifest_icons_exist_with_declared_size(tmp_path):
    copy_app_files(tmp_path)
    manifest = json.loads((tmp_path / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone" and manifest["start_url"] == "/"
    for icon in manifest["icons"]:
        with Image.open(tmp_path / Path(icon["src"].lstrip("/"))) as image:
            assert "x".join(map(str, image.size)) == icon["sizes"]
