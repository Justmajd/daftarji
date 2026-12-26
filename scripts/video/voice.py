"""Speaks voice_lines.json (one Jordanian line per reel scene) with the ar-JO-TaimNeural voice.

Usage: pip install edge-tts && python scripts/video/voice.py <out_dir>   (one mp3 per line, trimmed)
Put the folder in the take as <take_dir>/voice and phase3_build.py mixes it into the reel.
"""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import edge_tts

LINES = json.loads((Path(__file__).parent / "voice_lines.json").read_text())
OUT = Path(sys.argv[1])
TRIM = "silenceremove=start_periods=1:start_threshold=-50dB,areverse,silenceremove=start_periods=1:start_threshold=-50dB,areverse"


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    raw = [OUT / f"raw{i:02d}.mp3" for i in range(len(LINES))]
    await asyncio.gather(*(edge_tts.Communicate(t, "ar-JO-TaimNeural", rate="-4%").save(str(f))
                           for t, f in zip(LINES.values(), raw)))
    for i, f in enumerate(raw):
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(f), "-af", f"{TRIM},apad=pad_dur=0.15,loudnorm=I=-17:TP=-2:LRA=7",
                        "-ar", "48000", str(OUT / f"{i:02d}.wav")], check=True)
        f.unlink()


asyncio.run(main())
