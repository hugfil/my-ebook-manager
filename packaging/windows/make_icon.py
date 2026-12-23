"""Make packaging/windows/icon.ico, and the icon of the phone page (src/shelfwise/web/icon-192.png),
from the app icon src/shelfwise/web/icon.svg.

Only needed after changing the icon; both are committed. Each size is drawn
from the SVG (sharper than shrinking one big picture). Needs Playwright with
Chromium and Pillow:  pip install playwright pillow && playwright install chromium

    python packaging/windows/make_icon.py
"""

from __future__ import annotations

import io
import os
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
SVG = HERE.parent.parent / "src" / "shelfwise" / "web" / "icon.svg"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def main() -> None:
    svg = SVG.read_text(encoding="utf-8")
    images = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM") or None)
        page = browser.new_page()
        for size in SIZES:
            page.set_viewport_size({"width": size, "height": size})
            page.set_content(f'<html><body style="margin:0;background:transparent">'
                             f'<div style="width:{size}px;height:{size}px">{svg.replace("<svg ", f"<svg width={size} height={size} ", 1)}</div></body></html>')
            png = page.screenshot(omit_background=True, clip={"x": 0, "y": 0, "width": size, "height": size})
            images.append(Image.open(io.BytesIO(png)).convert("RGBA"))
        browser.close()
    big = images[-1]
    big.save(HERE / "icon.ico", format="ICO", sizes=[(s, s) for s in SIZES], append_images=images[:-1])
    big.save(HERE / "icon-256.png")
    big.resize((192, 192), Image.Resampling.LANCZOS).save(SVG.with_name("icon-192.png"), optimize=True)
    print(f"wrote {HERE / 'icon.ico'}")


if __name__ == "__main__":
    main()
