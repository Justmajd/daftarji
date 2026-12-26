"""Mixes a spoken track with music at a chosen distance, measured the way loudness is heard.

The music sits UNDER dB below the voice while someone speaks and only REST dB below it in the pauses,
in every scene alike, whichever layers of the track are playing."""
from __future__ import annotations

import subprocess

import numpy as np

SR = 48000
UNDER, REST = 9.0, 4.5
HOP = SR // 20  # the level curves have 20 points a second


def load(f) -> np.ndarray:
    raw = subprocess.check_output(["ffmpeg", "-loglevel", "error", "-i", str(f), "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"])
    return np.frombuffer(raw, np.float32).reshape(-1, 2).astype(np.float64)


def heard(x: np.ndarray) -> np.ndarray:
    """Power per HOP after a rough K-weighting: little bass, a bit more top."""
    mono = x.mean(1)
    f = np.fft.rfftfreq(len(mono), 1 / SR)
    curve = f**2 / (f**2 + 60**2) * (1 + 0.58 * f**2 / (f**2 + 1500**2))
    y = np.fft.irfft(np.fft.rfft(mono) * curve, len(mono))
    n = len(y) // HOP
    return (y[: n * HOP].reshape(n, HOP) ** 2).mean(1)


def smooth(v: np.ndarray, seconds: float) -> np.ndarray:
    k = max(3, int(seconds * 20) | 1)
    w = np.hanning(k + 2)[1:-1]
    return np.convolve(np.pad(v, k // 2, mode="edge"), w / w.sum(), "valid")


def mix(music, sfx, says: list[tuple], total: float, out) -> dict:
    n = int(total * SR)
    fit = lambda x: np.pad(x, ((0, max(0, n - len(x))), (0, 0)))[:n]
    m, k, v, on = fit(load(music)), fit(load(sfx)), np.zeros((n, 2)), np.zeros(n // HOP)
    for f, ms in says:
        x, a = load(f), int(ms * SR / 1000)
        x = x[: n - a]
        v[a:a + len(x)] += x
        on[a // HOP:(a + len(x)) // HOP] = 1
    db = lambda p: 10 * np.log10(np.maximum(p, 1e-10))
    pv, pm = heard(v), heard(m)
    voice = db(pv[(on > 0) & (pv > pv[on > 0].mean() * 0.1)].mean())  # the level of the words, not of the breaths
    level = db(smooth(pm, 4))
    level[: 3 * 20], level[-5 * 20:] = level[3 * 20], level[-5 * 20]  # leave the fades at both ends alone
    ride = np.clip(voice - level, voice - np.median(level) - 9, voice - np.median(level) + 9)
    gain = smooth(ride, 1.5) - REST - (UNDER - REST) * smooth(on, 0.9)
    g = 10 ** (np.interp(np.arange(n), (np.arange(len(gain)) + 0.5) * HOP, gain) / 20)
    m2 = m * g[:, None]
    after = heard(m2)
    y = (m2 + v + 0.4 * k).astype(np.float32)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "f32le", "-ac", "2", "-ar", str(SR), "-i", "-", "-c:a", "pcm_f32le", str(out)],
                   input=y.tobytes(), check=True)
    return {"under words": voice - db(after[on > 0].mean()), "in pauses": voice - db(after[60:-100][on[60:-100] == 0].mean())}
