"""Cuts the recorded footage into captioned scenes and joins it with the motion cards.

Usage: python scripts/video/assemble.py <take_dir> <cards_dir> <report_png> <out.mp4>
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

TAKE, CARDS, REPORT, OUT = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])
WORK = TAKE / "build"
FPS = 30
# scene -> playback speed (waiting on the model is sped up a little; approvals stay real-time)
SPEED = {"intro": 1.0, "goal": 1.35, "plan": 1.0, "results": 1.0, "approve_batch": 1.0, "approve_reminder": 1.0,
         "customer_phone": 1.0, "balance": 1.25, "refuse": 1.15, "report": 1.2, "weekly": 1.15}


def ff(*args):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


def footage() -> Path:
    """Variable-rate screenshots -> constant 30 fps video, each frame held until the next one."""
    frames = json.loads((TAKE / "frames.json").read_text())
    lst = WORK / "frames.txt"
    lines = []
    for (name, t), (_, t2) in zip(frames, frames[1:] + [(None, frames[-1][1] + 0.1)]):
        lines += [f"file '{TAKE / 'frames' / name}'", f"duration {max(t2 - t, 0.001):.3f}"]
    lines.append(f"file '{TAKE / 'frames' / frames[-1][0]}'")
    lst.write_text("\n".join(lines))
    out = WORK / "footage.mp4"
    ff("-f", "concat", "-safe", "0", "-i", str(lst), "-vf", f"fps={FPS},format=yuv420p",
       "-c:v", "libx264", "-crf", "16", str(out))
    return out


FOOT_W, FOOT_H, FOOT_X, FOOT_Y = 1632, 918, 144, 146  # footage sits under a caption band, nothing overlaps


def captioned(src: Path, start: float, end: float, speed: float, cap: Path, out: Path):
    dur = (end - start) / speed
    ff("-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(src), "-loop", "1", "-i", str(cap),
       "-loop", "1", "-i", str(CARDS / "card_intro" / "0000.png"),
       "-filter_complex",
       f"[0:v]setpts=(PTS-STARTPTS)/{speed},fps={FPS},scale={FOOT_W}:{FOOT_H}:flags=lanczos[v];"
       f"[2:v]fps={FPS}[bg];[bg][v]overlay={FOOT_X}:{FOOT_Y}:shortest=1[b];"
       f"[1:v]format=rgba,fade=in:st=0.15:d=0.35:alpha=1,fade=out:st={max(dur - 0.45, 0.5):.2f}:d=0.35:alpha=1[c];"
       f"[b][c]overlay=0:0,format=yuv420p",
       "-t", f"{dur:.3f}", "-c:v", "libx264", "-crf", "16", "-r", str(FPS), str(out))


def report_shot(out: Path, dur=6.5):
    """The real PDF report on a dark stage, with a slow push-in."""
    n = int(dur * FPS)
    ff("-loop", "1", "-i", str(CARDS / "card_intro" / "0000.png"), "-loop", "1", "-i", str(REPORT),
       "-loop", "1", "-i", str(CARDS / "cap_report_pdf.png"),
       "-filter_complex",
       f"[1:v]scale=-1:860,zoompan=z='1+0.06*on/{n}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={n}:s=608x860:fps={FPS}[p];"
       f"[0:v][p]overlay=(W-w)/2:180[b];[2:v]format=rgba[c];[b][c]overlay=0:0,"
       f"fade=in:st=0:d=0.4,fade=out:st={dur - 0.5}:d=0.5,format=yuv420p",
       "-t", str(dur), "-c:v", "libx264", "-crf", "16", "-r", str(FPS), str(out))


def duration(path: Path) -> float:
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                 str(path)], capture_output=True, text=True).stdout)


def main():
    WORK.mkdir(exist_ok=True)
    src = footage()
    scenes = json.loads((TAKE / "scenes.json").read_text())
    parts = [CARDS / "card_intro.mp4", CARDS / "card_problem.mp4", CARDS / "card_how.mp4"]
    clock = sum(duration(p) for p in parts)  # where the next part starts in the final video
    segments = []  # (footage start, footage end, speed, start in the final video) to place the sounds
    for s, nxt in zip(scenes, scenes[1:]):
        name = s["name"]
        out = WORK / f"seg_{name}.mp4"
        captioned(src, s["t"], nxt["t"], SPEED.get(name, 1.0), CARDS / f"cap_{name}.png", out)
        parts.append(out)
        segments.append((s["t"], nxt["t"], SPEED.get(name, 1.0), clock))
        clock += duration(out)
        if name == "report":
            shot = WORK / "seg_report_pdf.mp4"
            report_shot(shot)
            parts.append(shot)
            clock += duration(shot)
        print("scene", name, flush=True)
    parts += [CARDS / "card_outro.mp4", CARDS / "card_end.mp4"]
    lst = WORK / "parts.txt"
    lst.write_text("\n".join(f"file '{p}'" for p in parts))
    silent = WORK / "silent.mp4"
    ff("-f", "concat", "-safe", "0", "-i", str(lst), "-c:v", "libx264", "-crf", "18", "-preset", "slow",
       "-pix_fmt", "yuv420p", str(silent))
    length = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                   str(silent)], capture_output=True, text=True).stdout)
    music = WORK / "music.wav"
    subprocess.run([sys.executable, str(Path(__file__).with_name("music.py")), str(music), f"{length:.2f}"], check=True)
    events = []
    ev_file = TAKE / "events.json"
    for kind, t in (json.loads(ev_file.read_text()) if ev_file.exists() else []):
        for a, b, speed, at in segments:
            if a <= t < b:
                events.append((kind, at + (t - a) / speed))
                break
    sys.path.insert(0, str(Path(__file__).parent))
    from sfx import render
    sounds = WORK / "sfx.wav"
    render(events, length, str(sounds))
    ff("-i", str(silent), "-i", str(music), "-i", str(sounds), "-map", "0:v", "-c:v", "copy",
       "-filter_complex", "[1:a]volume=0.5[m];[2:a]volume=1.0[k];[m][k]amix=inputs=2:normalize=0:duration=first[a]",
       "-map", "[a]", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(OUT))
    print(f"{len(events)} sound effects placed")
    print("wrote", OUT)


main()
