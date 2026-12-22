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
  1) Pillow で「文字レイヤー」と「整形済み背景」を先に PNG として描いておく
     - ffmpeg の drawtext を使わないので日本語・改行・縁取りの扱いが楽
  2) 利用可能な環境では OpenCL (GPU) で「バー描画・発光・極座標変換・背景ドリフト・
     テキスト合成・フェード」を 1 パイプラインで完結させ、対応GPUがあれば NVENC
     (h264_nvenc) でハードウェアエンコードする
  3) OpenCL / NVENC が使えない環境では、最適化済み CPU フィルタグラフ（メモリ内ループ・
     円の外接矩形 remap・ダウンサンプル発光・YUV420p合成）および libx264 へ自動フォールバックする
"""

from __future__ import annotations

import argparse
import functools
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import spectrum

# 日本語フォント候補（先に見つかったものを使う）
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",   # Debian/Ubuntu (IPAGothic)
    "/usr/share/fonts/opentype/ipafont-gothic/ipagp.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",       # macOS
    "C:/Windows/Fonts/meiryob.ttc",                           # Windows
]

# x264 preset 名から NVENC preset 名への対応表
NVENC_PRESETS = {
    "ultrafast": "p1",
    "superfast": "p1",
    "veryfast": "p2",
    "faster": "p3",
    "fast": "p3",
    "medium": "p4",
    "slow": "p5",
    "slower": "p6",
    "veryslow": "p7",
}


def hex_rgb(s: str) -> tuple[int, int, int]:
    s = s.lstrip("#")
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _escape_filter_path(path: Path) -> str:
    """ffmpeg filtergraph のオプション値用にファイルパスをエスケープする（引用符込み）。"""
    s = path.resolve().as_posix()
    s = s.replace("\\", "/").replace(":", "\\:").replace("'", "'\\\\''")
    return f"'{s}'"


def _make_cl_path(out: Path, keep_layers: bool) -> Path:
    """Windows の fopen / filtergraph で安全に開ける OpenCL カーネル用パスを返す。"""
    if keep_layers:
        return out.with_suffix(".cl")
    tmp_dir = Path(tempfile.gettempdir())
    if not str(tmp_dir).isascii():
        tmp_dir = Path(__file__).resolve().parent
    return tmp_dir / f"vm_ocl_{uuid.uuid4().hex[:12]}.cl"


# ============================================================ 設定
@dataclass
class Brand:
    """全動画で共通の“チャンネルの型”。brand.json から読み込む。"""
    # 出力
    width: int = 1920
    height: int = 1080
    fps: int = 60
    crf: int = 18
    preset: str = "medium"
    audio_bitrate: str = "320k"
    hwaccel: str = "auto"              # "auto" / "opencl" / "cpu"
    encoder: str = "auto"              # "auto" / "nvenc" / "x264"
    # 固定テキスト
    channel_name: str = "♪ My Channel"
    subscribe_text: str = "チャンネル登録・高評価よろしくお願いします！"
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
    scrim_opacity: float = 0.42        # 背景に重ねる黒幕の濃さ（文字を読みやすく）
    title_color: str = "#ffffff"
    subtitle_color: str = "#d7dbe8"
    # サムネイル（make_thumbnail.py）。一覧では小さく出るので文字は動画より大きい
    thumb_width: int = 1280            # YouTube の推奨サイズ
    thumb_height: int = 720
    thumb_align: str = "bottom-right"  # 文字の置き場所 top/middle/bottom - left/center/right
    thumb_scrim: float = 0.85          # 文字の側に寄せた黒幕の濃さ（0で無効）
    thumb_title_scale: float = 1.0     # 曲名の大きさの倍率
    thumb_title_width: float = 0.72    # 曲名を入れてよい横幅（画面幅に対する割合）
    thumb_title_lines: int = 2         # 曲名の最大行数。超えると自動で小さくなる
    thumb_rule: bool = True            # 曲名とクレジットのあいだの区切り線
    font_path: str | None = None
    motion: str = "drift"              # "drift"=背景をゆっくり動かす / "none"
    bg_fit: str = "center"             # "center"=中央切り抜き / "top"=上寄せ / "contain"=全体表示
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
    def is_white_mono(self) -> bool:
        c0, c1 = hex_rgb(self.spectrum_colors[0]), hex_rgb(self.spectrum_colors[-1])
        return c0 == (255, 255, 255) and c1 == (255, 255, 255)

    @property
    def r_inner(self) -> float:
        return self.circle_inner_ratio * self.height

    @property
    def bar_len(self) -> float:
        return self.circle_bar_ratio * self.height

    @property
    def circle_box(self) -> tuple[int, int, int, int]:
        """円形スペクトラムの外接矩形 (ox, oy, box_w, box_h)。偶数アライメント済み。"""
        r_out = int(math.ceil(self.r_inner + self.bar_len)) + 2
        box_w = min(self.width, (r_out * 2 + 1) // 2 * 2)
        box_h = min(self.height, (r_out * 2 + 1) // 2 * 2)
        ox = ((self.width - box_w) // 2) // 2 * 2
        oy = ((self.height - box_h) // 2) // 2 * 2
        return ox, oy, box_w, box_h

    @property
    def strip_size(self) -> tuple[int, int]:
        """スペクトラム帯の基準サイズ。円形のときは“円周を伸ばした帯”になる。"""
        if self.is_circle:
            circumference = math.pi * (self.r_inner + self.bar_len) * (1 if self.circle_mirror else 2)
            return int(circumference) // 2 * 2, int(self.bar_len) // 2 * 2
        return (int(self.width * self.bar_width_ratio) // 2 * 2,
                int(self.height * self.bar_height_ratio) // 2 * 2)


# ============================================================ ffmpeg / ハードウェア検出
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


@functools.lru_cache(maxsize=4)
def detect_opencl_device(ffmpeg: str) -> str | None:
    """ffmpeg で OpenCL (program_opencl) が利用可能か調べ、デバイス指定文字列を返す。"""
    flt = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True,
                         encoding="utf-8", errors="replace")
    if "program_opencl" not in flt.stdout:
        return None
    for spec in ("ocl:0", "ocl"):
        p = subprocess.run(
            [ffmpeg, "-hide_banner", "-v", "error",
             "-init_hw_device", f"opencl={spec}", "-filter_hw_device", "ocl",
             "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.05:r=30",
             "-frames:v", "1", "-vf", "format=rgba,hwupload,hwdownload,format=rgba",
             "-f", "null", "-"],
            capture_output=True)
        if p.returncode == 0:
            return spec
    return None


@functools.lru_cache(maxsize=4)
def detect_nvenc(ffmpeg: str) -> bool:
    """ffmpeg で h264_nvenc が実機GPU上で動作するか確認する。"""
    p = subprocess.run(
        [ffmpeg, "-hide_banner", "-v", "error",
         "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.05:r=30",
         "-frames:v", "1", "-c:v", "h264_nvenc", "-f", "null", "-"],
        capture_output=True)
    return p.returncode == 0


def audio_duration(ffmpeg: str, audio: Path) -> float:
    """ffprobe が無い環境でも動くよう、ffmpeg の標準エラー出力から尺を読む。"""
    proc = subprocess.run([ffmpeg, "-hide_banner", "-i", str(audio)], capture_output=True,
                          encoding="utf-8", errors="replace")   # Windows の cp932 対策
    m = re.search(r"Duration:\s*(\d+):(\d\d):(\d\d\.\d+)", proc.stderr)
    if not m:
        raise SystemExit(f"音声の長さを取得できません: {audio}")
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


# ============================================================ 1) 文字・背景レイヤー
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

    margin = int(52 * unit)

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

    # --- 右下：登録を促す文言（バッジは出さない） ---
    if b.subscribe_text:
        shadowed((W - margin, H - margin), b.subscribe_text, b.font(int(25 * unit)),
                 "#f2f4fa", anchor="rs", blur=6)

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
    full = im
    im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
    left, top = (im.width - tw) // 2, (im.height - th) // 2
    if b.bg_fit == "top":
        top = 0
    im = im.crop((left, top, left + tw, top + th))
    if b.bg_fit == "contain":          # ぼかした背景の中央に画像全体を配置
        im = im.filter(ImageFilter.GaussianBlur(H / 36))
        fw, fh = 2 * W - tw, 2 * H - th                    # drift で動いても欠けない範囲
        k = min(fw / full.width, fh / full.height)
        fg = full.resize((max(1, round(full.width * k)), max(1, round(full.height * k))), Image.LANCZOS)
        im.paste(fg, ((tw - fg.width) // 2, (th - fg.height) // 2))
    if b.scrim_opacity > 0:                                # 黒幕
        im = Image.blend(im, Image.new("RGB", im.size, (0, 0, 0)), b.scrim_opacity)
    im.save(dest, compress_level=1)
    return dest


# ============================================================ 2) GPU (OpenCL) パイプライン
def _glow_downsample_factor(sigma: float) -> int:
    if sigma >= 8.0:
        return 4
    if sigma >= 3.0:
        return 2
    return 1


def write_opencl_kernel(b: Brand, duration: float, dest: Path) -> tuple[int, int]:
    """全合成を GPU 上で完結させる OpenCL カーネルを書き出す。戻り値は (glow_w, glow_h)。"""
    sw, sh = b.strip_size
    has_glow = b.spectrum_glow > 0
    ds = _glow_downsample_factor(b.spectrum_glow) if has_glow else 1
    gw = max(64, (sw // ds) // 2 * 2)
    gh = max(32, (sh // ds) // 2 * 2)
    sig_x = max(0.5, b.spectrum_glow * (gw / max(sw, 1)))
    sig_y = max(0.5, b.spectrum_glow * (gh / max(sh, 1)))
    rad_x = max(1, int(math.ceil(sig_x * 3.0)))
    rad_y = max(1, int(math.ceil(sig_y * 3.0)))

    c0 = [x / 255.0 for x in hex_rgb(b.spectrum_colors[0])]
    c1 = [x / 255.0 for x in hex_rgb(b.spectrum_colors[-1])]

    bar_x0 = (b.width - sw) // 2
    bar_y0 = (b.height - 2 * sh) // 2
    fade_out_st = max(0.0, duration - b.fade_out)

    src = f"""
