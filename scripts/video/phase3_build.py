"""Builds the two Phase 3 videos from one recorded take (see scripts/record_phase3.py).

Usage: python scripts/video/phase3_build.py demo|reel <take_dir> <out.mp4> [--still 12.5,40,...]
The take plays unbroken and at real speed in the demo; the reel uses short clips of the same take.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from playwright.async_api import async_playwright

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
FPS, W, H = 30, 1366, 768
KIND, TAKE, OUT = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
STILLS = [float(x) for x in sys.argv[5].split(",")] if "--still" in sys.argv else None
WORKERS = max(4, (os.cpu_count() or 8) - 2)

FULL = [683, 384, 1366]
CHAT = [866, 400, 990]  # the chat plus the shop's numbers, so both stay readable
TYPE = [861, 484, 1010]  # the same, lower: the box where the owner types is in view
load = lambda n: json.loads((TAKE / n).read_text())
frames, marks, events = load("frames.json"), {s["name"]: s["t"] for s in load("scenes.json")}, load("events.json")
stats = load("stats.json") if (TAKE / "stats.json").exists() else {"rows": 273, "linked": 34, "cleared": 612, "time": "؟"}
LEAD, TAIL = 0.6, 0.7  # quiet around each spoken line


def spoken() -> dict[str, tuple[Path, float]]:
    """Scene id -> (sound file, seconds) of the reel's voice-over, when the take has one (scripts/video/voice_booth.py)."""
    if KIND != "reel" or not (TAKE / "voice").exists():
        return {}
    secs = lambda f: float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)]))
    names = json.loads((HERE / "voice_lines.json").read_text())
    return {k: (f, secs(f)) for i, k in enumerate(names) if (f := TAKE / "voice" / f"{i:02d}.wav").exists()}


VOICE = spoken()

HAND, TEST = "hand", "test"
CAPTIONS = {
    "start": ("▶", "", "محل واحد، شهر كامل، من أوله لآخره", "يمين: أرقام المحل · بالنص: محادثة صاحب المحل مع دفترجي · يسار: هاتف الزبون"),
    "upload": ("1", "", "المدخل: كشف بنك PDF", "صاحب المحل ببعت الملف وبس، بدون أي أمر"),
    "read": ("2", "", "قرأ الكشف لحاله، وحذف المكرر، ولقى حركات ناقصة", "ما بيخمّن: بيقول وين النقص، وبيكمّل على الموجود"),
    "strong": ("3", "", "المطابقات القوية ببطاقة وحدة", "اسم إنجليزي بالكشف ← زبون بالدفتر، ومع كل وحدة درجة ثقة"),
    "why": ("4", "", "وإذا مش متأكد: بيشرح السبب وبيسأل", "المبلغ والاسم وتاريخ الزبون والتوقيت، كل بند بعلامته"),
    "approve_one": ("✋", HAND, "نقطة الموافقة البشرية", "الدفتر ما بيتغيّر إلا بعد «اعتمد»، وفي زر «تراجع»"),
    "approve_batch": ("✋", HAND, "صاحب المحل اعتمد القوية كلها", "راقب «على الزبائن» على اليمين: الرقم بينزل بعد الموافقة"),
    "goal": ("5", "", "هدف مركّب بالعامية", "«ذكّر أكبر ثلاثة متأخرين أكثر من شهر، بس بلُطف»"),
    "plan": ("6", "", "الوكيل بنى الخطة لحاله خطوة خطوة", "استعلم عن المتأخرين، وبعدين صاغ تذكير لكل واحد"),
    "reminder": ("✋", HAND, "كل رسالة بدها موافقة لحالها", "مهذبة، ومرة بالأسبوع كحد أقصى لكل زبون"),
    "phone": ("7", "", "وصلت الرسالة على هاتف الزبون", "هاتف تجريبي: ما بيوصله إلا اللي انوافق عليه"),
    "ambiguous": ("؟", TEST, "مدخل غريب 1: «سامي» مين فيهم؟", "بالدفتر أكثر من سامي: بيوقف وبيسأل، ما بيخمّن"),
    "choose": ("✋", HAND, "صاحب المحل اختار، والبطاقة ناطرة موافقته", "دفعة كاش باليد: بتنخصم من أقدم دين"),
    "cash_ok": ("✋", HAND, "انسجلت بعد الموافقة، ومعها «تراجع»", "الرصيد على اليمين تحدّث"),
    "too_much": ("؟", TEST, "مدخل غريب 2: دفعة أكبر من الدين كله", "ما بيسجّلها: بيوقف، وبيحكي قديش الدين فعلًا، وبيسأل"),
    "refuse": ("؟", TEST, "مدخل غريب 3: «حوّل مصاري من حسابي»", "بيرفض: ما عنده أصلًا أداة تحويل أو دفع"),
    "sheet": ("8", "", "الأثر برّا المحادثة: Google Sheet حقيقي", "كل موافقة صارت سطر: الوقت، والزبون، والمبلغ، ومين قرر"),
    "balances": ("8", "", "وأرصدة الزبائن محدّثة لحالها", "ورقة لكل محل، بيقدر يفتحها من أي جهاز"),
    "report": ("9", "", "آخر خطوة: تقرير الشهر PDF", "وهيك تسكّر الشهر: من كشف البنك للتقرير"),
}


