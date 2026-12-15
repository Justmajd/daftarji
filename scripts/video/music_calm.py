"""Composes an original, royalty-free background track (calm, light beat) so the video needs no licensed music.

Usage: python scripts/video/music.py <out.wav> <seconds>
"""
from __future__ import annotations

import sys
import wave

import numpy as np

SR = 44100
OUT, LENGTH = sys.argv[1], float(sys.argv[2])
BPM = 92
BEAT = 60 / BPM
BAR = 4 * BEAT

# Am - F - C - G  (MIDI notes)
CHORDS = [[57, 60, 64], [53, 57, 60], [48, 55, 60, 64], [55, 59, 62]]
BASS = [45, 41, 48, 43]


def hz(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def env(n, a=0.01, r=0.3):
    t = np.arange(n) / SR
    e = np.minimum(1, t / a) * np.exp(-t / r)
    return e


def tone(m, dur, kind="sine", a=0.01, r=0.4):
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = hz(m)
    if kind == "pad":  # soft detuned saw-ish pad
        w = sum(np.sin(2 * np.pi * f * k * (1 + d) * t) / k for k in (1, 2, 3) for d in (-0.003, 0.003)) / 3
        e = np.minimum(1, t / 0.6) * np.minimum(1, (dur - t) / 0.6).clip(0)
        return w * e
    if kind == "pluck":
        w = np.sin(2 * np.pi * f * t) + 0.3 * np.sin(2 * np.pi * 2 * f * t) + 0.1 * np.sin(2 * np.pi * 3 * f * t)
        return w * env(n, a, r)
    return np.sin(2 * np.pi * f * t) * env(n, a, r)


def kick():
    n = int(0.35 * SR)
    t = np.arange(n) / SR
    f = 50 + 90 * np.exp(-t * 30)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 9)


def hat(rng):
    n = int(0.06 * SR)
    noise = rng.standard_normal(n)
    noise = np.diff(noise, prepend=0)  # crude high-pass
    return noise * np.exp(-np.arange(n) / SR * 60) * 0.25


def place(buf, x, at, gain=1.0):
    i = int(at * SR)
    j = min(len(buf), i + len(x))
    if i < len(buf):
        buf[i:j] += x[: j - i] * gain


def main():
    rng = np.random.default_rng(7)
    n = int((LENGTH + 2) * SR)
    pad, lead, bass, drums = (np.zeros(n) for _ in range(4))
    bars = int(LENGTH / BAR) + 2
    arp = [0, 1, 2, 1, 2, 0, 1, 2]
    for b in range(bars):
        t0 = b * BAR
        ch, root = CHORDS[b % 4], BASS[b % 4]
        for m in ch:
            place(pad, tone(m, BAR + 0.4, "pad"), t0, 0.16)
        place(bass, tone(root - 12 + 12, BAR * 0.9, "sine", 0.02, 1.2), t0, 0.35)
        place(bass, tone(root, BEAT * 1.5, "sine", 0.02, 0.5), t0 + 2.5 * BEAT, 0.2)
        if b >= 1:  # arpeggio enters after the first bar
            for k in range(8):
                place(lead, tone(ch[arp[k] % len(ch)] + 12, BEAT, "pluck", 0.005, 0.28), t0 + k * BEAT / 2, 0.11)
        if b >= 2:  # beat enters after two bars
            for k in range(4):
                place(drums, kick(), t0 + k * BEAT, 0.5 if k in (0, 2) else 0.0)
                place(drums, hat(rng), t0 + k * BEAT + BEAT / 2, 0.6)
            place(drums, hat(rng) * 1.4, t0 + 1 * BEAT, 0.5)
            place(drums, hat(rng) * 1.4, t0 + 3 * BEAT, 0.5)
    mix = pad + lead + bass + drums
    # simple stereo: delay the lead a little on the right
    d = int(0.012 * SR)
    left, right = mix, mix.copy()
    right[d:] = pad[d:] + bass[d:] + drums[d:] + lead[:-d]
    st = np.stack([left, right], 1)[: int(LENGTH * SR)]
    fade = int(3 * SR)
    st[:fade] *= np.linspace(0, 1, fade)[:, None]
    st[-fade:] *= np.linspace(1, 0, fade)[:, None]
    st = st / np.abs(st).max() * 0.85
    with wave.open(OUT, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((st * 32767).astype("<i2").tobytes())
    print("wrote", OUT)


main()
