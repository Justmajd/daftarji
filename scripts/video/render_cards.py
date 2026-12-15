"""Renders the Arabic motion-graphics cards (frame by frame, 30 fps) and the caption overlays.

Usage: python scripts/video/render_cards.py <out_dir>
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlencode

from playwright.async_api import async_playwright

OUT = Path(sys.argv[1])  # add --captions-only to redo just the overlays
HERE = Path(__file__).resolve().parent
PAGE = (HERE / "cards.html").as_uri()
FPS = 30
CARDS = {"intro": 6.0, "problem": 7.0, "how": 7.0, "outro": 7.5, "end": 4.5}
CAPTIONS = json.loads((HERE / "captions.json").read_text(encoding="utf-8"))


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1920, "height": 1080})
        for name, dur in (CARDS.items() if "--captions-only" not in sys.argv else []):
            fdir = OUT / f"card_{name}"
            fdir.mkdir(exist_ok=True)
            await page.goto(f"{PAGE}?scene={name}")
            await page.evaluate("document.fonts.ready")
            n = int(dur * FPS)
            for i in range(n):
                await page.evaluate(f"window.seek({i * 1000 / FPS})")
                await page.screenshot(path=str(fdir / f"{i:04d}.png"))
            fade = dur - 0.5
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-framerate", str(FPS), "-i", str(fdir / "%04d.png"),
                            "-vf", f"fade=in:st=0:d=0.4,fade=out:st={fade}:d=0.5,format=yuv420p",
                            "-c:v", "libx264", "-crf", "16", "-r", str(FPS), str(OUT / f"card_{name}.mp4")], check=True)
            print("card", name, flush=True)
        for key, cap in CAPTIONS.items():
            await page.goto(f"{PAGE}?scene=cap&" + urlencode({"n": cap.get("n", ""), "t": cap["t"], "sub": cap.get("sub", "")}))
            await page.evaluate("document.fonts.ready")
            await page.evaluate("window.seek(5000)")
            await page.screenshot(path=str(OUT / f"cap_{key}.png"), omit_background=True)
            print("caption", key, flush=True)
        await browser.close()


asyncio.run(main())
