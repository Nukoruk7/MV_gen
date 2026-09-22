#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_thumbnail.py -- 背景イラストの右下に曲名を乗せたサムネイル画像を1枚作る。

    python3 make_thumbnail.py --bg cover.png --title "夜明けのまえに" \
                              --subtitle "Music by AI × Kotaro" -o thumbnail.png

    # media/ の全トラックぶんをまとめて作り直す
    python3 make_thumbnail.py --all

動画と同じ brand.json を読むので、フォント・文字色・チャンネル名は
チャンネル全体で揃う。ただしサムネイルは一覧で小さく表示されるため、
文字は動画の隅に出すものよりずっと大きく、右下に固めて置く。

背景の明るさに負けないよう、文字が乗る範囲に合わせた黒幕をぼかして
重ねてから描く。YouTube のサムネイルとしてそのまま使える。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from make_video import Brand

# YouTube のサムネイル上限（これを超えるとアップロードを受け付けない）
MAX_BYTES = 2 * 1024 * 1024

# 行頭に置きたくない文字（簡易的な禁則処理）
NO_LINE_START = "、。，．,.!?！？」』）］｝〉》”’:;・ー"


def cover_fit(im: Image.Image, w: int, h: int) -> Image.Image:
    """画面いっぱいに切り抜いて配置する（アスペクト比は保つ）。"""
    k = max(w / im.width, h / im.height)
    im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
    left, top = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((left, top, left + w, top + h))


def scrim(im: Image.Image, strength: float, block: tuple[int, int, int, int]) -> Image.Image:
    """文字が背景に負けないように黒幕を重ねる。

    2枚を足し合わせている。
      1) 右下ほど濃くなるグラデーション … 画面全体の締まりを出す
      2) 文字が乗る範囲をぼかしたもの   … 明るいイラストでも白文字が確実に読める
    (2) だけだと四角い板に見えるので、半径いっぱいにぼかして (1) になじませる。
    背景の明るさに関係なく効かせたいので、ここは幾何だけで決めている。
    """
    if strength <= 0:
        return im
    w, h = im.size
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]   # 0=上 1=下
    xx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]   # 0=左 1=右
    grad = (yy ** 2.4) * 0.42 + (yy ** 1.4) * (xx ** 1.6) * 0.80

    x0, y0, x1, y1 = block
    pad = int(h * 0.04)
    blur = int(h * 0.14)
    patch = Image.new("L", (w, h), 0)
    ImageDraw.Draw(patch).rounded_rectangle(
        [x0 - pad, y0 - pad, x1 + blur, y1 + blur],   # 右下は画面外まで伸ばして切れ目を作らない
        radius=pad, fill=255)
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


def render(b: Brand, bg: Path, title: str, subtitle: str, dest: Path) -> Path:
    W, H = b.thumb_width, b.thumb_height
    unit = H / 720                      # 720pを基準にしたスケール係数

    im = cover_fit(Image.open(bg).convert("RGB"), W, H).convert("RGBA")
    d = ImageDraw.Draw(im)

    def measure(s: str, f: ImageFont.FreeTypeFont) -> float:
        return d.textlength(s, font=f)

    margin = int(46 * unit)
    limit = W * b.thumb_title_width          # 文字を入れてよい横幅
    right = W - margin

    # --- 曲名の大きさを決める -------------------------------------------------
    # 指定行数と横幅に収まる中でいちばん大きいサイズ。一覧では縮小されて表示
    # されるので、収まるなら大きいほうがよい。長い曲名ほど自動で小さくなる。
    size = int(118 * unit * b.thumb_title_scale)
    while size > int(30 * unit):
        font_title = b.font(size)
        lines = wrap(title, font_title, limit, measure)
        if (len(lines) <= b.thumb_title_lines
                and max((measure(x, font_title) for x in lines), default=0) <= limit):
            break
        size -= 3
    else:
        font_title = b.font(size)
        lines = wrap(title, font_title, limit, measure)[:b.thumb_title_lines]

    font_sub = b.font(int(max(20 * unit, size * 0.30)))
    font_ch = b.font(int(max(18 * unit, size * 0.24)))
    line_h = int(font_title.size * 1.20)

    # --- 位置を先に全部決める（黒幕を文字の範囲に合わせるため）-----------------
    plan: list[tuple[str, ImageFont.FreeTypeFont, int, str, int]] = []   # 文字,書体,y,色,ぼかし
    y = H - margin
    if b.channel_name:
        plan.append((b.channel_name, font_ch, y, "#ffffff", 6))
        y -= int(font_sub.size * 1.5)
    if subtitle:
        plan.append((subtitle, font_sub, y, b.subtitle_color, 6))
        y -= int(font_sub.size * 1.5)

    rule = None
    if subtitle or b.channel_name:
        # 曲名とクレジットのあいだの細い横線。縦線にすると曲名のあとの
        # カーソルのように見えてしまう。
        rule_h = max(2, int(4 * unit))
        rule_len = min(max((measure(x, font_title) for x in lines), default=0) * 0.5,
                       limit * 0.4)
        rule = [right - rule_len, y - rule_h, right, y]
        y -= int(font_title.size * 0.50)     # 下の行のはらいと線がぶつからない間隔

    for line in reversed(lines):
        plan.append((line, font_title, y, b.title_color, 11))
        y -= line_h

    block_left = int(min(right - measure(t, f) for t, f, *_ in plan))
    block_top = int(y + line_h - font_title.size)
    im = scrim(im.convert("RGB"), b.thumb_scrim,
               (block_left, block_top, right, H - margin)).convert("RGBA")
    d = ImageDraw.Draw(im)

    # --- 描く -----------------------------------------------------------------
    def shadowed(xy, s, f, fill, blur):
        """影付きテキスト。黒幕と合わせて、明るいイラストでも白文字が読めるようにする。"""
        tmp = Image.new("RGBA", im.size, (0, 0, 0, 0))
        ImageDraw.Draw(tmp).text((xy[0], xy[1] + 3 * unit), s, font=f,
                                 fill=(0, 0, 0, 190), anchor="rs")
        im.alpha_composite(tmp.filter(ImageFilter.GaussianBlur(blur)))
        d.text(xy, s, font=f, fill=fill, anchor="rs")

    if rule:
        d.rounded_rectangle(rule, radius=int(max(2, 4 * unit) / 2), fill=(255, 255, 255, 170))
    for text, font, ty, color, blur in plan:
        shadowed((right, ty), text, font, color, blur)

    dest.parent.mkdir(parents=True, exist_ok=True)
    im.convert("RGB").save(dest, optimize=True)
    if dest.stat().st_size > MAX_BYTES:
        # YouTube の 2MB 制限に収まらないときだけ JPEG に落とす
        jpg = dest.with_suffix(".jpg")
        im.convert("RGB").save(jpg, quality=90, optimize=True, progressive=True)
        dest.unlink()
        return jpg
    return dest


# ============================================================ まとめて作る
def for_track(track_dir: Path, brand: Path | None = None) -> Path | None:
    """media/<slug>/ の素材からサムネイルを作って同じ場所に置く。"""
    import json

    cover = track_dir / "cover.png"
    meta = track_dir / "track.json"
    if not cover.exists() or not meta.exists():
        return None
    rec = json.loads(meta.read_text(encoding="utf-8"))
    b = Brand.load(brand or _brand_for(track_dir))
    return render(b, cover, rec.get("title") or track_dir.name,
                  rec.get("subtitle") or "", track_dir / "thumbnail.png")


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
