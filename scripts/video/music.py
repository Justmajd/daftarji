"""Composes an original, royalty-free background track: bright and upbeat (marimba melody, warm bass,
soft claps, a pad that breathes with the beat). The earlier calm track is in music_calm.py.

Usage: python scripts/video/music.py <out.wav> <seconds>
"""
from __future__ import annotations

import sys
import wave

import numpy as np

SR = 44100
OUT, LENGTH = sys.argv[1], float(sys.argv[2])
BPM = 108
BEAT = 60 / BPM
BAR = 4 * BEAT
rng = np.random.default_rng(3)

# D major: D - A - Bm - G   (I - V - vi - IV)
CHORDS = [[62, 66, 69], [61, 64, 69], [59, 62, 66], [59, 62, 67]]
ROOTS = [38, 45, 47, 43]
# a 2-bar marimba hook per chord pair (8th notes, None = rest), notes from D major
HOOK_A = [74, None, 78, 76, None, 74, 71, None, 73, None, 76, None, 74, 73, 69, None]
HOOK_B = [71, None, 74, 73, None, 71, 69, None, 67, None, 71, 69, None, 67, 66, None]


def hz(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def marimba(m, dur=0.5):
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = hz(m)
    # wooden bar: fundamental + the 4x overtone that decays fast
    w = np.sin(2 * np.pi * f * t) * np.exp(-t * 7) + 0.35 * np.sin(2 * np.pi * 4 * f * t) * np.exp(-t * 30)
    return w * np.minimum(1, t / 0.002)


def pad(m, dur):
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = hz(m)
    w = sum(np.sin(2 * np.pi * f * (1 + d) * t + p) for d, p in ((-0.004, 0), (0.004, 1.3), (0, 2.1))) / 3
    w += 0.25 * np.sin(2 * np.pi * 2 * f * t)
    return w * np.minimum(1, t / 0.3) * np.minimum(1, np.maximum(0, dur - t) / 0.3)


def bass(m, dur):
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = hz(m)
    w = np.sin(2 * np.pi * f * t) + 0.3 * np.sin(2 * np.pi * 2 * f * t)
    return np.tanh(1.5 * w) * np.minimum(1, t / 0.005) * np.exp(-t * 2.5)


def kick():
    n = int(0.3 * SR)
    t = np.arange(n) / SR
    f = 48 + 110 * np.exp(-t * 35)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 10)


def clap():
    n = int(0.18 * SR)
    t = np.arange(n) / SR
    noise = rng.standard_normal(n)
    # a few quick bursts, like hands, then a soft tail
    env = sum(np.exp(-np.maximum(0, t - d) * 180) * (t >= d) for d in (0, 0.008, 0.016)) * 0.5 + np.exp(-t * 22) * 0.6
    band = np.convolve(noise, np.ones(6) / 6, "same") - np.convolve(noise, np.ones(40) / 40, "same")
    return band * env


def shaker():
    n = int(0.05 * SR)
    noise = rng.standard_normal(n)
    hi = noise - np.convolve(noise, np.ones(8) / 8, "same")
    return hi * np.exp(-np.arange(n) / SR * 70)


def place(buf, x, at, gain=1.0):
    i = int(at * SR)
    j = min(len(buf), i + len(x))
    if 0 <= i < len(buf):
        buf[i:j] += x[: j - i] * gain


def layer_gains(n):
    """Optional 3rd argument "0:pads,41:soft,60:full": which layers play from which second (0.8 s crossfades)."""
    levels = {"pads": (1, .8, 0, 0), "soft": (1, .7, .7, .3), "full": (1, 1, 1, 1)}
    if len(sys.argv) < 4:
        return [1.0] * 4
    plan = sorted((float(a), levels[b]) for a, b in (x.split(":") for x in sys.argv[3].split(",")))
    t = np.arange(n) / SR
    out = []
    for k in range(4):
        xs, ys = [0.0], [plan[0][1][k]]
        for (at, lv), (_, before) in zip(plan[1:], plan):
            xs += [at - 0.4, at + 0.4]
            ys += [before[k], lv[k]]
        out.append(np.interp(t, xs, ys))
    return out


def main():
    n = int((LENGTH + 2) * SR)
    pads, lead, low, drums = (np.zeros(n) for _ in range(4))
    bars = int(LENGTH / BAR) + 2
    for b in range(bars):
        t0 = b * BAR
        ch, root = CHORDS[b % 4], ROOTS[b % 4]
        for m in ch:
            place(pads, pad(m, BAR + 0.3), t0, 0.12)
        # bass: root on 1, octave pop on the "and" of 2, root on 4
        for at, m, d in ((0, root, 1.2), (1.5, root + 12, 0.4), (3, root, 0.8)):
            place(low, bass(m, d * BEAT), t0 + at * BEAT, 0.4)
        if b >= 2:  # melody enters on bar 3
            hook = HOOK_A if (b // 2) % 2 == 0 else HOOK_B
            half = hook[(b % 2) * 8:(b % 2) * 8 + 8]
            for k, m in enumerate(half):
                if m is not None:
                    place(lead, marimba(m), t0 + k * BEAT / 2, 0.16 * rng.uniform(0.85, 1.0))
        if b >= 1:  # groove enters on bar 2
            for k in range(4):
                place(drums, kick(), t0 + k * BEAT, 0.55)
            for k in (1, 3):
                place(drums, clap(), t0 + k * BEAT, 0.32)
            for k in range(8):
                place(drums, shaker(), t0 + k * BEAT / 2 + 0.01, 0.12 if k % 2 else 0.06)
        else:  # bar 1: just pads and a few marimba notes to set the key
            for k, m in enumerate([62, 66, 69, 74]):
                place(lead, marimba(m, 0.8), t0 + k * BEAT, 0.12)
    g = layer_gains(n)
    pads, lead, low, drums = pads * g[0], lead * g[1], low * g[2], drums * g[3]
    # the pad "breathes" with the kick (ducks on every beat), which gives the modern pumping feel
    t = np.arange(n) / SR
    duck = 1 - 0.45 * np.exp(-((t % BEAT) / 0.12))
    duck[: int(BAR * SR)] = 1
    mix = pads * duck + lead + low * duck ** 0.5 + drums
    d = int(0.011 * SR)
    left, right = mix.copy(), mix.copy()
    right[d:] = (pads * duck)[d:] + lead[:-d] + (low * duck ** 0.5)[d:] + drums[d:]  # a little width on the melody
    st = np.stack([left, right], 1)[: int(LENGTH * SR)]
    fade_in, fade_out = int(1.5 * SR), int(3.5 * SR)
    st[:fade_in] *= np.linspace(0, 1, fade_in)[:, None]
    st[-fade_out:] *= np.linspace(1, 0, fade_out)[:, None]
    st = st / np.abs(st).max() * 0.85
    with wave.open(OUT, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((st * 32767).astype("<i2").tobytes())
    print("wrote", OUT)


main()
