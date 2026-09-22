#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_thumbnail.py -- 背景イラストに曲名を乗せたサムネイル画像を1枚作る。

    python3 make_thumbnail.py --bg cover.png --title "夜明けのまえに" \
                              --subtitle "Music by AI × Kotaro" -o thumbnail.png

    # media/ の全トラックぶんをまとめて作り直す
    python3 make_thumbnail.py --all

動画と同じ brand.json を読むので、フォント・文字色・チャンネル名は
チャンネル全体で揃う。ただしサムネイルは一覧で小さく表示されるため、
文字は動画の隅に出すものよりずっと大きく、9か所から選んだ位置に固めて置く
（brand.json の thumb_align、既定は右下）。

背景の明るさに負けないよう、文字が乗る範囲に合わせた黒幕をぼかして
重ねてから描く（黒幕も文字を置いた側に寄る）。YouTube のサムネイルとしてそのまま使える。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from make_video import Brand

# YouTube のサムネイル上限（これを超えるとアップロードを受け付けない）
MAX_BYTES = 2 * 1024 * 1024

# 曲ごとの上書きを入れておくファイル。無ければ曲名と brand.json をそのまま使う。
SPEC_NAME = "thumb.json"

# サムネ画面から変えられる見た目の項目（brand.json の同名の値を上書きする）
LOOK_KEYS = ("thumb_align", "thumb_scrim", "thumb_title_scale",
             "thumb_title_width", "thumb_title_lines", "thumb_rule")

# 行頭に置きたくない文字（簡易的な禁則処理）
NO_LINE_START = "、。，．,.!?！？」』）］｝〉》”’:;・ー"


def cover_fit(im: Image.Image, w: int, h: int) -> Image.Image:
    """画面いっぱいに切り抜いて配置する（アスペクト比は保つ）。"""
    k = max(w / im.width, h / im.height)
    im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
    left, top = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((left, top, left + w, top + h))


def _axis(t: np.ndarray, side: str) -> np.ndarray:
    """0〜1 の座標を「文字を置いた側ほど大きい値」に読み替える。"""
    if side in ("bottom", "right"):
        return t
    if side in ("top", "left"):
        return 1.0 - t
    return 1.0 - np.abs(2.0 * t - 1.0)      # 中央。真ん中が山になる


def scrim(im: Image.Image, strength: float, block: tuple[int, int, int, int],
          valign: str, halign: str) -> Image.Image:
    """文字が背景に負けないように黒幕を重ねる。

    2枚を足し合わせている。
      1) 文字を置いた側ほど濃くなるグラデーション … 画面全体の締まりを出す
      2) 文字が乗る範囲をぼかしたもの             … 明るいイラストでも白文字が確実に読める
    (2) だけだと四角い板に見えるので、半径いっぱいにぼかして (1) になじませる。
    背景の明るさに関係なく効かせたいので、ここは幾何だけで決めている。
    """
    if strength <= 0:
        return im
    w, h = im.size
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]   # 0=上 1=下
    xx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]   # 0=左 1=右
    v, hz = _axis(yy, valign), _axis(xx, halign)
    grad = (v ** 2.4) * 0.42 + (v ** 1.4) * (hz ** 1.6) * 0.80

    x0, y0, x1, y1 = block
    pad = int(h * 0.04)
    blur = int(h * 0.14)
    # 文字が寄っている側は画面外まで伸ばして、切れ目ができないようにする
    ex0 = x0 - (blur if halign == "left" else pad)
    ex1 = x1 + (blur if halign == "right" else pad)
    ey0 = y0 - (blur if valign == "top" else pad)
    ey1 = y1 + (blur if valign == "bottom" else pad)
    patch = Image.new("L", (w, h), 0)
    ImageDraw.Draw(patch).rounded_rectangle([ex0, ey0, ex1, ey1], radius=pad, fill=255)
    patch = np.asarray(patch.filter(ImageFilter.GaussianBlur(blur)), dtype=np.float32) / 255.0

    g = np.clip(np.maximum(grad, patch * 0.74) * strength, 0.0, 1.0)[..., None]
    arr = np.asarray(im, dtype=np.float32) * (1.0 - g)
    return Image.fromarray(arr.astype(np.uint8), "RGB")


