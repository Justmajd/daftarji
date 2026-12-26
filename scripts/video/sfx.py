"""Soft, satisfying keyboard and mouse sounds, synthesized (no sound files, no licences).

render(events, length, path): events are (kind, seconds) with kind in key | space | enter | click.
"""
from __future__ import annotations

import wave

import numpy as np

SR = 44100


def _lowpass(x: np.ndarray, cutoff: float) -> np.ndarray:
    """One-pole low-pass, run twice: takes the harsh edge off every transient."""
    a = np.exp(-2 * np.pi * cutoff / SR)
    for _ in range(2):
        y = np.empty_like(x)
        acc = 0.0
        for i, v in enumerate(x):
            acc = (1 - a) * v + a * acc
            y[i] = acc
        x = y
    return x


def _env(n: int, attack: float, decay: float) -> np.ndarray:
    t = np.arange(n) / SR
    return np.minimum(1, t / attack) * np.exp(-t / decay)


def _thock(rng, pitch: float, body_decay: float, tick_gain: float, length=0.09) -> np.ndarray:
    """A muted mechanical key: a round low body, a felt-damped tap, and a tiny bright tick on top."""
    n = int(length * SR)
    t = np.arange(n) / SR
    f = pitch * rng.uniform(0.94, 1.06)
    body = np.sin(2 * np.pi * f * t * (1 - 0.15 * t / length)) * _env(n, 0.0015, body_decay)
    tap = _lowpass(rng.standard_normal(n) * _env(n, 0.0004, 0.004), 2600)
    tick = np.sin(2 * np.pi * rng.uniform(1900, 2300) * t) * _env(n, 0.0003, 0.0035) * tick_gain
    return 0.9 * body + 1.4 * tap + tick


def _mouse(rng) -> np.ndarray:
    """A soft mouse click: press, then a quieter release a moment later."""
    def part(gain, hi):
        n = int(0.04 * SR)
        t = np.arange(n) / SR
        snap = np.sin(2 * np.pi * hi * t) * _env(n, 0.0002, 0.0025)
        thump = np.sin(2 * np.pi * 320 * t) * _env(n, 0.001, 0.008)
        noise = _lowpass(rng.standard_normal(n) * _env(n, 0.0002, 0.002), 3500)
        return gain * (0.5 * snap + 0.7 * thump + 0.8 * noise)
    out = np.zeros(int(0.15 * SR))
    p, r = part(1.0, rng.uniform(2700, 3000)), part(0.55, rng.uniform(3100, 3400))
    out[: len(p)] += p
    k = int(rng.uniform(0.065, 0.085) * SR)
    out[k: k + len(r)] += r
    return out


def render(events, length: float, path: str, peak_db: float = -15.0):
    rng = np.random.default_rng(11)
    buf = np.zeros(int((length + 1) * SR))
    for kind, at in events:
        if kind == "key":
            s = _thock(rng, 170, 0.012, 0.25) * rng.uniform(0.75, 1.0)
        elif kind == "space":
            s = _thock(rng, 120, 0.02, 0.12, 0.12) * 1.05
        elif kind == "enter":
            s = _thock(rng, 105, 0.026, 0.2, 0.14) * 1.15
        elif kind == "click":
            s = _mouse(rng) * 0.9
        elif kind == "ping":  # a phone notification: two soft bells
            n = int(0.5 * SR)
            t = np.arange(n) / SR
            s = 0.5 * (np.sin(2 * np.pi * 880 * t) * _env(n, 0.002, 0.12)
                       + np.sin(2 * np.pi * 1318.5 * t) * _env(n, 0.002, 0.16) * (t > 0.09))
        elif kind == "pop":
            n = int(0.12 * SR)
            t = np.arange(n) / SR
            s = 0.8 * np.sin(2 * np.pi * (240 + 900 * np.exp(-t * 60)) * t) * _env(n, 0.002, 0.03)
        elif kind == "whoosh":  # a quiet breath of air between scenes
            n = int(0.5 * SR)
            s = 3.0 * _lowpass(rng.standard_normal(n), 900) * np.sin(np.pi * np.arange(n) / n) ** 2 * 0.5
        else:
            continue
        i = int(at * SR)
        if 0 <= i < len(buf):
            j = min(len(buf), i + len(s))
            buf[i:j] += s[: j - i]
    buf = buf[: int(length * SR)]
    peak = np.abs(buf).max() or 1
    buf = buf / peak * 10 ** (peak_db / 20)
    st = np.stack([buf, buf], 1)
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((st * 32767).astype("<i2").tobytes())
