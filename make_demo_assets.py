#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""デモ用のダミー素材（背景イラスト・楽曲）を生成する。実運用では不要。"""
import math
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

OUT = Path(__file__).with_name("assets")
OUT.mkdir(exist_ok=True)
SR = 44100

# ---------------------------------------------------------------- 背景イラスト
def make_background(w=1920, h=1080) -> Path:
    rng = np.random.default_rng(7)
    # 空のグラデーション
    top, mid, bottom = np.array([18, 16, 48]), np.array([58, 38, 96]), np.array([236, 140, 132])
    t = np.linspace(0, 1, h)[:, None]
    sky = np.where(t < 0.72,
                   top + (mid - top) * (t / 0.72),
                   mid + (bottom - mid) * ((t - 0.72) / 0.28))
    img = Image.fromarray(np.repeat(sky[:, None, :], w, axis=1).astype(np.uint8)).convert("RGBA")
    d = ImageDraw.Draw(img, "RGBA")

    # 星
    for _ in range(320):
        x, y = rng.uniform(0, w), rng.uniform(0, h * 0.62)
        r = rng.uniform(0.6, 2.2)
        a = int(rng.uniform(70, 230) * (1 - y / (h * 0.7)))
        d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, max(a, 0)))

    # 月＋グロー
    mx, my, mr = w * 0.74, h * 0.24, h * 0.085
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([mx - mr * 3, my - mr * 3, mx + mr * 3, my + mr * 3],
                                 fill=(255, 226, 190, 60))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(70)))
    d = ImageDraw.Draw(img, "RGBA")
    d.ellipse([mx - mr, my - mr, mx + mr, my + mr], fill=(255, 240, 214, 255))

    # 遠景の雲
    for i in range(7):
        cy = h * (0.30 + 0.05 * i) + rng.uniform(-20, 20)
        cx = rng.uniform(-200, w)
        cw, ch = rng.uniform(300, 900), rng.uniform(16, 34)
        d.ellipse([cx, cy, cx + cw, cy + ch], fill=(255, 205, 210, int(rng.uniform(25, 60))))

    # 山のシルエット（手前ほど濃く）
    xs = np.arange(w)
    for depth, (base, color) in enumerate([(0.66, (52, 40, 86)), (0.74, (36, 26, 62)), (0.82, (20, 14, 38))]):
        y = (h * base
             - np.abs(np.sin(xs / (420 - depth * 90) + depth * 2.1)) * (170 - depth * 35)
             - np.sin(xs / (90 + depth * 30)) * (14 - depth * 3))
        pts = [(int(x), int(v)) for x, v in zip(xs[::4], y[::4])] + [(w, h), (0, h)]
        d.polygon(pts, fill=color + (255,))

    # 水面の光の帯
    water = Image.new("RGBA", img.size, (0, 0, 0, 0))
    wd = ImageDraw.Draw(water)
    for i in range(70):
        yy = h * 0.86 + i * 2.1
        ww = rng.uniform(40, 320) * (1 - i / 90)
        wd.line([(mx - ww / 2, yy), (mx + ww / 2, yy)], fill=(255, 226, 190, int(60 * (1 - i / 80))), width=2)
    img.alpha_composite(water.filter(ImageFilter.GaussianBlur(3)))

    # 全体を少しだけ柔らかく＋ビネット
    vig = Image.new("L", img.size, 0)
    ImageDraw.Draw(vig).ellipse([-w * 0.25, -h * 0.35, w * 1.25, h * 1.35], fill=255)
    vig = vig.filter(ImageFilter.GaussianBlur(220))
    img = Image.composite(img, Image.new("RGBA", img.size, (8, 6, 22, 255)), vig)

    path = OUT / "demo_bg.png"
    img.convert("RGB").save(path, quality=95)
    return path


# -------------------------------------------------------------------- 楽曲生成
def adsr(n, a, d, s, r):
    a, d, r = int(a * SR), int(d * SR), int(r * SR)
    sus = max(n - a - d - r, 0)
    return np.concatenate([np.linspace(0, 1, a), np.linspace(1, s, d),
                           np.full(sus, s), np.linspace(s, 0, r)])[:n]


