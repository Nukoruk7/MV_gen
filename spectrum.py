# -*- coding: utf-8 -*-
"""バーの高さを、editor.html と同じ計算で求める。

ffmpeg の showfreqs は使わない。ブラウザの AnalyserNode と showfreqs は
FFTの窓・正規化・周波数軸の取り方がすべて違うため、どう補正しても
見た目が一致しないから。ここで求めた値をそのまま帯の画像にして
ffmpeg に渡すことで、エディタの表示と動画が同じ計算で決まるようにする。

editor.html の barValues() と一行ずつ対応している。片方を変えたら
もう片方も必ず合わせること。
"""
from __future__ import annotations

import subprocess

import numpy as np

# ブラウザの AudioContext の既定。エディタ側の解析もこの周波数で動く。
SAMPLE_RATE = 48000
FFT_SIZE = 2048          # AnalyserNode.fftSize
SMOOTHING = 0.72         # AnalyserNode.smoothingTimeConstant
F_MIN = 20.0             # 帯域の下端


def decode_mono(ffmpeg: str, audio, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """音声をモノラルの float32 に展開する。"""
    p = subprocess.run(
        [ffmpeg, "-hide_banner", "-v", "error", "-i", str(audio),
         "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "-"],
        capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"音声を読み込めません: {p.stderr.decode('utf-8', 'replace')[:200]}")
    return np.frombuffer(p.stdout, dtype="<f4")


def _blackman(n: int) -> np.ndarray:
    """AnalyserNode が使う Blackman 窓（α=0.16）。"""
    k = np.arange(n)
    return 0.42 - 0.5 * np.cos(2 * np.pi * k / n) + 0.08 * np.cos(4 * np.pi * k / n)


def _scale(x: np.ndarray, ascale: str) -> np.ndarray:
    """振幅の圧し方。editor.html と同じ式。"""
    if ascale == "lin":
        return x
    if ascale == "cbrt":
        return np.cbrt(x)
    if ascale == "log":
        return np.clip(1.0 + np.log10(np.maximum(x, 1e-12)) / 6.0, 0.0, 1.0)
    return np.sqrt(x)                                   # sqrt（既定）


def bar_values(samples: np.ndarray, sample_rate: int, bars: int, max_hz: float,
               gain_db: float, ascale: str, fps: int) -> np.ndarray:
    """1フレームごと・1バーごとの高さ（0〜1）を返す。"""
    hop = max(1, round(sample_rate / fps))
    win = _blackman(FFT_SIZE).astype(np.float32)
    n_frames = max(1, int(np.ceil(len(samples) / hop)))

    # 帯域の区切りと、高域を持ち上げる傾斜（エディタと同じ）
    edges = F_MIN * (max_hz / F_MIN) ** (np.arange(bars + 1) / bars)
    centers = np.sqrt(edges[:-1] * edges[1:])
    tilt_db = np.clip(7.0 * np.log2(np.maximum(centers, 25.0) / 150.0), -6.0, 24.0)

    # 各バーが見る FFT ビンの範囲（editor.html の添字計算をそのまま移した）
    n_bins = FFT_SIZE // 2 + 1
    nyq = sample_rate / 2
    spans = []
    for i in range(bars):
        b0 = max(0, int(np.floor(edges[i] / nyq * n_bins)))
        b1 = min(n_bins - 1, max(b0, int(np.ceil(edges[i + 1] / nyq * n_bins))))
        spans.append((b0, b1 + 1))

    padded = np.zeros(n_frames * hop + FFT_SIZE, dtype=np.float32)
    padded[:len(samples)] = samples

    out = np.zeros((n_frames, bars), dtype=np.float32)
    smoothed = np.zeros(n_bins, dtype=np.float32)
    boost = (tilt_db + gain_db) / 20.0                  # dB を一度だけ指数に直しておく

    for f in range(n_frames):
        seg = padded[f * hop: f * hop + FFT_SIZE] * win
        mag = np.abs(np.fft.rfft(seg)).astype(np.float32) / FFT_SIZE
        smoothed = SMOOTHING * smoothed + (1.0 - SMOOTHING) * mag
        peak = np.array([smoothed[a:b].max() for a, b in spans], dtype=np.float32)
        out[f] = np.minimum(1.0, _scale(peak * (10.0 ** boost), ascale))
    return out


def strip_frames(values: np.ndarray, height: int):
    """バーの高さから、帯の画像（幅=バー本数, 高さ=最大長）を1枚ずつ作って返す。

    下端から上へ伸びる白いバー。ffmpeg 側でこれを横に引き伸ばし、
    すき間のマスクを掛けてから円環に貼り替える。
    曲が長いと全フレームを抱えると重いので、都度返す。
    """
    rows = np.arange(height - 1, -1, -1, dtype=np.float32)[:, None]   # 下の行ほど小さい
    for v in values:
        yield ((rows < v * height).astype(np.uint8) * 255).tobytes()
