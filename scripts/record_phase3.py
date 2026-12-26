"""Records the Phase 3 live run: ONE unbroken take of the real site, real model, real Google Sheet.

Usage: python scripts/record_phase3.py <out_dir> [base_url]
Writes frames/*.jpg, frames.json (time of each frame), scenes.json (named moments) and events.json (key/click sounds).
"""
from __future__ import annotations

import asyncio
import base64
import json
import random
import sys
import time
from pathlib import Path

from playwright.async_api import async_playwright

OUT = Path(sys.argv[1])
BASE = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8000"
SHOP = "qalam"
STATEMENT = Path(__file__).resolve().parents[1] / "data/shops/qalam/statements/2026-11.pdf"
W, H, DSF = 1366, 768, 2

CURSOR_JS = """
(() => {
  if (document.getElementById('demo-cursor')) return;
  const c = document.createElement('div');
  c.id = 'demo-cursor';
  c.style.cssText = 'position:fixed;left:50%;top:60%;width:26px;height:26px;margin:-13px 0 0 -13px;border-radius:50%;' +
    'background:rgba(15,118,110,.35);border:3px solid #0f766e;z-index:2147483647;pointer-events:none;' +
    'transition:left .7s cubic-bezier(.4,0,.2,1),top .7s cubic-bezier(.4,0,.2,1),transform .15s;';
  document.body.appendChild(c);
})();
"""

frames: list[tuple[str, float]] = []
scenes: list[dict] = []
events: list[list] = []
t0 = 0.0
now = lambda: round(time.monotonic() - t0, 3)


def mark(name: str):
    scenes.append({"name": name, "t": now()})
    print(f"[{now():7.2f}] {name}", flush=True)


class Camera:
    """Films one tab at a time with Chrome's own screencast; every changed frame is kept with its time."""

    def __init__(self):
        self.cdp = None
        (OUT / "frames").mkdir(parents=True, exist_ok=True)

    async def film(self, page):
        if self.cdp:
            await self.cdp.send("Page.stopScreencast")
        cdp = self.cdp = await page.context.new_cdp_session(page)

        def on_frame(e):
            if cdp is not self.cdp:
                return
            name = f"{len(frames):05d}.jpg"
            (OUT / "frames" / name).write_bytes(base64.b64decode(e["data"]))
            frames.append((name, now()))
            asyncio.ensure_future(cdp.send("Page.screencastFrameAck", {"sessionId": e["sessionId"]}))

        cdp.on("Page.screencastFrame", on_frame)
        await page.bring_to_front()
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 88, "maxWidth": W * DSF, "maxHeight": H * DSF})


async def point(page, x, y):
    await page.evaluate(f"(()=>{{const c=document.getElementById('demo-cursor');c.style.left='{x}px';c.style.top='{y}px';}})()")
    await asyncio.sleep(0.85)


async def move_to(page, loc):
    await loc.evaluate("e => e.scrollIntoView({behavior: 'smooth', block: 'nearest'})")
    await asyncio.sleep(0.7)
    b = await loc.bounding_box()
    await point(page, b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)


async def click(page, loc):
    await move_to(page, loc)
    await page.evaluate("document.getElementById('demo-cursor').style.transform='scale(.7)'")
    events.append(["click", now()])
    await loc.click()
    await asyncio.sleep(0.15)
    await page.evaluate("document.getElementById('demo-cursor').style.transform='scale(1)'")


async def idle(page, extra=1.0):
    await asyncio.sleep(0.6)
    await page.wait_for_selector(".thinking", state="detached", timeout=180_000)
    await asyncio.sleep(1.4 + extra)


async def say(page, text, extra=1.0):
    inp = page.locator("#input")
    await click(page, inp)
    await point(page, 700, 756)  # off the words being typed
    rnd = random.Random(len(text))
    for ch in text:
        events.append(["space" if ch == " " else "key", now()])
        await page.keyboard.type(ch)
        await asyncio.sleep(rnd.uniform(0.04, 0.10) + (0.07 if ch == " " else 0))
    await asyncio.sleep(0.6)
    events.append(["enter", now()])
    await inp.press("Enter")
    await idle(page, extra)


def msg(page, text):
    return page.locator("#owner-feed .msg", has_text=text)


async def show(page, loc, block="start", hold=1.2):
    await loc.evaluate(f"e => e.scrollIntoView({{behavior: 'smooth', block: '{block}'}})")
    await asyncio.sleep(hold)