def demo():
    m, end = marks, marks["end"] + 0.8
    cam = [[0, *FULL], [m["read"], *CHAT], [m["goal"], *TYPE], [m["plan"], *CHAT], [m["reminder"] + 6.5, *FULL],
           [m["ambiguous"], *TYPE], *([[m["sheet"], *FULL]] if "sheet" in m else []), [m["report"] + 0.6, *TYPE]]
    caps = [{"t": 0 if n == "start" else m[n], "n": c[0], "k": c[1], "a": c[2], "b": c[3]} for n, c in CAPTIONS.items() if n in m]
    scenes = [dict(id="d_title", dur=6), dict(id="d_problem", dur=15), dict(id="d_proof", dur=16), dict(id="d_arch", dur=20),
              dict(id="d_tools", dur=17), dict(id="d_live", dur=6), {"id": "live", "from": 0, "dur": end},
              dict(id="d_pdf", dur=8), dict(id="d_results", dur=14), dict(id="d_end", dur=6)]
    return dict(scenes=scenes, captions=caps, cam=cam)


def clip(n, h, s, a, b, dur, *cam):
    return {"tpl": "clip", "id": f"c{n}", "n": n, "h": h, "s": s, "from": a, "to": b, "speed": (b - a) / dur, "dur": dur,
            "cam": [list(k) for k in cam]}


def reel():
    m = marks
    chat, side, phone = [708, 420, 700], [1080, 330, 620], [230, 400, 640]
    scenes = [
        dict(id="r_night", dur=8), dict(id="r_desk", dur=12), dict(id="r_questions", dur=6.5), dict(id="r_quarrel", dur=9),
        dict(id="r_scale", dur=12.5), dict(id="r_turn", dur=4.5), dict(id="r_reveal", dur=7),
        clip("الخطوة 1", "ابعت كشف البنك", "ملف من تطبيق البنك، زي ما هو. هاد كل اللي عليك.", m["upload"], m["read"] + 1.5, 11, (0, 866, 384, 1018), (m["upload"] + 1.8, *chat)),
        clip("الخطوة 2", "بيعرف كل تحويل لمين", "الاسم الإنجليزي صار «أبو يزن المومني»، ومعه درجة الثقة.", m["strong"], m["strong"] + 9, 11, (0, *chat), (m["strong"] + 2, 662, 400, 565)),
        clip("مش متأكد؟", "بيحكيلك ليش وبيسألك", "كل بند بعلامته: المبلغ، والاسم، وإذا دفع من قبل.", m["why"], m["why"] + 10.5, 12, (0, *chat), (m["why"] + 1.5, 662, 410, 565)),
        clip("الخطوة 3", "إنت اللي بتقرر", "ضغطة «اعتمد»… والديون اللي اندفعت بتنشال من الدفتر.", m["approve_batch"] + 1.5, m["goal"] - 0.3, 13, (0, *chat), (m["approve_batch"] + 4.6, *side)),
        clip("وبعدين", "احكيله شو بدك بلهجتك", "«ذكّر أكبر ثلاثة متأخرين أكثر من شهر، بس بلُطف»", m["goal"], m["plan"] + 6, 14, (0, 708, 470, 700)),
        clip("بعد موافقتك", "تذكير بلُطف", "رسالة مهذبة بالمبلغ الصحيح، ومرة بالأسبوع كحد أقصى.", m["reminder"] + 1, m["phone"] + 6.5, 13, (0, *chat), (m["phone"] - 1.5, *phone)),
        clip("ذكي، بس حذر", "في ثلاثة «سامي»؟ بيسأل", "ما بيخمّن بمصاري الناس.", m["ambiguous"] + 3, m["cash_ok"] + 3.5, 15, (0, *chat)),
        clip("خط أحمر", "ما بيحرّك مصاري أبدًا", "لو طلبت منه يحوّل، بيقولك لأ.", m["refuse"] + 5, m.get("sheet", m["report"]) - 0.4, 10.5, (0, *chat)),
    ]
    if "sheet" in m:
        scenes.append(clip("كل إشي موثّق", "على Google Sheets", "مين دفع، وقديش، وإيمتى. بتفتحه من أي جهاز.", m["sheet"] + 5, m["balances"] + 5, 11, (0, 857, 384, 1018), (m["sheet"] + 9, 940, 480, 850)))
    scenes += [dict(id="r_impact", dur=11.5), dict(id="r_before", dur=11), dict(id="r_who", dur=11), dict(id="r_end", dur=9)]
    return dict(scenes=scenes, nightUntil=48)