def wrap(text: str, font: ImageFont.FreeTypeFont, limit: float,
         measure) -> list[str]:
    """上限幅に収まるように改行する。

    日本語は単語の区切りが無いので1文字ずつ詰める。空白で区切れる部分は
    単語の途中で切れないように、まず空白で試してから1文字ずつに落とす。
    """
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        line = ""
        for token in _tokens(paragraph):
            trial = line + token
            if line and measure(trial.rstrip(), font) > limit:
                lines.append(line.rstrip())
                line = token.lstrip()
            else:
                line = trial
        lines.append(line.rstrip())
    return _fix_line_start(lines) or [""]


def _tokens(s: str) -> list[str]:
    """空白区切りの語と、それ以外の1文字とに分ける。"""
    out: list[str] = []
    buf = ""
    for ch in s:
        if ch.isascii() and (ch.isalnum() or ch in "'-"):
            buf += ch
            continue
        if buf:
            out.append(buf)
            buf = ""
        out.append(ch)
    if buf:
        out.append(buf)
    return out


def _fix_line_start(lines: list[str]) -> list[str]:
    """行頭に句読点や閉じ括弧が来たら、前の行の末尾に送る。"""
    for i in range(1, len(lines)):
        while lines[i] and lines[i][0] in NO_LINE_START and lines[i - 1]:
            lines[i - 1] += lines[i][0]
            lines[i] = lines[i][1:]
    return [ln for ln in lines if ln != "" or len(lines) == 1]


ALIGNS = tuple(f"{v}-{h}" for v in ("top", "middle", "bottom")
               for h in ("left", "center", "right"))


def compose(b: Brand, bg: Path, title: str, subtitle: str) -> Image.Image:
    """サムネイル画像を組み立てる（保存はしない）。"""
    W, H = b.thumb_width, b.thumb_height
    unit = H / 720                      # 720pを基準にしたスケール係数
    valign, halign = (b.thumb_align if b.thumb_align in ALIGNS else "bottom-right").split("-")

    im = cover_fit(Image.open(bg).convert("RGB"), W, H).convert("RGBA")
    d = ImageDraw.Draw(im)

    def measure(s: str, f: ImageFont.FreeTypeFont) -> float:
        return d.textlength(s, font=f)

    margin = int(46 * unit)
    limit = W * b.thumb_title_width          # 文字を入れてよい横幅

    # --- 曲名の大きさを決める -------------------------------------------------
    # 指定行数と横幅に収まる中でいちばん大きいサイズ。一覧では縮小されて表示
    # されるので、収まるなら大きいほうがよい。長い曲名ほど自動で小さくなる。
    # 自分で改行を入れたぶんは、自動の上限より優先して必ず残す。
    max_lines = max(b.thumb_title_lines, len(title.splitlines()))
    size = int(118 * unit * b.thumb_title_scale)
    while size > int(30 * unit):
        font_title = b.font(size)
        lines = wrap(title, font_title, limit, measure)
        if (len(lines) <= max_lines
                and max((measure(x, font_title) for x in lines), default=0) <= limit):
            break
        size -= 3
    else:
        font_title = b.font(size)
        lines = wrap(title, font_title, limit, measure)[:max_lines]

    font_sub = b.font(int(max(20 * unit, size * 0.30)))
    font_ch = b.font(int(max(18 * unit, size * 0.24)))
    line_h = int(font_title.size * 1.20)
    sub_step = int(font_sub.size * 1.5)

    # --- 上から順に「何を、いくつ下げて置くか」を決める -------------------------
    # 先頭の曲名のベースラインを 0 として、下向きの距離で並べる。
    # あとで縦の置き場所に合わせてまとめて動かす。
    rows: list[tuple[str, ImageFont.FreeTypeFont, float, str, int]] = []
    for i, line in enumerate(lines):
        rows.append((line, font_title, i * line_h, b.title_color, 11))
    at = (len(lines) - 1) * line_h

    rule_h = max(2, int(4 * unit))
    rule_at = None
    if b.thumb_rule and (subtitle or b.channel_name):
        # 曲名とクレジットのあいだの細い横線。縦線にすると曲名のあとの
        # カーソルのように見えてしまう。
        at += int(font_title.size * 0.50)    # 下の行のはらいと線がぶつからない間隔
        rule_at = at
    if subtitle:
        at += sub_step
        rows.append((subtitle, font_sub, at, b.subtitle_color, 6))
    if b.channel_name:
        at += sub_step
        rows.append((b.channel_name, font_ch, at, "#ffffff", 6))

    # --- 縦の置き場所 ---------------------------------------------------------
    top_over = font_title.getmetrics()[0]                    # 先頭行がベースラインより上に出る分
    bottom_over = rows[-1][1].getmetrics()[1] if rows else 0  # 最終行が下に出る分
    span = at + top_over + bottom_over
    if valign == "top":
        first = margin + top_over
    elif valign == "bottom":
        first = H - margin - at
    else:
        first = (H - span) / 2 + top_over

    # --- 横の置き場所 ---------------------------------------------------------
    x = {"left": margin, "center": W / 2, "right": W - margin}[halign]
    anchor = {"left": "ls", "center": "ms", "right": "rs"}[halign]

    def extent(w: float) -> tuple[float, float]:
        if halign == "left":
            return x, x + w
        if halign == "right":
            return x - w, x
        return x - w / 2, x + w / 2

    # --- 黒幕を文字の範囲に合わせてから描く -------------------------------------
    widths = [measure(t, f) for t, f, *_ in rows]
    block_x0 = min((extent(w)[0] for w in widths), default=x)
    block_x1 = max((extent(w)[1] for w in widths), default=x)
    im = scrim(im.convert("RGB"), b.thumb_scrim,
               (int(block_x0), int(first - top_over),
                int(block_x1), int(first + at + bottom_over)),
               valign, halign).convert("RGBA")
    d = ImageDraw.Draw(im)

    def shadowed(xy, s, f, fill, blur):
        """影付きテキスト。黒幕と合わせて、明るいイラストでも白文字が読めるようにする。"""
        tmp = Image.new("RGBA", im.size, (0, 0, 0, 0))
        ImageDraw.Draw(tmp).text((xy[0], xy[1] + 3 * unit), s, font=f,
                                 fill=(0, 0, 0, 190), anchor=anchor)
        im.alpha_composite(tmp.filter(ImageFilter.GaussianBlur(blur)))
        d.text(xy, s, font=f, fill=fill, anchor=anchor)

    if rule_at is not None:
        rule_len = min(max(widths[:len(lines)], default=0) * 0.5, limit * 0.4)
        rx0, rx1 = extent(rule_len)
        ry = first + rule_at
        d.rounded_rectangle([rx0, ry - rule_h, rx1, ry],
                            radius=int(rule_h / 2), fill=(255, 255, 255, 170))
    for text, font, off, color, blur in rows:
        shadowed((x, first + off), text, font, color, blur)

    return im.convert("RGB")