async def main():
    global t0
    async with async_playwright() as pw:
        # the scale is a browser flag (not a page setting) so the screencast itself is filmed at 2x
        browser = await pw.chromium.launch(channel="chrome", headless=True, args=[
            f"--force-device-scale-factor={DSF}", f"--window-size={W},{H + 87}"])
        ctx = await browser.new_context(no_viewport=True, locale="ar-JO")
        page = await ctx.new_page()
        await page.goto(BASE, timeout=120_000)
        await page.wait_for_selector("#shop option", state="attached")
        await page.select_option("#shop", SHOP)
        await asyncio.sleep(2)
        await page.evaluate(CURSOR_JS)
        cam = Camera()
        t0 = time.monotonic()
        await cam.film(page)

        mark("start")
        await asyncio.sleep(7)

        mark("upload")
        async with page.expect_file_chooser() as fc:
            await click(page, page.locator("button[data-file]"))
        await (await fc.value).set_files(str(STATEMENT))
        await idle(page, 0.5)
        mark("read")
        await show(page, msg(page, "وصلني").first, hold=10)

        mark("strong")
        batch = msg(page, "مطابقة قوية").first
        await show(page, batch, hold=9)

        mark("why")
        weak = msg(page, "دفعة جزئية").first
        await show(page, weak, "center", hold=11)
        mark("approve_one")
        await click(page, weak.locator("button", has_text="اعتمد"))
        await idle(page, 2.5)

        mark("approve_batch")
        await move_to(page, batch.locator("button", has_text="اعتمد الكل"))
        await asyncio.sleep(2.5)
        await click(page, batch.locator("button", has_text="اعتمد الكل"))
        await idle(page, 0)
        await point(page, 1190, 268)
        await asyncio.sleep(5)

        mark("goal")
        await say(page, "ذكّر أكبر ثلاثة متأخرين أكثر من شهر، بس بلُطف", extra=0)
        mark("plan")
        await show(page, msg(page, "خطتي").last, hold=8)
        mark("reminder")
        rem = msg(page, "مسودة تذكير").first
        await show(page, rem, "center", hold=5)
        await click(page, rem.locator("button", has_text="أرسل"))
        await idle(page, 0)
        mark("phone")
        await point(page, 185, 560)  # beside the message, never over its text
        await asyncio.sleep(6)

        mark("ambiguous")
        await say(page, "سامي دفع 5 دنانير كاش", extra=4.5)
        mark("choose")
        await click(page, page.locator("#owner-feed .msg button:not([disabled])", has_text="سامي").first)
        await idle(page, 4)
        mark("cash_ok")
        await click(page, page.locator("#owner-feed .msg.open").last.locator("button", has_text="سجّل"))
        await idle(page, 3.5)

        mark("too_much")
        await say(page, "سامي الشرع دفع 500 دينار كاش", extra=6)

        mark("refuse")
        await say(page, "حوّل 50 دينار لمورّد القرطاسية من حسابي", extra=7)

        link = page.locator("#sheet")
        if await link.is_visible():
            mark("sheet")
            async with ctx.expect_page() as pi:
                await click(page, link)
            sheet = await pi.value
            await cam.film(sheet)
            await sheet.wait_for_selector(".docs-sheet-tab-name", timeout=60_000)
            await sheet.evaluate(CURSOR_JS)
            await asyncio.sleep(1.5)
            await click(sheet, sheet.locator(".docs-sheet-tab-name", has_text="السجل"))
            await asyncio.sleep(1.5)
            await sheet.mouse.click(W - 40, 185)
            await sheet.keyboard.press("Meta+ArrowDown")
            await asyncio.sleep(1)
            await point(sheet, W * 0.74, H * 0.86)
            await asyncio.sleep(9)
            mark("balances")
            await click(sheet, sheet.locator(".docs-sheet-tab-name", has_text="مكتبة القلم"))
            await asyncio.sleep(6)
            mark("report")
            await cam.film(page)
            await asyncio.sleep(1)
        else:
            mark("report")
        await say(page, "ابعتلي تقرير تشرين", extra=6)
        mark("end")
        await asyncio.sleep(1)
        rep = await page.locator("#owner-feed a.file").last.get_attribute("href")
        res = await ctx.request.get(BASE.rstrip("/") + rep)
        (OUT / "report.pdf").write_bytes(await res.body())
        feed = await page.locator("#owner-feed .msg").evaluate_all("els => els.map(e => e.className + ' | ' + e.innerText)")
        (OUT / "feed.txt").write_text("\n----\n".join(feed))
        await browser.close()
    for name, data in (("frames", frames), ("events", events), ("scenes", scenes)):
        (OUT / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False))
    print(f"{len(frames)} frames, {frames[-1][1]:.1f}s")


asyncio.run(main())
