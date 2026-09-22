#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_video.py -- 「音声 + 背景イラスト + 曲名」からオーディオスペクトラム付きの
YouTube用動画を1本生成する。

    python3 make_video.py --audio song.wav --bg art.png --title "夜明けのまえに" \
                          --subtitle "Music & Lyrics by Kotaro" -o out/song.mp4

全動画で共通の編集点（チャンネル名・登録を促す文言・スペクトラムの見た目）は
brand.json に集約しているので、曲ごとに変えるのは --audio / --bg / --title だけ。

スペクトラムの形は brand.json の spectrum_shape で切り替える:
  "circle" … 画面中央に円形（バーが円周から外向きに伸びる）
  "bar"    … 画面中央に横一列（上下対称）

処理の流れ:
  1) Pillow で「文字レイヤー」と「バー形状マスク」を、必要なら
     「極座標変換マップ」を numpy でPNG/PGMとして先に描いておく
     - ffmpeg の drawtext を使わないので日本語・改行・縁取りの扱いが楽
     - バーのすき間はマスクを乗算するだけで表現できる
  2) ffmpeg の filter_complex で
       背景(cover配置+暗幕) → スペクトラム(半透明overlay) → 文字 → フェード
     を1パスで合成し、H.264 + AAC で書き出す

※ blend フィルタの直後には必ず format=rgb24 を置くこと。
  省略するとフォーマット交渉で YUV になり、screen/multiply が色差平面にも
  適用されて画面全体の色が壊れる。