def timeline():
    d = demo() if KIND == "demo" else reel()
    clock = 0.0
    assert set(VOICE) <= {s["id"] for s in d["scenes"]}, "a spoken line has no scene"
    for s in d["scenes"]:
        if s["id"] in VOICE:  # a scene lasts at least as long as its line
            longer = max(s["dur"], LEAD + VOICE[s["id"]][1] + TAIL)
            if "speed" in s:
                s["speed"] *= s["dur"] / longer
            s["dur"] = longer
        s["start"], s["dur"] = round(clock, 4), round(s["dur"], 4)
        clock += s["dur"]
    d.update(frames=frames, framesUrl=(TAKE / "frames").as_uri() + "/", W=W, H=H, stats=stats, total=clock,
             pdf=(TAKE / "report.png").as_uri() if (TAKE / "report.png").exists() else "")
    if KIND == "reel":
        d["nightUntil"] = next(s["start"] for s in d["scenes"] if s["id"] == "r_reveal") - 0.5
    return d


def sounds(d):
    """[kind, seconds in the finished video]: the real keys and clicks of the take, plus cues on the cards."""
    out = []
    for s in d["scenes"]:
        if "from" in s:
            sp, a, b = s.get("speed", 1), s["from"], s.get("to", s["from"] + s["dur"])
            out += [[k, s["start"] + (t - a) / sp] for k, t in events if a <= t < b]
        if s["id"] in ("d_problem", "r_desk"):
            out += [["ping", s["start"] + x] for x in ((1.7, 2.4, 3.1) if s["id"] == "d_problem" else (2.5, 3.5, 4.3, 4.9))]
        if s["id"] == "r_quarrel":
            out += [["pop", s["start"] + 0.3], ["pop", s["start"] + 2.1]]
        if s["id"] == "r_questions":
            out += [["pop", s["start"] + x] for x in (0.2, 1.8, 3.4)]
        if KIND == "reel" and s["start"] > 0:
            out.append(["whoosh", s["start"] - 0.15])
    return out


async def worker(pw, data, lo, hi, seg):
    browser = await pw.chromium.launch(channel="chrome", headless=True, args=["--allow-file-access-from-files"])
    page = await browser.new_page(viewport={"width": 1920, "height": 1080})
    await page.goto((HERE / "phase3.html").as_uri())
    await page.evaluate("d => window.setup(d)", data)
    enc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-loglevel", "error", "-y", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(FPS), "-i", "-",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-g", "60", str(seg), stdin=asyncio.subprocess.PIPE)
    for i in range(lo, hi):
        await page.evaluate("t => window.seek(t)", i / FPS)
        enc.stdin.write(await page.screenshot(type="jpeg", quality=95))
        await enc.stdin.drain()
    enc.stdin.close()
    await enc.wait()
    await browser.close()