#define N_BARS {b.spectrum_bars}
#define GAP_RATIO {b.spectrum_gap_ratio:.6f}f
#define STRIP_W {sw}
#define STRIP_H {sh}
#define GLOW_W {gw}
#define GLOW_H {gh}
#define GLOW_SUB {min(4, max(2, ds))}
#define SIG_X {sig_x:.6f}f
#define SIG_Y {sig_y:.6f}f
#define RAD_X {rad_x}
#define RAD_Y {rad_y}
#define HAS_GLOW {1 if has_glow else 0}
#define IS_CIRCLE {1 if b.is_circle else 0}
#define CIRCLE_MIRROR {1 if b.circle_mirror else 0}
#define R_INNER {b.r_inner:.6f}f
#define BAR_LEN {b.bar_len:.6f}f
#define BAR_X0 {bar_x0}
#define BAR_Y0 {bar_y0}
#define OPACITY {b.spectrum_opacity:.6f}f
#define DRIFT {1 if b.motion == "drift" else 0}
#define FPS {float(b.fps):.6f}f
#define FADE_IN {float(b.fade_in):.6f}f
#define FADE_OUT {float(b.fade_out):.6f}f
#define FADE_OUT_ST {fade_out_st:.6f}f
#define C0 (float3)({c0[0]:.6f}f, {c0[1]:.6f}f, {c0[2]:.6f}f)
#define C1 (float3)({c1[0]:.6f}f, {c1[1]:.6f}f, {c1[2]:.6f}f)