def render(b: Brand, bg: Path, title: str, subtitle: str, dest: Path) -> Path:
    """組み立てて PNG で保存する。戻り値は実際に書いたファイル。"""
    im = compose(b, bg, title, subtitle)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # optimize=True は 0.5 秒かかって 7% しか縮まない。2MB の枠には十分
    # 収まるので、既定の圧縮のままにしておく。
    im.save(dest)
    if dest.stat().st_size > MAX_BYTES:
        # YouTube の 2MB 制限に収まらないときだけ JPEG に落とす
        jpg = dest.with_suffix(".jpg")
        im.save(jpg, quality=90, optimize=True, progressive=True)
        dest.unlink()
        return jpg
    return dest


# ============================================================ 曲ごとの上書き
def load_spec(track_dir: Path) -> dict:
    """その曲の thumb.json（サムネ画面で編集した内容）。無ければ空。"""
    p = track_dir / SPEC_NAME
    if not p.exists():
        return {}
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except (ValueError, OSError):
        return {}


def save_spec(track_dir: Path, spec: dict) -> dict:
    """編集した内容を保存する。知らないキーは捨てる。"""
    keep = {}
    for k in ("title", "subtitle", "channel"):
        if k in spec:
            keep[k] = str(spec[k] or "")
    cast = {"thumb_align": lambda v: str(v) if str(v) in ALIGNS else "bottom-right",
            "thumb_rule": bool, "thumb_title_lines": int}
    for k in LOOK_KEYS:
        if k in spec and spec[k] is not None:
            keep[k] = cast.get(k, float)(spec[k])
    track_dir.mkdir(parents=True, exist_ok=True)
    (track_dir / SPEC_NAME).write_text(
        json.dumps(keep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return keep


def clear_spec(track_dir: Path) -> None:
    (track_dir / SPEC_NAME).unlink(missing_ok=True)


def defaults_for(track_dir: Path, brand: Path | None = None) -> dict:
    """上書きが無いときに使われる文字。画面の淡い例示に出す。"""
    b = Brand.load(brand or _brand_for(track_dir))
    rec = _meta(track_dir)
    return {"title": rec.get("title") or track_dir.name,
            "subtitle": rec.get("subtitle") or "",
            "channel": b.channel_name or ""}


def resolve(track_dir: Path, spec: dict | None = None,
            brand: Path | None = None) -> tuple[Brand, str, str]:
    """brand.json に曲ごとの上書きを重ねて、実際に描く内容を決める。

    文字は「大きい文字」だけ、空なら曲名に戻す。サムネイルに曲名が無いのは
    ふつう意図ではないため。小さい文字と下の文字は、空ならそのまま出さない。
    """
    spec = load_spec(track_dir) if spec is None else spec
    b = Brand.load(brand or _brand_for(track_dir))
    look = {k: spec[k] for k in LOOK_KEYS if k in spec and spec[k] is not None}
    if "channel" in spec:
        look["channel_name"] = str(spec["channel"])
    b = replace(b, **look)
    rec = _meta(track_dir)
    title = (spec.get("title") or "").strip() or rec.get("title") or track_dir.name
    subtitle = spec["subtitle"] if "subtitle" in spec else (rec.get("subtitle") or "")
    return b, title, subtitle


def _meta(track_dir: Path) -> dict:
    p = track_dir / "track.json"
    if not p.exists():
        return {}
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except (ValueError, OSError):
        return {}


# ============================================================ まとめて作る
def for_track(track_dir: Path, brand: Path | None = None) -> Path | None:
    """media/<slug>/ の素材からサムネイルを作って同じ場所に置く。"""
    cover = track_dir / "cover.png"
    if not cover.exists() or not (track_dir / "track.json").exists():
        return None
    b, title, subtitle = resolve(track_dir, brand=brand)
    return render(b, cover, title, subtitle, track_dir / "thumbnail.png")


def _brand_for(track_dir: Path) -> Path:
    """その曲の brand.json → 画面から保存した既定 → リポジトリ同梱、の順に探す。"""
    root = Path(__file__).resolve().parent
    for p in (track_dir / "brand.json", root / "data" / "brand.json", root / "brand.json"):
        if p.exists():
            return p
    return root / "brand.json"


def main() -> None:
    ap = argparse.ArgumentParser(description="背景イラストの右下に曲名を乗せたサムネイルを作る")
    ap.add_argument("--bg", help="背景イラスト (png/jpg)")
    ap.add_argument("--title", help="曲名")
    ap.add_argument("--subtitle", default="", help="サブタイトル・クレジット（任意）")
    ap.add_argument("-o", "--out", default="out/thumbnail.png")
    ap.add_argument("--brand", default=None)
    ap.add_argument("--all", action="store_true",
                    help="media/ の全トラックぶんを作り直して各フォルダに置く")
    ap.add_argument("--media", default=None, help="--all のときに見に行く場所")
    a = ap.parse_args()

    if a.all:
        # 保管場所は .env の MEDIA_ROOT で外付けドライブやNASに変えられる。
        # アプリと同じ場所を見るように、ここでも .env を読んでおく。
        root = Path(__file__).resolve().parent
        try:
            from dotenv import load_dotenv
            load_dotenv(root / ".env")
        except ImportError:
            pass
        media = Path(a.media or os.getenv("MEDIA_ROOT") or root / "media").expanduser()
        if not media.is_dir():
            sys.exit(f"保管場所が見つかりません: {media}")
        made = 0
        for d in sorted(p for p in media.iterdir() if p.is_dir() and not p.name.startswith("_")):
            out = for_track(d, Path(a.brand) if a.brand else None)
            if out:
                print(f"[+] {out.relative_to(media.parent)}  ({out.stat().st_size / 1024:.0f} KB)")
                made += 1
            else:
                print(f"[-] {d.name}: cover.png か track.json が足りないので飛ばしました")
        print(f"[done] {made} 件")
        return

    if not a.bg or not a.title:
        sys.exit("--bg と --title を指定するか、--all を付けてください")
    b = Brand.load(Path(a.brand) if a.brand else _brand_for(Path(a.bg).parent))
    out = render(b, Path(a.bg), a.title, a.subtitle, Path(a.out))
    print(f"[done] {out}  ({out.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