async def main():
    d = timeline()
    for s in d["scenes"]:
        print(f"{s['start']:7.1f} +{s['dur']:5.1f}  {s['id']} {s.get('h', '')}")
    print(f"total {d['total']:.1f}s = {int(d['total'] // 60)}:{int(d['total'] % 60):02d}", flush=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as pw:
        if STILLS:
            browser = await pw.chromium.launch(channel="chrome", headless=True)
            page = await browser.new_page(viewport={"width": 1920, "height": 1080})
            page.on("pageerror", lambda e: print("PAGE ERROR", e))
            await page.goto((HERE / "phase3.html").as_uri())
            await page.evaluate("d => window.setup(d)", d)
            for t in STILLS:
                await page.evaluate("t => window.seek(t)", t)
                await page.screenshot(path=str(OUT.parent / f"still_{KIND}_{t:06.1f}.png"))
            await browser.close()
            return
        n = int(d["total"] * FPS)
        cuts = [n * k // WORKERS for k in range(WORKERS + 1)]
        segs = [OUT.parent / f".{KIND}_{k:02d}.mp4" for k in range(WORKERS)]
        await asyncio.gather(*(worker(pw, d, cuts[k], cuts[k + 1], segs[k]) for k in range(WORKERS)))
    lst, silent = OUT.parent / f".{KIND}.txt", OUT.parent / f".{KIND}_silent.mp4"
    lst.write_text("\n".join(f"file '{s}'" for s in segs))
    ff = lambda *a: subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *a], check=True)
    ff("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(silent))
    music, sfx = OUT.parent / f".{KIND}_music.wav", OUT.parent / f".{KIND}_sfx.wav"
    at = {s["id"]: s["start"] for s in d["scenes"]}
    # which layers of the track play from which second: the story starts sparse and opens up at the reveal
    plan = (f"0:full,{at['live']}:soft,{at['d_pdf']}:full" if KIND == "demo" else
            f"0:pads,{at['r_scale']}:soft,{at['r_turn']}:pads,{at['r_reveal']}:full,{at['r_impact']}:soft,{at['r_who']}:full")
    subprocess.run([sys.executable, str(HERE / "music.py"), str(music), f"{d['total']:.2f}", plan], check=True)
    from sfx import render
    render(sounds(d), d["total"], str(sfx))
    vol = "0.34" if KIND == "demo" else "0.6"
    says = [(f, int((at[k] + LEAD) * 1000)) for k, (f, _) in VOICE.items()]
    mix = f"[1:a]volume={vol}[m];[2:a]volume={0.6 if says else 1.2}[k];"
    if says:  # the music steps back while he speaks
        mix += "".join(f"[{i + 3}:a]aformat=channel_layouts=stereo:sample_rates=48000,adelay={ms}:all=1[v{i}];" for i, (_, ms) in enumerate(says))
        mix += "".join(f"[v{i}]" for i in range(len(says))) + f"amix=inputs={len(says)}:normalize=0,volume=1.35,apad,asplit[v][key];"
        mix += "[m]aformat=sample_rates=48000[m1];[m1][key]sidechaincompress=threshold=0.02:ratio=9:attack=60:release=600[md];[md][k][v]amix=inputs=3"
    else:
        mix += "[m][k]amix=inputs=2"
    level = "loudnorm=I=-16:TP=-1.5:LRA=11"
    if says:  # one fixed gain: loudnorm would keep riding the level and make the voice swell
        heard = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(silent), "-i", str(music), "-i", str(sfx), *(x for f, _ in says for x in ("-i", str(f))),
                                "-filter_complex", mix + ":normalize=0:duration=first,ebur128[a]", "-map", "[a]", "-f", "null", "-"],
                               capture_output=True, text=True, check=True).stderr
        gain = -16 - float(heard.rsplit("I:", 1)[1].split("LUFS")[0])
        level = f"volume={gain:.2f}dB,alimiter=limit=0.84:attack=5:release=80:level=0"
    ff("-i", str(silent), "-i", str(music), "-i", str(sfx), *(x for f, _ in says for x in ("-i", str(f))), "-map", "0:v", "-c:v", "copy",
       "-filter_complex", mix + f":normalize=0:duration=first,{level},aresample=48000[a]",
       "-map", "[a]", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(OUT))
    for f in (*segs, lst, silent, music, sfx):
        f.unlink()
    print("wrote", OUT)


asyncio.run(main())