inline float get_bar_h(__read_only image2d_t bars_img, int idx) {{
    const sampler_t smp = CLK_NORMALIZED_COORDS_FALSE | CLK_ADDRESS_CLAMP_TO_EDGE | CLK_FILTER_NEAREST;
    float4 p = read_imagef(bars_img, smp, (int2)(clamp(idx, 0, N_BARS - 1), 0));
    return (p.x * 65280.0f + p.y * 255.0f) * (1.0f / 65535.0f);
}}

inline float3 eval_strip0(__read_only image2d_t bars_img, float u, float v) {{
    float x = u * (float)N_BARS;
    int bi = clamp((int)floor(x), 0, N_BARS - 1);
    float f = x - (float)bi;
    float half_gap = GAP_RATIO * 0.5f;
    if (f < half_gap || f > 1.0f - half_gap) return (float3)(0.0f);
    float h = get_bar_h(bars_img, bi);
    if (v >= h) return (float3)(0.0f);
    float t = (N_BARS > 1) ? ((float)bi / (float)(N_BARS - 1)) : 0.0f;
    return mix(C0, C1, t);
}}

#if HAS_GLOW
__kernel void glow_h(
    __write_only image2d_t dst,
    unsigned int index,
    __read_only image2d_t bars_img)
{{
    int2 loc = (int2)(get_global_id(0), get_global_id(1));
    if (loc.x >= GLOW_W || loc.y >= GLOW_H) return;

    float v = 1.0f - ((float)loc.y + 0.5f) / (float)GLOW_H;
    float inv2s2 = 0.5f / (SIG_X * SIG_X);
    float3 acc = (float3)(0.0f);
    float wsum = 0.0f;
    float inv_sub = 1.0f / (float)GLOW_SUB;
    for (int dx = -RAD_X; dx <= RAD_X; dx++) {{
        int sx = loc.x + dx;
        if (sx < 0 || sx >= GLOW_W) continue;
        float w = exp(-(float)(dx * dx) * inv2s2);
        float3 c = (float3)(0.0f);
        for (int s = 0; s < GLOW_SUB; s++) {{
            float u = ((float)sx + ((float)s + 0.5f) * inv_sub) / (float)GLOW_W;
            c += eval_strip0(bars_img, u, v);
        }}
        acc += (c * inv_sub) * w;
        wsum += w;
    }}
    write_imagef(dst, loc, (float4)(acc / max(wsum, 1e-6f), 1.0f));
}}

