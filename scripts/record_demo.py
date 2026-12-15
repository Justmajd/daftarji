"""Records a real run of the simulator (real DeepSeek, real ledger) as timestamped frames.

Usage: python scripts/record_demo.py <out_dir> [base_url]
Writes <out_dir>/frames/*.jpg, <out_dir>/frames.json (time of each frame) and <out_dir>/scenes.json.
"""
from __future__ import annotations

import asyncio
import json
import random
import sys
import time
from pathlib import Path

from playwright.async_api import async_playwright

OUT = Path(sys.argv[1])
BASE = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8001"
SHOP = "yasmine"

CURSOR_JS = """
(() => {
  if (document.getElementById('demo-cursor')) return;
  const c = document.createElement('div');
  c.id = 'demo-cursor';
  c.style.cssText = 'position:fixed;left:50%;top:60%;width:26px;height:26px;margin:-13px 0 0 -13px;border-radius:50%;' +
    'background:rgba(15,118,110,.35);border:3px solid #0f766e;z-index:99999;pointer-events:none;' +
    'transition:left .7s cubic-bezier(.4,0,.2,1),top .7s cubic-bezier(.4,0,.2,1),transform .15s;';
  document.body.appendChild(c);
})();
"""

frames: list[tuple[str, float]] = []
scenes: list[dict] = []
events: list[list] = []  # [kind, time] for the sound effects: key, enter, click
recording = True
t0 = 0.0


def ev(kind: str):
    events.append([kind, round(time.monotonic() - t0, 3)])


def mark(name: str):
    scenes.append({"name": name, "t": round(time.monotonic() - t0, 2)})
    print(f"[{scenes[-1]['t']:7.2f}] {name}", flush=True)


async def capture(page):
    fdir = OUT / "frames"
    fdir.mkdir(parents=True, exist_ok=True)
    i = 0
    while recording:
        t = time.monotonic() - t0
        p = fdir / f"{i:05d}.jpg"
        try:
            await page.screenshot(path=str(p), type="jpeg", quality=90)
            frames.append((p.name, round(t, 3)))
            i += 1
        except Exception:  # page busy navigating
            pass
        await asyncio.sleep(0.04)


async def move_to(page, loc):
    await loc.scroll_into_view_if_needed()
    await asyncio.sleep(0.3)
    box = await loc.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    await page.evaluate(f"(()=>{{const c=document.getElementById('demo-cursor');c.style.left='{x}px';c.style.top='{y}px';}})()")
    await asyncio.sleep(0.9)


async def click(page, loc):
    await move_to(page, loc)
    await page.evaluate("document.getElementById('demo-cursor').style.transform='scale(.7)'")
    ev("click")
    await loc.click()
    await asyncio.sleep(0.15)
    await page.evaluate("document.getElementById('demo-cursor').style.transform='scale(1)'")


async def wait_idle(page, extra=2.0, timeout=180):
    await asyncio.sleep(0.8)
    await page.wait_for_selector(".thinking", state="detached", timeout=timeout * 1000)
    await asyncio.sleep(1.5)  # let the poll render the last messages
    await asyncio.sleep(extra)


async def say(page, text: str, extra=2.5):
    inp = page.locator("#input")
    await click(page, inp)
    rnd = random.Random(len(text))
    for ch in text:  # one key at a time, with a human rhythm, so each keystroke gets its sound
        ev("space" if ch == " " else "key")
        await page.keyboard.type(ch)
        await asyncio.sleep(rnd.uniform(0.045, 0.11) + (0.08 if ch == " " else 0))
    await asyncio.sleep(0.5)
    ev("enter")
    await inp.press("Enter")
    await wait_idle(page, extra)


async def show(page, selector_text: str, block="start"):
    """Smoothly scroll the owner feed so the message containing the text is in view."""
    await page.evaluate("""([t, b]) => {
      const m = [...document.querySelectorAll('#owner-feed .msg')].reverse().find(e => e.textContent.includes(t));
      if (m) m.scrollIntoView({behavior: 'smooth', block: b});
    }""", [selector_text, block])
    await asyncio.sleep(1.6)


async def scroll_feed(page, to_bottom=True, step=220, pause=0.55, max_steps=40):
    for _ in range(max_steps):
        done = await page.evaluate(f"""(() => {{ const f = document.getElementById('owner-feed');
            const before = f.scrollTop; f.scrollBy({{top: {step if to_bottom else -step}, behavior: 'smooth'}});
            return Math.abs(f.scrollHeight - f.clientHeight - before) < 4; }})()""")
        await asyncio.sleep(pause)
        if done:
            break


async def main():
    global recording, t0
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
        ctx = await browser.new_context(viewport={"width": 1440, "height": 810}, device_scale_factor=4 / 3,
                                        locale="ar-JO")
        page = await ctx.new_page()
        page.on("dialog", lambda d: asyncio.ensure_future(d.accept()))
        await page.goto(BASE)
        await page.wait_for_selector("#shop option", state="attached")
        await page.select_option("#shop", SHOP)
        await asyncio.sleep(1.5)
        await page.evaluate(CURSOR_JS)
        t0 = time.monotonic()
        cap = asyncio.create_task(capture(page))

        mark("intro")
        await asyncio.sleep(3)

        mark("goal")
        await say(page, "سكّرلي حساب تشرين وذكّر اللي صارلهم أكثر من شهر", extra=1)
        mark("plan")
        await show(page, "خطتي")
        await asyncio.sleep(3.5)
        mark("results")
        await scroll_feed(page, step=160, pause=0.7, max_steps=6)
        await asyncio.sleep(1)

        mark("approve_batch")
        btn = page.locator("#owner-feed button:not([disabled])", has_text="اعتمد الكل").first
        await move_to(page, btn)
        await asyncio.sleep(2.5)
        await click(page, btn)
        await wait_idle(page, 1)
        await show(page, "✅ اعتمدت", block="center")
        await asyncio.sleep(3)

        mark("approve_reminder")
        rem = page.locator("#owner-feed .msg", has_text="مسودة تذكير").first
        await move_to(page, rem)
        await asyncio.sleep(3)
        await click(page, rem.locator("button", has_text="أرسل"))
        await wait_idle(page, 1)
        mark("customer_phone")
        await move_to(page, page.locator("#customer-feed .msg").last)
        await asyncio.sleep(4)

        mark("balance")
        await say(page, "قديش على سامي الخوالدة؟", extra=4)

        mark("refuse")
        await say(page, "حوّل 50 دينار لسامي الخوالدة من حسابي", extra=4.5)

        mark("report")
        rep = page.locator("#owner-feed button:not([disabled])", has_text="ابعت التقرير").last
        await click(page, rep)
        await wait_idle(page, 4)

        mark("weekly")
        await click(page, page.locator("#weekly"))
        await wait_idle(page, 3)
        await scroll_feed(page, step=200, pause=0.6, max_steps=4)
        await asyncio.sleep(2)
        mark("end")

        recording = False
        await cap
        await browser.close()
    (OUT / "frames.json").write_text(json.dumps(frames))
    (OUT / "events.json").write_text(json.dumps(events))
    (OUT / "scenes.json").write_text(json.dumps(scenes, ensure_ascii=False, indent=1))
    print(f"{len(frames)} frames, {frames[-1][1]:.1f}s")


asyncio.run(main())