"""

from __future__ import annotations

import argparse
import json
import shutil
import math
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import op
import spectrum

# 日本語フォント候補（先に見つかったものを使う）
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",   # Debian/Ubuntu (IPAGothic)
    "/usr/share/fonts/opentype/ipafont-gothic/ipagp.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",       # macOS
    "C:/Windows/Fonts/meiryob.ttc",                           # Windows
]


def hex_rgb(s: str) -> tuple[int, int, int]:
    s = s.lstrip("#")
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


# ============================================================ 設定
@dataclass
class Brand:
    """全動画で共通の“チャンネルの型”。brand.json から読み込む。"""
    # 出力
    width: int = 1920
    height: int = 1080
    fps: int = 30
    crf: int = 18
    preset: str = "medium"
    audio_bitrate: str = "320k"
    # 固定テキスト
    channel_name: str = "♪ My Channel"
    subscribe_text: str = "チャンネル登録・高評価よろしくお願いします！"
    subscribe_badge: str = "登録"
    # スペクトラム共通
    spectrum_shape: str = "circle"     # "circle" / "bar"
    spectrum_colors: list[str] = field(default_factory=lambda: ["#ffffff", "#ffffff"])
    spectrum_opacity: float = 0.55     # 0〜1。下げるほど背景が透ける
    spectrum_bars: int = 60            # バーの本数（＝表示する周波数ビンの数）
    spectrum_gap_ratio: float = 0.30   # バー1本の幅に対するすき間の割合
    spectrum_gain_db: float = 16.0     # 解析用に持ち上げる量（出力音声には影響しない）
    spectrum_ascale: str = "sqrt"      # 振幅スケール lin/sqrt/cbrt/log
    spectrum_min_hz: int = 20          # 表示する最低周波数
    spectrum_max_hz: int = 8000        # 表示する最高周波数（ここまでを1周に割り当てる）
    spectrum_tilt_db_oct: float = 7.0  # 高域を持ち上げる傾斜(dB/oct)。0で無効
    analyser_fft_size: int = 2048      # AnalyserNode.fftSize（大きいほど周波数が細かく反応が鈍い）
    analyser_smoothing: float = 0.72   # AnalyserNode.smoothingTimeConstant（大きいほど滑らか）
    spectrum_glow: float = 6.0         # 発光（ぼかし）の強さ。0で無効
    # 円形のとき
    circle_inner_ratio: float = 0.13   # 画面高に対する円の半径
    circle_bar_ratio: float = 0.075    # 画面高に対するバーの最大長
    circle_mirror: bool = False        # True=左右対称 / False=低音→高音を1周に巻きつける
    circle_ring_alpha: int = 46        # 円周に引く細い線の濃さ（0で消す）
    # 横一列のとき
    bar_width_ratio: float = 0.76      # 画面幅に対するスペクトラム全体の幅
    bar_height_ratio: float = 0.12     # 画面高に対する“片側”の高さ（上下対称なので倍になる）
    # その他の見た目
    title_position: str = "corner"     # "corner"=左上に小さく / "center"=画面中央に大きく
    text_opacity: float = 1.0          # 画面に乗る文字全体の濃さ（0〜1）
    # 冒頭の演出（OP）
    op_enabled: bool = True
    op_duration: float = 2.4           # OP全体の長さ（秒）
    op_square_ratio: float = 0.16      # 画面高に対する正方形の一辺
    op_gap_ratio: float = 0.14         # 一辺に対する、中点に入れる隙間
    op_line_width: int = 3             # 線の太さ（1080p基準）
    op_corner_inset: float = 0.035     # パーツが収まる四隅の余白（小さいほど外側）
    op_color: str = "#ffffff"
    scrim_opacity: float = 0.42        # 背景に重ねる黒幕の濃さ（文字を読みやすく）
    title_color: str = "#ffffff"
    subtitle_color: str = "#d7dbe8"
    accent_color: str = "#ff4d4d"
    font_path: str | None = None
    motion: str = "drift"              # "drift"=背景をゆっくり動かす / "none"
    fade_in: float = 1.0
    fade_out: float = 2.0

    @classmethod
    def load(cls, path: Path | None) -> "Brand":
        if path is None or not Path(path).exists():
            return cls()
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known and v is not None})

    def font(self, size: int) -> ImageFont.FreeTypeFont:
        path = self.font_path or next((p for p in FONT_CANDIDATES if Path(p).exists()), None)
        if path is None:
            raise SystemExit("日本語フォントが見つかりません。brand.json の font_path を指定してください。")
        return ImageFont.truetype(path, size)

    @property
    def is_circle(self) -> bool:
        return self.spectrum_shape == "circle"

    @property
    def r_inner(self) -> float:
        return self.circle_inner_ratio * self.height

    @property
    def bar_len(self) -> float:
        return self.circle_bar_ratio * self.height

    @property
    def strip_size(self) -> tuple[int, int]:
        """showfreqs を描く帯の大きさ。円形のときは“円周を伸ばした帯”になる。"""
        if self.is_circle:
            circumference = math.pi * (self.r_inner + self.bar_len) * (1 if self.circle_mirror else 2)
            return int(circumference) // 2 * 2, int(self.bar_len) // 2 * 2
        return (int(self.width * self.bar_width_ratio) // 2 * 2,
                int(self.height * self.bar_height_ratio) // 2 * 2)


# ============================================================ ffmpeg
def ffmpeg_exe() -> str:
    """PATH上のffmpegを優先し、無ければ pip の imageio-ffmpeg 同梱バイナリを使う。"""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        raise SystemExit("ffmpeg がありません。`pip install imageio-ffmpeg` か ffmpeg を入れてください。")


def audio_duration(ffmpeg: str, audio: Path) -> float:
    """ffprobe が無い環境でも動くよう、ffmpeg の標準エラー出力から尺を読む。"""
    proc = subprocess.run([ffmpeg, "-hide_banner", "-i", str(audio)], capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d\d):(\d\d\.\d+)", proc.stderr)
    if not m:
        raise SystemExit(f"音声の長さを取得できません: {audio}")
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


# ============================================================ 1) 文字レイヤー
def draw_text_layer(b: Brand, title: str, subtitle: str, dest: Path) -> Path:
    W, H = b.width, b.height
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    unit = H / 1080  # 1080pを基準にしたスケール係数（解像度を変えてもレイアウトが崩れない）

    def text_w(s: str, f: ImageFont.FreeTypeFont) -> int:
        return int(d.textlength(s, font=f))

    def shadowed(xy, s, f, fill, anchor="la", blur=6):
        """影付きテキスト。背景イラストが明るくても文字が沈まないようにする。"""
        tmp = Image.new("RGBA", layer.size, (0, 0, 0, 0))
        ImageDraw.Draw(tmp).text((xy[0], xy[1] + 3 * unit), s, font=f,
                                 fill=(0, 0, 0, 175), anchor=anchor)
        layer.alpha_composite(tmp.filter(ImageFilter.GaussianBlur(blur)))
        d.text(xy, s, font=f, fill=fill, anchor=anchor)

    def fit(s: str, size: int, limit: float) -> ImageFont.FreeTypeFont:
        """上限幅に収まるまでフォントサイズを落とす。"""
        f = b.font(size)
        while text_w(s, f) > limit and size > int(18 * unit):
            size -= 2
            f = b.font(size)
        return f

    # 四隅の枠を出すときは、その内側に収まる余白にする
    margin = int(max(52 * unit, (b.op_corner_inset * H if b.op_enabled else 0) + 24 * unit))

    # --- 円周の細い線（バーの根元を締める）---
    if b.is_circle and b.circle_ring_alpha > 0:
        r0 = b.r_inner
        d.ellipse([W / 2 - r0, H / 2 - r0, W / 2 + r0, H / 2 + r0],
                  outline=(255, 255, 255, b.circle_ring_alpha), width=max(1, int(2 * unit)))

    if b.title_position == "center":
        # --- 画面中央に大きく（円形なら円の内側に収める）---
        limit = b.r_inner * 2 * 0.82 if b.is_circle else W * 0.82
        title_y = int(H / 2 - 18 * unit) if b.is_circle else int(H * 0.225)
        font_title = fit(title, int((64 if b.is_circle else 76) * unit), limit)
        shadowed((W / 2, title_y), title, font_title, b.title_color, anchor="mm", blur=10)

        bar_w = min(int(text_w(title, font_title) * 0.55), int(limit * 0.5))
        bar_y = title_y + int(font_title.size * 0.72)
        d.rounded_rectangle([W / 2 - bar_w / 2, bar_y, W / 2 + bar_w / 2, bar_y + max(2, int(3 * unit))],
                            radius=int(2 * unit), fill=(255, 255, 255, 120))
        if subtitle:
            shadowed((W / 2, bar_y + int(34 * unit)), subtitle,
                     b.font(int((26 if b.is_circle else 30) * unit)), b.subtitle_color,
                     anchor="mm", blur=6)
    else:
        # --- 左上の隅に小さく（曲名 + 作者。冒頭のタイトル演出は別で入れる前提）---
        font_title = fit(title, int(40 * unit), W * 0.42)
        font_by = b.font(int(25 * unit))
        rule_w, text_x = max(2, int(4 * unit)), margin + int(20 * unit)
        line_h = int(font_title.size * 1.28)
        block_h = line_h + int(font_by.size * 1.1) if subtitle else int(font_title.size * 1.05)

        d.rounded_rectangle([margin, margin, margin + rule_w, margin + block_h],
                            radius=int(rule_w / 2), fill=(255, 255, 255, 150))
        shadowed((text_x, margin - int(2 * unit)), title, font_title, b.title_color, anchor="la", blur=8)
        if subtitle:
            shadowed((text_x, margin + line_h), subtitle, font_by, b.subtitle_color,
                     anchor="la", blur=6)

    # --- 左下：チャンネル名 ---
    shadowed((margin, H - margin), b.channel_name, b.font(int(30 * unit)),
             "#ffffff", anchor="ls", blur=6)

    # --- 右下：登録バッジ + 促進テキスト ---
    font_note = b.font(int(25 * unit))
    note_w = text_w(b.subscribe_text, font_note)
    base_y, x_right = H - margin, W - margin
    if b.subscribe_text:
        shadowed((x_right, base_y), b.subscribe_text, font_note, "#f2f4fa", anchor="rs", blur=6)
    if b.subscribe_badge:                      # 空にすると赤いバッジは出ない
        font_badge = b.font(int(23 * unit))
        badge_h = int(38 * unit)
        badge_w = text_w(b.subscribe_badge, font_badge) + int(18 * unit) * 2
        bx1 = x_right - note_w - int(14 * unit)
        by1 = base_y - badge_h + int(6 * unit)
        d.rounded_rectangle([bx1 - badge_w, by1, bx1, by1 + badge_h],
                            radius=int(badge_h / 2), fill=b.accent_color)
        d.text((bx1 - badge_w / 2, by1 + badge_h / 2), b.subscribe_badge,
               font=font_badge, fill="#ffffff", anchor="mm")

    if b.text_opacity < 1.0:                   # 文字全体の濃さ
        k = max(0.0, min(1.0, b.text_opacity))
        layer.putalpha(layer.getchannel("A").point(lambda a: int(a * k)))
    layer.save(dest, compress_level=1)
    return dest


def prepare_background(b: Brand, src: Path, dest: Path) -> Path:
    """背景を先に画面サイズへ整え、黒幕も焼き込んでおく。

    ffmpeg 側でやると、静止画でも毎フレーム拡大縮小が走って重い。
    背景を動かす設定のときは、動かす余白ぶんだけ大きめに作る。
    """
    W, H = b.width, b.height
    over = 1.06 if b.motion == "drift" else 1.0
    tw, th = int(W * over), int(H * over)
    im = Image.open(src).convert("RGB")
    k = max(tw / im.width, th / im.height)                 # 画面を埋めるcover配置
    im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
    left, top = (im.width - tw) // 2, (im.height - th) // 2
    im = im.crop((left, top, left + tw, top + th))
    if b.scrim_opacity > 0:                                # 黒幕
        im = Image.blend(im, Image.new("RGB", im.size, (0, 0, 0)), b.scrim_opacity)
    im.save(dest, compress_level=1)
    return dest


# ============================================================ 2) バー形状マスク
def draw_bar_mask(b: Brand, dest: Path) -> Path:
    """バーのすき間と（2色指定なら）グラデーションを表すマスク。
    白いバー(showfreqs)にこれを乗算するだけで“色付き＆すき間あり”のバーになる。"""
    w, h = b.strip_size
    n = b.spectrum_bars
    c0, c1 = hex_rgb(b.spectrum_colors[0]), hex_rgb(b.spectrum_colors[-1])
    mask = Image.new("RGB", (w, h), (0, 0, 0))
    d = ImageDraw.Draw(mask)
    bar_w = w / n
    gap = bar_w * b.spectrum_gap_ratio
    for i in range(n):
        t = i / max(n - 1, 1)
        color = tuple(int(c0[k] + (c1[k] - c0[k]) * t) for k in range(3))
        d.rectangle([i * bar_w + gap / 2, 0, (i + 1) * bar_w - gap / 2 - 1, h], fill=color)
    mask.save(dest, compress_level=1)
    return dest


# ============================================================ 3) 極座標変換マップ
def write_polar_maps(b: Brand, xmap: Path, ymap: Path) -> None:
    """帯状のスペクトラムを円環に貼り替えるための remap 用マップを作る。

    出力画素(x, y) ごとに「帯のどこを持ってくるか」を記録した2枚のグレースケール画像。
      角度 → 帯の横位置（低音が真上、時計回り。mirror=Trueなら左右対称）
      中心からの距離 → 帯の縦位置（円周が帯の下端＝バーの根元）
    円環の外側は範囲外の座標を書いておき、remap の fill=black で黒く埋める。
    """
    import numpy as np   # 円形のときだけ必要

    W, H = b.width, b.height
    sw, sh = b.strip_size
    r0, L = b.r_inner, b.bar_len

    y, x = np.mgrid[0:H, 0:W]
    dx, dy = x - W / 2, y - H / 2
    r = np.hypot(dx, dy)
    ang = np.mod(np.arctan2(dx, -dy), 2 * np.pi)          # 0=真上、時計回り
    u = (np.where(ang <= np.pi, ang, 2 * np.pi - ang) / np.pi) if b.circle_mirror else ang / (2 * np.pi)
    v = (r - r0) / L
    inside = (v >= 0) & (v < 1)

    OUT = 65535                                            # 範囲外＝fill色で塗られる
    mx = np.where(inside, np.clip(u * (sw - 1), 0, sw - 1), OUT).astype(np.uint16)
    my = np.where(inside, np.clip((sh - 1) * (1 - v), 0, sh - 1), OUT).astype(np.uint16)

    for arr, path in ((mx, xmap), (my, ymap)):             # 16bit PGM (P5) で書き出す
        h_, w_ = arr.shape
        with open(path, "wb") as f:
            f.write(f"P5\n{w_} {h_}\n65535\n".encode())
            f.write(arr.astype(">u2").tobytes())


# ============================================================ 4) フィルタグラフ
def build_filtergraph(b: Brand, duration: float, with_audio: bool = True,
                     op_input: int | None = None) -> str:
    """with_audio=False のときは音声出力を作らない（--preview で1枚だけ書き出すとき用）。"""
    W, H, fps = b.width, b.height, b.fps
    sw, sh = b.strip_size
    fade_out_st = max(0.0, duration - b.fade_out)

    # 背景は prepare_background() で画面サイズ・黒幕まで済ませてある。
    # ここでは動かすぶんの切り出しだけ。
    if b.motion == "drift":
        bg = (f"crop={W}:{H}:x='(in_w-out_w)/2+sin(t/9)*(in_w-out_w)/2'"
              f":y='(in_h-out_h)/2+cos(t/13)*(in_h-out_h)/2'")
    else:
        bg = "null"

    g = [
        # --- 背景レイヤー ---
        f"[0:v]{bg},setsar=1,format=rgb24[bg]",

        # --- バーの帯（spectrum.py が作ったものを入力4から受け取る）を
        #     横に引き伸ばし、マスクを乗算して色とすき間を与える ---
        f"[4:v]scale={sw}:{sh}:flags=neighbor,format=rgb24[bars]",
        "[3:v]format=rgb24[mask]",
        "[bars][mask]blend=all_mode=multiply:shortest=1,format=rgb24[strip0]",
    ]

    # 発光は帯のうちに掛ける（全画面に掛けるより画素数が6分の1以下で済む）
    if b.spectrum_glow > 0:
        g += [
            "[strip0]split=2[st_raw][st_blur]",
            f"[st_blur]gblur=sigma={b.spectrum_glow}[st_glow]",
            "[st_raw][st_glow]blend=all_mode=screen,format=rgb24[strip]",
        ]
    else:
        g += ["[strip0]null[strip]"]

    if b.is_circle:
        # --- 帯を円環に貼り替える（入力4=xmap, 5=ymap）---
        g += [
            "[5:v]format=gray16le[xmap]",
            "[6:v]format=gray16le[ymap]",
            "[strip][xmap][ymap]remap=fill=black,format=rgb24[shaped]",
        ]
    else:
        # --- 上下対称にして画面中央へ配置 ---
        g += [
            "[strip]split=2[sp_top][sp_bottom_src]",
            "[sp_bottom_src]vflip[sp_bottom]",
            "[sp_top][sp_bottom]vstack=inputs=2[stacked]",
            f"[stacked]pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,format=rgb24[shaped]",
        ]

    g += ["[shaped]null[spec]"]

    # --- 明るさをそのまま不透明度に変換して重ねる（黒い部分は完全に透明）---
    k = b.spectrum_opacity / 3.0
    g += [
        f"[spec]format=rgba,colorchannelmixer=aa=0:ar={k:.4f}:ag={k:.4f}:ab={k:.4f}[spec_a]",
        "[bg][spec_a]overlay=0:0:format=rgb:shortest=1[v_spec]",

        # --- 文字レイヤーを重ねる（OPがある間は、OP側が文字を描く）---
        "[v_spec][2:v]overlay=0:0:format=rgb:eof_action=repeat"
        + (f":enable='gte(t,{b.op_duration})'" if op_input is not None else "") + "[v_txt]",
    ]

    # --- 冒頭の演出をいちばん上に重ねる（終わったら素通し）---
    last = "v_txt"
    if op_input is not None:
        g.append(f"[v_txt][{op_input}:v]overlay=0:0:format=rgb:eof_action=pass[v_op]")
        last = "v_op"

    # --- 前後フェード（--preview のときは1枚だけなので掛けない）---
    vtail = []
    if b.fade_in > 0:
        vtail.append(f"fade=t=in:st=0:d={b.fade_in}")
    if b.fade_out > 0:
        vtail.append(f"fade=t=out:st={fade_out_st:.3f}:d={b.fade_out}")
    vtail.append("format=yuv420p" if with_audio else "format=rgb24")
    g.append(f"[{last}]" + ",".join(vtail) + "[vout]")

    if with_audio:
        atail = []
        if b.fade_in > 0:
            atail.append(f"afade=t=in:st=0:d={b.fade_in}")
        if b.fade_out > 0:
            atail.append(f"afade=t=out:st={fade_out_st:.3f}:d={b.fade_out}")
        g.append("[1:a]" + (",".join(atail) if atail else "anull") + "[aout]")

    return ";".join(g)


# ============================================================ 5) レンダリング
def render(audio: Path, bg: Path, title: str, subtitle: str, out: Path,
           brand_path: Path | None = None, dry_run: bool = False, keep_layers: bool = False,
           preview: float | None = None) -> Path:
    """preview に秒数を渡すと、その時点の1フレームだけをPNGで書き出す（設定の確認用）。"""
    b = Brand.load(brand_path)
    ffmpeg = ffmpeg_exe()
    dur = audio_duration(ffmpeg, audio)
    if preview is not None:
        out = out.with_suffix(".png")
        b.fade_in = b.fade_out = 0.0     # 1枚だけなので前後フェードは無効化する
    out.parent.mkdir(parents=True, exist_ok=True)

    text_png = out.with_suffix(".text.png")
    mask_png = out.with_suffix(".mask.png")
    xmap_pgm = out.with_suffix(".xmap.pgm")
    ymap_pgm = out.with_suffix(".ymap.pgm")
    layers = [text_png, mask_png]

    bg_png = out.with_suffix(".bg.png")
    static_png = out.with_suffix(".static.png")
    layers += [bg_png, static_png]
    prepare_background(b, bg, bg_png)
    draw_text_layer(b, title, subtitle, text_png)   # 文字だけ（OPの演出で使う）
    draw_bar_mask(b, mask_png)

    # 通常表示は「文字＋四隅の枠」。枠はOPのあとも最後まで残る
    plate = Image.open(text_png).convert("RGBA")
    if b.op_enabled:
        plate.alpha_composite(op.corner_frame(b))
    plate.save(static_png, compress_level=1)

    # --- バーの高さを、エディタと同じ計算で求める ---
    print(f"[+] 音声を解析中… ({b.spectrum_bars}本 / {b.spectrum_min_hz}〜{b.spectrum_max_hz}Hz"
          f" / FFT {b.analyser_fft_size} / 平滑化 {b.analyser_smoothing})")
    samples = spectrum.decode_mono(ffmpeg, audio)
    values = spectrum.bar_values(
        samples, spectrum.SAMPLE_RATE, b.fps,
        bars=b.spectrum_bars, min_hz=b.spectrum_min_hz, max_hz=b.spectrum_max_hz,
        gain_db=b.spectrum_gain_db, ascale=b.spectrum_ascale,
        tilt_db_oct=b.spectrum_tilt_db_oct, fft_size=b.analyser_fft_size,
        smoothing=b.analyser_smoothing)
    if preview is not None:                       # 1枚だけならその時点のものを使う
        values = values[min(len(values) - 1, max(0, int(preview * b.fps))):][:1]
    hit = float((values >= 0.999).mean()) * 100
    if hit >= 1.0:
        print(f"[!] バーの {hit:.0f}% が最大長に張り付いています。"
              f"解析ゲイン({b.spectrum_gain_db}dB)を下げるか、バーの最大長を伸ばしてください")

    sw, sh = b.strip_size
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-stats",
        "-loop", "1", "-framerate", str(b.fps), "-i", str(bg_png),    # 0: 背景（整形済み）
        "-i", str(audio),                                             # 1: 音声
        "-i", str(static_png),                                        # 2: 文字＋四隅の枠
        "-loop", "1", "-framerate", str(b.fps), "-i", str(mask_png),  # 3: バー形状マスク
        "-f", "rawvideo", "-pix_fmt", "gray",                         # 4: バーの帯（標準入力）
        "-s", f"{b.spectrum_bars}x{sh}", "-r", str(b.fps), "-i", "pipe:0",
    ]
    next_input = 5
    if b.is_circle:
        write_polar_maps(b, xmap_pgm, ymap_pgm)
        layers += [xmap_pgm, ymap_pgm]
        cmd += ["-loop", "1", "-framerate", str(b.fps), "-i", str(xmap_pgm),   # 5: xmap
                "-loop", "1", "-framerate", str(b.fps), "-i", str(ymap_pgm)]   # 6: ymap
        next_input = 7

    # --- 冒頭の演出。フレームを一度PNGに書き出して連番で読ませる ---
    op_input, op_dir = None, out.parent / (out.stem + ".op")
    if b.op_enabled and preview is None:
        n = op.render_frames(b, text_png, op_dir)
        print(f"[+] 冒頭の演出を作成しました（{b.op_duration}秒 / {n}枚）")
        cmd += ["-framerate", str(b.fps), "-i", str(op_dir / "op_%04d.png")]
        op_input = next_input
        b.fade_in = 0.0                      # OP自体が黒から始まるので二重にかけない

    cmd += ["-filter_complex",
            build_filtergraph(b, dur, with_audio=preview is None, op_input=op_input),
            "-map", "[vout]"]
    if preview is not None:
        cmd += ["-frames:v", "1", str(out)]
    else:
        cmd += [
            "-map", "[aout]",
            "-c:v", "libx264", "-preset", b.preset, "-crf", str(b.crf),
            "-pix_fmt", "yuv420p", "-r", str(b.fps),
            "-c:a", "aac", "-b:a", b.audio_bitrate, "-ar", "48000",
            "-movflags", "+faststart", "-shortest", str(out),
        ]
    if dry_run:
        print(" ".join(cmd))
        return out

    if preview is not None:
        print(f"[preview] {title} / {preview:.1f}s の1フレーム -> {out}")
    else:
        print(f"[render] {title} / {dur:.1f}s ({b.spectrum_shape}) -> {out}")

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for frame in spectrum.strip_frames(values, sh):
            proc.stdin.write(frame)
        proc.stdin.close()
    except BrokenPipeError:                       # ffmpeg 側が先に終わった/中止された
        pass
    if proc.wait() != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd)
    if not keep_layers:
        for f in layers:
            f.unlink(missing_ok=True)
        shutil.rmtree(op_dir, ignore_errors=True)
    print(f"[done] {out} ({out.stat().st_size / 1e6:.1f} MB)")
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="背景画像・音声・曲名からスペクトラム付き動画を作る")
    p.add_argument("--audio", required=True, type=Path, help="音声ファイル (wav/mp3/flac)")
    p.add_argument("--bg", required=True, type=Path, help="背景イラスト (png/jpg)")
    p.add_argument("--title", required=True, help="曲名")
    p.add_argument("--subtitle", default="", help="サブタイトル・クレジット（任意）")
    p.add_argument("-o", "--out", type=Path, default=Path("out/output.mp4"))
    p.add_argument("--brand", type=Path, default=Path(__file__).with_name("brand.json"))
    p.add_argument("--dry-run", action="store_true", help="ffmpegコマンドを表示するだけ")
    p.add_argument("--keep-layers", action="store_true", help="中間ファイルを残す（確認用）")
    p.add_argument("--preview", type=float, metavar="SEC",
                   help="その秒数の1フレームだけをPNGで書き出す（設定の確認用・数秒で終わる）")
    a = p.parse_args(argv)

    for f in (a.audio, a.bg):
        if not f.exists():
            raise SystemExit(f"ファイルがありません: {f}")
    render(a.audio, a.bg, a.title, a.subtitle, a.out, a.brand, a.dry_run, a.keep_layers, a.preview)
    return 0


if __name__ == "__main__":
    sys.exit(main())