__kernel void glow_v(
    __write_only image2d_t dst,
    unsigned int index,
    __read_only image2d_t src)
{{
    const sampler_t smp = CLK_NORMALIZED_COORDS_FALSE | CLK_ADDRESS_CLAMP_TO_EDGE | CLK_FILTER_NEAREST;
    int2 loc = (int2)(get_global_id(0), get_global_id(1));
    if (loc.x >= GLOW_W || loc.y >= GLOW_H) return;
    float inv2s2 = 0.5f / (SIG_Y * SIG_Y);
    float3 acc = (float3)(0.0f);
    float wsum = 0.0f;
    for (int dy = -RAD_Y; dy <= RAD_Y; dy++) {{
        int sy = loc.y + dy;
        if (sy < 0 || sy >= GLOW_H) continue;
        float w = exp(-(float)(dy * dy) * inv2s2);
        acc += read_imagef(src, smp, (int2)(loc.x, sy)).xyz * w;
        wsum += w;
    }}
    write_imagef(dst, loc, (float4)(acc / max(wsum, 1e-6f), 1.0f));
}}
#endif

__kernel void composite(
    __write_only image2d_t dst,
    unsigned int index,
    __read_only image2d_t bars_img,
#if HAS_GLOW
    __read_only image2d_t glow_img,
#endif
    __read_only image2d_t bg,
    __read_only image2d_t txt)
{{
    const sampler_t smp_near = CLK_NORMALIZED_COORDS_FALSE | CLK_ADDRESS_CLAMP_TO_EDGE | CLK_FILTER_NEAREST;
#if HAS_GLOW
    const sampler_t smp_lin  = CLK_NORMALIZED_COORDS_FALSE | CLK_ADDRESS_CLAMP_TO_EDGE | CLK_FILTER_LINEAR;
#endif
    int2 loc = (int2)(get_global_id(0), get_global_id(1));
    int2 dim = get_image_dim(dst);
    if (loc.x >= dim.x || loc.y >= dim.y) return;

    float t = (float)index / FPS;
#if DRIFT
    int2 bg_dim = get_image_dim(bg);
    float mx = (float)(bg_dim.x - dim.x) * 0.5f;
    float my = (float)(bg_dim.y - dim.y) * 0.5f;
    int ox = (int)rint(mx + sin(t / 9.0f) * mx);
    int oy = (int)rint(my + cos(t / 13.0f) * my);
    float3 col = read_imagef(bg, smp_near, (int2)(loc.x + ox, loc.y + oy)).xyz;
#else
    float3 col = read_imagef(bg, smp_near, loc).xyz;
#endif

    int inside = 0;
    float u = 0.0f;
    float v = 0.0f;
#if IS_CIRCLE
    float dx = (float)loc.x - (float)dim.x * 0.5f;
    float dy = (float)loc.y - (float)dim.y * 0.5f;
    float r = hypot(dx, dy);
    v = (r - R_INNER) / BAR_LEN;
    if (v >= 0.0f && v < 1.0f) {{
        float ang = atan2(dx, -dy);
        if (ang < 0.0f) ang += 6.28318530718f;
#if CIRCLE_MIRROR
        u = (ang <= 3.14159265359f ? ang : (6.28318530718f - ang)) * 0.31830988618f;
#else
        u = ang * 0.15915494309f;
#endif
        inside = 1;
    }}
#else
    int bx = loc.x - BAR_X0;
    int by = loc.y - BAR_Y0;
    if (bx >= 0 && bx < STRIP_W && by >= 0 && by < STRIP_H * 2) {{
        u = ((float)bx + 0.5f) / (float)STRIP_W;
        if (by < STRIP_H) {{
            v = ((float)(STRIP_H - 1 - by) + 0.5f) / (float)STRIP_H;
        }} else {{
            v = ((float)(by - STRIP_H) + 0.5f) / (float)STRIP_H;
        }}
        inside = 1;
    }}
#endif

    if (inside) {{
        float3 raw = eval_strip0(bars_img, u, v);
#if HAS_GLOW
        float gx = u * (float)(GLOW_W - 1) + 0.5f;
        float gy = (1.0f - v) * (float)(GLOW_H - 1) + 0.5f;
        float3 glw = read_imagef(glow_img, smp_lin, (float2)(gx, gy)).xyz;
        float3 sp = raw + glw - raw * glw;
#else
        float3 sp = raw;
#endif
        float a = (sp.x + sp.y + sp.z) * (OPACITY / 3.0f);
        col = col * (1.0f - a) + sp * a;
    }}

    float4 tx = read_imagef(txt, smp_near, loc);
    col = col * (1.0f - tx.w) + tx.xyz * tx.w;

    float fade = 1.0f;
    if (FADE_IN > 0.0f && t < FADE_IN) fade = min(fade, max(0.0f, t / FADE_IN));
    if (FADE_OUT > 0.0f && t > FADE_OUT_ST) fade = min(fade, max(0.0f, (FADE_OUT_ST + FADE_OUT - t) / FADE_OUT));
    col *= fade;

    write_imagef(dst, loc, (float4)(col, 1.0f));
}}
"""
    dest.write_text(src, encoding="utf-8")
    return gw, gh


def build_opencl_filtergraph(b: Brand, duration: float, cl_file: Path,
                             glow_size: tuple[int, int], *,
                             with_audio: bool = True, direct_nvenc_rgba: bool = False) -> str:
    """OpenCL GPU パイプライン用フィルタグラフ。
    入力: 0=bg, 1=audio, 2=text, 3=bars(tiny rgba)
    """
    W, H = b.width, b.height
    gw, gh = glow_size
    cl_path = _escape_filter_path(cl_file)
    fade_out_st = max(0.0, duration - b.fade_out)

    g = [
        "[0:v]format=rgba,hwupload[bg_cl]",
        "[2:v]format=rgba,hwupload[tx_cl]",
    ]
    if b.spectrum_glow > 0:
        g += [
            "[3:v]hwupload,split=2[b1][b2]",
            (f"[b1]program_opencl=source={cl_path}:kernel=glow_h:inputs=1:size={gw}x{gh},"
             f"program_opencl=source={cl_path}:kernel=glow_v:inputs=1:size={gw}x{gh}[glow]"),
            f"[b2][glow][bg_cl][tx_cl]program_opencl=source={cl_path}:kernel=composite:inputs=4:size={W}x{H}[v_cl]",
        ]
    else:
        g += [
            "[3:v]hwupload[b2]",
            f"[b2][bg_cl][tx_cl]program_opencl=source={cl_path}:kernel=composite:inputs=3:size={W}x{H}[v_cl]",
        ]

    if not with_audio:
        g.append("[v_cl]hwdownload,format=rgba,format=rgb24[vout]")
    elif direct_nvenc_rgba:
        # NVENC は RGBA を直接受け取って GPU 側で yuv420p に変換するため CPU 色空間変換が不要
        g.append("[v_cl]hwdownload,format=rgba[vout]")
    else:
        g.append("[v_cl]hwdownload,format=rgba,format=yuv420p[vout]")

    if with_audio:
        atail = []
        if b.fade_in > 0:
            atail.append(f"afade=t=in:st=0:d={b.fade_in}")
        if b.fade_out > 0:
            atail.append(f"afade=t=out:st={fade_out_st:.3f}:d={b.fade_out}")
        g.append("[1:a]" + (",".join(atail) if atail else "anull") + "[aout]")

    return ";".join(g)


# ============================================================ 3) CPU 最適化パイプライン（フォールバック）
def draw_bar_mask(b: Brand, dest: Path, *, gray: bool = False) -> Path:
    """バーのすき間と（2色指定なら）グラデーションを表すマスク。"""
    w, h = b.strip_size
    n = b.spectrum_bars
    if gray:
        mask = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(mask)
        bar_w = w / n
        gap = bar_w * b.spectrum_gap_ratio
        for i in range(n):
            d.rectangle([i * bar_w + gap / 2, 0, (i + 1) * bar_w - gap / 2 - 1, h], fill=255)
    else:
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


def write_polar_maps(b: Brand, xmap: Path, ymap: Path, *, cropped: bool = True) -> None:
    """帯状のスペクトラムを円環に貼り替えるための remap 用マップを作る。

    cropped=True のときは円の外接矩形だけを生成し、remap と overlay の画素数を約半分に削減する。
    """
    import numpy as np

    W, H = b.width, b.height
    sw, sh = b.strip_size
    r0, L = b.r_inner, b.bar_len

    if cropped:
        ox, oy, bw, bh = b.circle_box
        y, x = np.mgrid[oy:oy + bh, ox:ox + bw]
    else:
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


def _write_uv128_pgm(width: int, height: int, dest: Path) -> Path:
    """mergeplanes 用の定数 U/V (=128) グレースケール画像を書き出す。"""
    import numpy as np
    arr = np.full((height, width), 128, dtype=np.uint8)
    with open(dest, "wb") as f:
        f.write(f"P5\n{width} {height}\n255\n".encode())
        f.write(arr.tobytes())
    return dest


def build_filtergraph(b: Brand, duration: float, with_audio: bool = True,
                      *, use_mono_fast: bool = False) -> str:
    """最適化済み CPU フィルタグラフを構築する。

    - 静止画入力は `-loop 1` ではなくメモリ内 `loop=-1:size=1:start=0` でキャッシュ
    - 円形 remap は外接矩形サイズのみ、横一列 bar も pad せずそのまま中央へ overlay
    - 発光 (gblur) はダウンサンプル経由で計算量を 1/16〜1/64 に削減
    - MP4 出力時は YUV420p ネイティブ合成で毎フレームの RGB→YUV 変換を排除
    """
    W, H, fps = b.width, b.height, b.fps
    sw, sh = b.strip_size
    fade_out_st = max(0.0, duration - b.fade_out)
    loop_mem = f"loop=-1:size=1:start=0,setpts=N/{fps}/TB"
    yuv_mode = with_audio  # preview (PNG) は RGB 合成、動画出力は YUV420p ネイティブ合成

    if b.motion == "drift":
        bg_op = (f"crop={W}:{H}:x='(in_w-out_w)/2+sin(t/9)*(in_w-out_w)/2'"
                 f":y='(in_h-out_h)/2+cos(t/13)*(in_h-out_h)/2'")
    else:
        bg_op = "null"

    bg_fmt = "yuv420p" if yuv_mode else "rgb24"
    g = [f"[0:v]format={bg_fmt},{loop_mem},{bg_op},setsar=1[bg]"]

    # --- バーの帯（モノクロ白高速パス vs カラーパス）---
    if use_mono_fast and yuv_mode:
        g += [
            f"[4:v]scale={sw}:{sh}:flags=neighbor[bars]",
            f"[3:v]format=gray,{loop_mem}[mask]",
            "[bars][mask]blend=all_mode=multiply:shortest=1[strip0]",
        ]
        if b.spectrum_glow > 0:
            ds = _glow_downsample_factor(b.spectrum_glow)
            if ds > 1:
                dw, dh = max(32, (sw // ds) // 2 * 2), max(16, (sh // ds) // 2 * 2)
                g += [
                    "[strip0]split=2[st_raw][st_b0]",
                    f"[st_b0]scale={dw}:{dh}:flags=area,gblur=sigma={b.spectrum_glow / ds:.3f},scale={sw}:{sh}:flags=bilinear[st_glow]",
                    "[st_raw][st_glow]blend=all_mode=screen[strip]",
                ]
            else:
                g += [
                    "[strip0]split=2[st_raw][st_blur]",
                    f"[st_blur]gblur=sigma={b.spectrum_glow}[st_glow]",
                    "[st_raw][st_glow]blend=all_mode=screen[strip]",
                ]
        else:
            g += ["[strip0]null[strip]"]

        if b.is_circle:
            ox, oy, _, _ = b.circle_box
            uv_idx = 7
            g += [
                f"[5:v]format=gray16le,{loop_mem}[xmap]",
                f"[6:v]format=gray16le,{loop_mem}[ymap]",
                "[strip][xmap][ymap]remap=fill=black[shaped]",
            ]
        else:
            ox = ((W - sw) // 2) // 2 * 2
            oy = ((H - 2 * sh) // 2) // 2 * 2
            uv_idx = 5
            g += [
                "[strip]split=2[sp_top][sp_bottom_src]",
                "[sp_bottom_src]vflip[sp_bottom]",
                "[sp_top][sp_bottom]vstack=inputs=2[shaped]",
            ]

        g += [
            "[shaped]split=2[sy0][sa0]",
            "[sy0]lut=y='16+val*219/255'[sy]",
            f"[sa0]lut=y='val*{b.spectrum_opacity:.4f}'[sa]",
            f"[{uv_idx}:v]format=gray,{loop_mem},split=2[su][sv]",
            "[sy][su][sv][sa]mergeplanes=0x00102030:yuva420p[spec_a]",
            f"[bg][spec_a]overlay={ox}:{oy}:shortest=1[v_spec]",
            "[2:v]format=yuva420p[txt]",
            "[v_spec][txt]overlay=0:0:eof_action=repeat[v_txt]",
        ]
    else:
        g += [
            f"[4:v]scale={sw}:{sh}:flags=neighbor,format=rgb24[bars]",
            f"[3:v]format=rgb24,{loop_mem}[mask]",
            "[bars][mask]blend=all_mode=multiply:shortest=1,format=rgb24[strip0]",
        ]
        if b.spectrum_glow > 0:
            ds = _glow_downsample_factor(b.spectrum_glow)
            if ds > 1:
                dw, dh = max(32, (sw // ds) // 2 * 2), max(16, (sh // ds) // 2 * 2)
                g += [
                    "[strip0]split=2[st_raw][st_b0]",
                    f"[st_b0]scale={dw}:{dh}:flags=area,gblur=sigma={b.spectrum_glow / ds:.3f},scale={sw}:{sh}:flags=bilinear[st_glow]",
                    "[st_raw][st_glow]blend=all_mode=screen,format=rgb24[strip]",
                ]
            else:
                g += [
                    "[strip0]split=2[st_raw][st_blur]",
                    f"[st_blur]gblur=sigma={b.spectrum_glow}[st_glow]",
                    "[st_raw][st_glow]blend=all_mode=screen,format=rgb24[strip]",
                ]
        else:
            g += ["[strip0]null[strip]"]

        if b.is_circle:
            ox, oy, _, _ = b.circle_box
            g += [
                f"[5:v]format=gray16le,{loop_mem}[xmap]",
                f"[6:v]format=gray16le,{loop_mem}[ymap]",
                "[strip][xmap][ymap]remap=fill=black,format=rgb24[shaped]",
            ]
        else:
            ox = (W - sw) // 2
            oy = (H - 2 * sh) // 2
            if yuv_mode:
                ox = ox // 2 * 2
                oy = oy // 2 * 2
            g += [
                "[strip]split=2[sp_top][sp_bottom_src]",
                "[sp_bottom_src]vflip[sp_bottom]",
                "[sp_top][sp_bottom]vstack=inputs=2[shaped]",
            ]

        k = b.spectrum_opacity / 3.0
        if yuv_mode:
            g += [
                f"[shaped]format=rgba,colorchannelmixer=aa=0:ar={k:.4f}:ag={k:.4f}:ab={k:.4f},format=yuva420p[spec_a]",
                f"[bg][spec_a]overlay={ox}:{oy}:shortest=1[v_spec]",
                "[2:v]format=yuva420p[txt]",
                "[v_spec][txt]overlay=0:0:eof_action=repeat[v_txt]",
            ]
        else:
            g += [
                f"[shaped]format=rgba,colorchannelmixer=aa=0:ar={k:.4f}:ag={k:.4f}:ab={k:.4f}[spec_a]",
                f"[bg][spec_a]overlay={ox}:{oy}:format=rgb:shortest=1[v_spec]",
                "[v_spec][2:v]overlay=0:0:format=rgb:eof_action=repeat[v_txt]",
            ]

    # --- 前後フェード（--preview のときは1枚だけなので掛けない）---
    vtail = []
    if b.fade_in > 0:
        vtail.append(f"fade=t=in:st=0:d={b.fade_in}")
    if b.fade_out > 0:
        vtail.append(f"fade=t=out:st={fade_out_st:.3f}:d={b.fade_out}")
    if not yuv_mode:
        vtail.append("format=rgb24")
    elif not vtail:
        vtail.append("null")
    g.append("[v_txt]" + ",".join(vtail) + "[vout]")

    if with_audio:
        atail = []
        if b.fade_in > 0:
            atail.append(f"afade=t=in:st=0:d={b.fade_in}")
        if b.fade_out > 0:
            atail.append(f"afade=t=out:st={fade_out_st:.3f}:d={b.fade_out}")
        g.append("[1:a]" + (",".join(atail) if atail else "anull") + "[aout]")

    return ";".join(g)


def _video_encoder_args(b: Brand, use_nvenc: bool, direct_rgba: bool = False) -> list[str]:
    if use_nvenc:
        nv_preset = b.preset if re.fullmatch(r"p[1-7]", b.preset) else NVENC_PRESETS.get(b.preset, "p4")
        cq = max(1, min(51, int(b.crf) + 1))
        args = [
            "-c:v", "h264_nvenc", "-preset", nv_preset,
            "-rc", "vbr", "-cq", str(cq), "-b:v", "0",
            "-profile:v", "high", "-r", str(b.fps),
        ]
        if not direct_rgba:
            args += ["-pix_fmt", "yuv420p"]
        return args
    return [
        "-c:v", "libx264", "-preset", b.preset, "-crf", str(b.crf),
        "-pix_fmt", "yuv420p", "-r", str(b.fps),
    ]


# ============================================================ 4) レンダリング
def render(audio: Path, bg: Path, title: str, subtitle: str, out: Path,
           brand_path: Path | None = None, dry_run: bool = False, keep_layers: bool = False,
           preview: float | None = None, hwaccel: str | None = None,
           encoder: str | None = None) -> Path:
    """preview に秒数を渡すと、その時点の1フレームだけをPNGで書き出す（設定の確認用）。"""
    b = Brand.load(brand_path)
    if hwaccel is not None:
        b.hwaccel = hwaccel
    if encoder is not None:
        b.encoder = encoder

    ffmpeg = ffmpeg_exe()
    dur = audio_duration(ffmpeg, audio)
    if preview is not None:
        out = out.with_suffix(".png")
        b.fade_in = b.fade_out = 0.0     # 1枚だけなので前後フェードは無効化する
    out.parent.mkdir(parents=True, exist_ok=True)

    # ハードウェア経路の決定
    ocl_dev: str | None = None
    if b.hwaccel == "opencl":
        ocl_dev = detect_opencl_device(ffmpeg) or "ocl:0"
    elif b.hwaccel == "auto":
        ocl_dev = detect_opencl_device(ffmpeg)

    if b.encoder == "nvenc":
        use_nvenc = True
    elif b.encoder == "x264":
        use_nvenc = False
    else:
        use_nvenc = detect_nvenc(ffmpeg)

    use_opencl = ocl_dev is not None

    text_png = out.with_suffix(".text.png")
    bg_png = out.with_suffix(".bg.png")
    layers: list[Path] = [bg_png, text_png]

    prepare_background(b, bg, bg_png)
    draw_text_layer(b, title, subtitle, text_png)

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
    if use_opencl:
        cl_file = _make_cl_path(out, keep_layers)
        glow_size = write_opencl_kernel(b, dur, cl_file)
        layers.append(cl_file)

        bw = (b.spectrum_bars + 1) // 2 * 2
        direct_rgba = (preview is None) and use_nvenc
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-stats",
            "-init_hw_device", f"opencl={ocl_dev}", "-filter_hw_device", "ocl",
            "-framerate", str(b.fps), "-i", str(bg_png),                  # 0: 背景（1枚のみGPUへ）
            "-i", str(audio),                                             # 1: 音声
            "-framerate", str(b.fps), "-i", str(text_png),                # 2: 文字（1枚のみGPUへ）
            "-f", "rawvideo", "-pix_fmt", "rgba",                         # 3: バー高さ配列
            "-s", f"{bw}x2", "-r", str(b.fps), "-i", "pipe:0",
        ]
        fg = build_opencl_filtergraph(
            b, dur, cl_file, glow_size,
            with_audio=preview is None, direct_nvenc_rgba=direct_rgba)
        frame_iter = spectrum.bar_height_frames(values)
        backend_label = f"OpenCL + {'h264_nvenc' if use_nvenc else 'libx264'}"
    else:
        mask_png = out.with_suffix(".mask.png")
        use_mono_fast = (preview is None) and b.is_white_mono
        draw_bar_mask(b, mask_png, gray=use_mono_fast)
        layers.append(mask_png)

        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-stats",
            "-framerate", str(b.fps), "-i", str(bg_png),                  # 0: 背景（メモリ内ループ）
            "-i", str(audio),                                             # 1: 音声
            "-i", str(text_png),                                          # 2: 文字レイヤー
            "-framerate", str(b.fps), "-i", str(mask_png),                # 3: バー形状マスク
            "-f", "rawvideo", "-pix_fmt", "gray",                         # 4: バーの帯（標準入力）
            "-s", f"{b.spectrum_bars}x{sh}", "-r", str(b.fps), "-i", "pipe:0",
        ]
        if b.is_circle:
            xmap_pgm = out.with_suffix(".xmap.pgm")
            ymap_pgm = out.with_suffix(".ymap.pgm")
            write_polar_maps(b, xmap_pgm, ymap_pgm, cropped=True)
            layers += [xmap_pgm, ymap_pgm]
            cmd += ["-framerate", str(b.fps), "-i", str(xmap_pgm),        # 5: xmap
                    "-framerate", str(b.fps), "-i", str(ymap_pgm)]        # 6: ymap
        if use_mono_fast:
            uv_pgm = out.with_suffix(".uv128.pgm")
            if b.is_circle:
                _, _, box_w, box_h = b.circle_box
            else:
                box_w, box_h = sw, 2 * sh
            _write_uv128_pgm(box_w // 2, box_h // 2, uv_pgm)
            layers.append(uv_pgm)
            cmd += ["-framerate", str(b.fps), "-i", str(uv_pgm)]          # 5 or 7: 定数UV

        fg = build_filtergraph(b, dur, with_audio=preview is None, use_mono_fast=use_mono_fast)
        frame_iter = spectrum.strip_frames(values, sh)
        direct_rgba = False
        backend_label = f"CPU + {'h264_nvenc' if use_nvenc else 'libx264'}"

    cmd += ["-filter_complex", fg, "-map", "[vout]"]
    if preview is not None:
        cmd += ["-frames:v", "1", str(out)]
    else:
        cmd += [
            "-map", "[aout]",
            *_video_encoder_args(b, use_nvenc, direct_rgba=direct_rgba),
            "-c:a", "aac", "-b:a", b.audio_bitrate, "-ar", "48000",
            "-movflags", "+faststart", "-shortest", str(out),
        ]

    if dry_run:
        print(" ".join(cmd))
        if not keep_layers:
            for f in layers:
                f.unlink(missing_ok=True)
        return out

    if preview is not None:
        print(f"[preview] {title} / {preview:.1f}s の1フレーム -> {out}")
    else:
        print(f"[render] {title} / {dur:.1f}s ({b.spectrum_shape}, {backend_label}) -> {out}")

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        try:
            for frame in frame_iter:
                proc.stdin.write(frame)
            proc.stdin.close()
        except OSError:                           # ffmpeg の先行終了（Windows は EINVAL）
            pass
        if proc.wait() != 0:
            raise subprocess.CalledProcessError(proc.returncode, cmd)
    finally:
        if not keep_layers:
            for f in layers:
                f.unlink(missing_ok=True)
    print(f"[done] {out} ({out.stat().st_size / 1e6:.1f} MB)")
    return out


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # 出力先がパイプの場合の cp932 対策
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
    p.add_argument("--hwaccel", choices=("auto", "opencl", "cpu"), default=None,
                   help="合成バックエンド（既定: auto = OpenCL優先、非対応時はCPU最適化）")
    p.add_argument("--encoder", choices=("auto", "nvenc", "x264"), default=None,
                   help="動画エンコーダ（既定: auto = NVENC優先、非対応時はlibx264）")
    a = p.parse_args(argv)

    for f in (a.audio, a.bg):
        if not f.exists():
            raise SystemExit(f"ファイルがありません: {f}")
    render(a.audio, a.bg, a.title, a.subtitle, a.out, a.brand, a.dry_run, a.keep_layers,
           a.preview, a.hwaccel, a.encoder)
    return 0


if __name__ == "__main__":
    sys.exit(main())
