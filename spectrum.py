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

# 既定値（brand.json で上書きされる）
FFT_SIZE = 2048          # AnalyserNode.fftSize
SMOOTHING = 0.72         # AnalyserNode.smoothingTimeConstant
TILT_PIVOT_HZ = 150.0    # 傾斜EQの支点。ここを境に上を持ち上げ、下を下げる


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


def tilt_db(freq: np.ndarray, db_per_oct: float) -> np.ndarray:
    """高域ほど持ち上げる傾斜。editor.html の tiltDb() と同じ式。

    低音だけが巨大にならないようにするためのもの。0 で無効。
    """
    return np.clip(db_per_oct * np.log2(np.maximum(freq, 25.0) / TILT_PIVOT_HZ), -6.0, 24.0)


def _scale(x: np.ndarray, ascale: str) -> np.ndarray:
    """振幅の圧し方。editor.html と同じ式。"""
    if ascale == "lin":
        return x
    if ascale == "cbrt":
        return np.cbrt(x)
    if ascale == "log":
        return np.clip(1.0 + np.log10(np.maximum(x, 1e-12)) / 6.0, 0.0, 1.0)
    return np.sqrt(x)                                   # sqrt（既定）


def bar_values(samples: np.ndarray, sample_rate: int, fps: int, *, bars: int,
               min_hz: float, max_hz: float, gain_db: float, ascale: str,
               tilt_db_oct: float = 7.0, fft_size: int = FFT_SIZE,
               smoothing: float = SMOOTHING) -> np.ndarray:
    """1フレームごと・1バーごとの高さ（0〜1）を返す。

    引数は brand.json の設定そのままで、editor.html の barValues() と対になる。
    """
    fft_size = int(fft_size)
    hop = max(1, round(sample_rate / fps))
    win = _blackman(fft_size).astype(np.float32)
    n_frames = max(1, int(np.ceil(len(samples) / hop)))

    # 帯域の区切りと、高域を持ち上げる傾斜（エディタと同じ）
    min_hz = max(1.0, float(min_hz))
    edges = min_hz * (max_hz / min_hz) ** (np.arange(bars + 1) / bars)
    centers = np.sqrt(edges[:-1] * edges[1:])

    # 各バーが見る FFT ビンの範囲（editor.html の添字計算をそのまま移した）
    n_bins = fft_size // 2 + 1
    nyq = sample_rate / 2
    spans = []
    for i in range(bars):
        b0 = max(0, int(np.floor(edges[i] / nyq * n_bins)))
        b1 = min(n_bins - 1, max(b0, int(np.ceil(edges[i + 1] / nyq * n_bins))))
        spans.append((b0, b1 + 1))

    padded = np.zeros((n_frames - 1) * hop + fft_size, dtype=np.float32)
    n_copy = min(len(samples), len(padded))
    padded[:n_copy] = samples[:n_copy]

    out = np.empty((n_frames, bars), dtype=np.float32)
    smoothed = np.zeros(n_bins, dtype=np.float32)
    boost_mul = (10.0 ** ((tilt_db(centers, tilt_db_oct) + gain_db) / 20.0)).astype(np.float32)
    alpha = np.float32(smoothing)
    beta = np.float32(1.0 - smoothing)
    inv_fft = np.float32(1.0 / fft_size)

    # 512フレームずつまとめて FFT し、Python ループのオーバーヘッドを削減する
    chunk = 512
    for s0 in range(0, n_frames, chunk):
        s1 = min(n_frames, s0 + chunk)
        sub = padded[s0 * hop: (s1 - 1) * hop + fft_size]
        frames = np.lib.stride_tricks.as_strided(
            sub,
            shape=(s1 - s0, fft_size),
            strides=(hop * sub.strides[0], sub.strides[0]),
        )
        mags = np.abs(np.fft.rfft(frames * win, axis=1)).astype(np.float32) * inv_fft
        sm_chunk = np.empty_like(mags)
        for i in range(s1 - s0):
            smoothed = alpha * smoothed + beta * mags[i]
            sm_chunk[i] = smoothed
        for bi, (a, b_end) in enumerate(spans):
            if b_end - a == 1:
                out[s0:s1, bi] = sm_chunk[:, a]
            else:
                out[s0:s1, bi] = sm_chunk[:, a:b_end].max(axis=1)

    out *= boost_mul
    return np.minimum(np.float32(1.0), _scale(out, ascale))


def bar_height_frames(values: np.ndarray):
    """GPU (OpenCL) パイプライン向け：各バーの高さ(0〜1)を16bit精度で超小型RGBA画像に詰めて返す。

    1フレームあたり (偶数幅 x 2px x 4byte) の約800バイト程度で済むため、
    パイプ転送とGPUアップロードの負荷がほぼゼロになる。
    """
    n_bars = values.shape[1]
    bw = (n_bars + 1) // 2 * 2
    buf = np.zeros((2, bw, 4), dtype=np.uint8)
    buf[:, :, 3] = 255
    for v in values:
        v16 = np.clip(np.round(v * 65535.0), 0, 65535).astype(np.uint16)
        hi = (v16 >> 8).astype(np.uint8)
        lo = (v16 & 0xFF).astype(np.uint8)
        buf[0, :n_bars, 0] = hi
        buf[0, :n_bars, 1] = lo
        buf[1, :n_bars, 0] = hi
        buf[1, :n_bars, 1] = lo
        yield buf.tobytes()


def strip_frames(values: np.ndarray, height: int):
    """バーの高さから、帯の画像（幅=バー本数, 高さ=最大長）を1枚ずつ作って返す。

    下端から上へ伸びる白いバー。ffmpeg 側でこれを横に引き伸ばし、
    すき間のマスクを掛けてから円環に貼り替える。
    曲が長いと全フレームを抱えると重いので、都度返す。
    """
    rows = np.arange(height - 1, -1, -1, dtype=np.float32)[:, None]   # 下の行ほど小さい
    for v in values:
        yield ((rows < v * height).astype(np.uint8) * 255).tobytes()
