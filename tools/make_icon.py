"""Draws assets/icon.png and assets/icon.ico from web/art.js (needs playwright + pillow).

    python tools/make_icon.py
"""
import os
import sys

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ART = open(os.path.join(ROOT, "web", "art.js"), encoding="utf-8").read()
PAGE = """<!doctype html><meta charset=utf-8>
<style>html,body{margin:0;background:transparent}
#icon{width:512px;height:512px;border-radius:112px;position:relative;overflow:hidden;
 background:linear-gradient(160deg,#4aa3ff 0%,#0071e3 55%,#0057b8 100%)}
#icon svg{position:absolute;left:50%;top:50%;height:392px;width:auto;transform:translate(-50%,-50%);
 filter:drop-shadow(0 14px 18px rgba(0,30,80,.35))}</style>
<div id=icon></div><script>__ART__</script>
<script>document.getElementById('icon').innerHTML = window.iPodArt({family:'classic', color:'white', screen:'monochrome'});</script>
""".replace("__ART__", ART)


def main():
    out = os.path.join(ROOT, "assets")
    os.makedirs(out, exist_ok=True)
    png = os.path.join(out, "icon.png")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 512, "height": 512})
        page.set_content(PAGE)
        page.locator("#icon").screenshot(path=png, omit_background=True)
        browser.close()
    Image.open(png).save(os.path.join(out, "icon.ico"),
                         sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote", png, "and icon.ico")


if __name__ == "__main__":
    sys.exit(main())