def note(freq, dur, kind="saw", amp=0.2, env=(0.01, 0.1, 0.7, 0.2)):
    """倍音を多めに含む波形を作る（スペクトラムが高域まで動くように）。"""
    n = int(dur * SR)
    t = np.arange(n) / SR
    nyq = SR / 2
    if kind == "saw":                      # 鋸波（倍音 1/k）
        ks = [k for k in range(1, 40) if freq * k < nyq * 0.9]
        w = sum(np.sin(2 * np.pi * freq * k * t) / k for k in ks)
    elif kind == "pluck":                  # 減衰の速い倍音リッチな音
        ks = [k for k in range(1, 16) if freq * k < nyq * 0.9]
        w = sum(np.sin(2 * np.pi * freq * k * t) / (k ** 1.3) for k in ks)
    else:                                  # pad: デチューンした3声＋倍音
        ks = [k for k in range(1, 12) if freq * k < nyq * 0.9]
        w = sum(np.sin(2 * np.pi * freq * (1 + o) * k * t) / (k ** 1.5)
                for o in (-0.004, 0, 0.005) for k in ks)
    return w * adsr(n, *env) * amp


def add(buf, sig, at):
    i = int(at * SR)
    buf[i:i + len(sig)] += sig[:max(len(buf) - i, 0)]


def make_song(seconds=20.0) -> Path:
    n = int(seconds * SR)
    buf = np.zeros(n)
    hz = lambda m: 440.0 * 2 ** ((m - 69) / 12)          # MIDIノート番号 -> Hz
    bar = 2.5                                             # 1コード2.5秒 x 8 = 20秒
    prog = [[57, 60, 64], [53, 57, 60], [48, 52, 55], [55, 59, 62]] * 2   # Am F C G
    melody = [69, 72, 71, 69, 67, 69, 71, 72, 71, 67, 64, 67, 69, 71, 69, 67]

    for i, chord in enumerate(prog):
        t0 = i * bar
        for m in chord:                                    # パッド
            add(buf, note(hz(m - 12), bar, "pad", 0.12, (0.5, 0.4, 0.75, 0.6)), t0)
        for j in range(10):                                # アルペジオ
            m = chord[j % 3] + (12 if j % 6 >= 3 else 0)
            add(buf, note(hz(m), 0.32, "pluck", 0.14, (0.004, 0.09, 0.25, 0.2)), t0 + j * bar / 10)
        add(buf, note(hz(chord[0] - 24), bar * 0.95, "saw", 0.20, (0.02, 0.2, 0.6, 0.3)), t0)  # ベース
        for m in chord:                                    # ベル（2オクターブ上・高域の伸び）
            add(buf, note(hz(m + 24), bar * 0.9, "pluck", 0.05, (0.005, 0.5, 0.2, 0.8)), t0)

    for i, m in enumerate(melody):                         # メロディ
        add(buf, note(hz(m), 1.1, "pluck", 0.17, (0.01, 0.25, 0.35, 0.5)), i * 1.25)

    beat = bar / 4
    for i in range(int(seconds / beat)):
        t0 = i * beat
        k = int(0.12 * SR)                                 # キック
        tk = np.arange(k) / SR
        add(buf, np.sin(2 * np.pi * (140 * np.exp(-tk * 26) + 45) * tk) * np.exp(-tk * 22) * 0.55, t0)
        if i % 4 == 2:                                     # スネア
            s = int(0.18 * SR)
            ts = np.arange(s) / SR
            nz = np.random.default_rng(i).standard_normal(s)
            add(buf, (nz * 0.5 + np.sin(2 * np.pi * 190 * ts)) * np.exp(-ts * 26) * 0.3, t0)
        for sub in (0.0, 0.25, 0.5, 0.75):                 # ハイハット（16分）
            h = int(0.06 * SR)
            th = np.arange(h) / SR
            nz = np.random.default_rng(int((i + sub) * 977)).standard_normal(h)
            nz = nz - np.convolve(nz, np.ones(8) / 8, mode="same")   # 簡易ハイパス
            lvl = 0.16 if sub in (0.0, 0.5) else 0.10
            add(buf, nz * np.exp(-th * 70) * lvl, t0 + beat * sub)

    # 簡易リバーブ（減衰するタップディレイ）
    wet = buf.copy()
    for delay, gain in ((0.09, 0.30), (0.17, 0.20), (0.27, 0.12)):
        d = int(delay * SR)
        wet[d:] += buf[:-d] * gain
    buf = buf * 0.75 + wet * 0.25

    buf *= adsr(n, 0.05, 0.05, 1.0, 1.2)                   # 全体のフェード
    buf /= np.max(np.abs(buf)) / 0.92                      # ノーマライズ
    stereo = np.stack([buf, np.roll(buf, 220)], axis=1)    # ごく軽いステレオ感
    pcm = (np.clip(stereo, -1, 1) * 32767).astype("<i2")

    path = OUT / "demo_song.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return path


if __name__ == "__main__":
    print("background:", make_background())
    print("song      :", make_song())
