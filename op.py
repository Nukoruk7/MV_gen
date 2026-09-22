# -*- coding: utf-8 -*-
"""冒頭の演出（OP）を1フレームずつ描く。

流れ（既定で2.4秒）:
  1. 真っ黒な幕。中央の小さな正方形の中だけが少しずつ透けて、背景が見えてくる
  2. 正方形が各辺の中点で4つのL字に割れ、1/4回転しながら画面の四隅へ飛ぶ
     （左上のパーツは右上へ、というように時計回りにずれる）。同時に幕が引く
  3. 四隅でパーツが消え、入れ替わりに文字が各隅から所定の位置へ寄ってくる

最後のフレームは、通常表示の文字レイヤーとぴったり重なるようにしてある
（同じ画像を動かしているので、切り替わりが見えない）。
"""
from __future__ import annotations

import math

from PIL import Image, ImageDraw

SS = 2          # 線を滑らかに描くための拡大率


def _ease_out(x: float) -> float:
    return 1.0 - (1.0 - x) ** 3


def _smooth(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3.0 - 2.0 * x)


def _phase(t: float, a: float, b: float) -> float:
    """区間 [a,b] のどこにいるかを 0〜1 で返す。"""
    if b <= a:
        return 1.0 if t >= b else 0.0
    return min(1.0, max(0.0, (t - a) / (b - a)))


class Op:
    """OPの幾何と時間配分。"""

    def __init__(self, b):
        self.W, self.H = b.width, b.height
        self.fps = b.fps
        self.dur = float(b.op_duration)
        unit = self.H / 1080
        self.side = b.op_square_ratio * self.H
        self.gap = b.op_gap_ratio * self.side
        self.lw = max(2, round(b.op_line_width * unit))
        self.inset = b.op_corner_inset * self.H
        self.color = b.op_color
        # 時間配分（全体に対する割合）
        self.t_open = 0.42 * self.dur     # ここまでで正方形が現れる
        self.t_fly = 0.80 * self.dur      # ここまでで四隅へ移動
        self.arm = self.side / 2 - self.gap / 2

    @property
    def n_frames(self) -> int:
        return max(1, int(round(self.dur * self.fps)))

    # --- パーツの形と位置 ------------------------------------------------
    def piece_points(self, i: int) -> list[tuple[float, float]]:
        """i番目のL字パーツを、自分の重心から見た3点で返す。"""
        h, g = self.side / 2, self.gap / 2
        # 左上・右上・右下・左下の順。角を挟む2本の腕。
        corners = [(-h, -h), (h, -h), (h, h), (-h, h)]
        arms = [((-h, -g), (-g, -h)), ((g, -h), (h, -g)),
                ((h, g), (g, h)), ((-g, h), (-h, g))]
        p1, p2 = arms[i]
        pts = [p1, corners[i], p2]
        cx = sum(p[0] for p in pts) / 3
        cy = sum(p[1] for p in pts) / 3
        return [(x - cx, y - cy) for x, y in pts]

    def start_center(self, i: int) -> tuple[float, float]:
        h, g = self.side / 2, self.gap / 2
        corners = [(-h, -h), (h, -h), (h, h), (-h, h)]
        arms = [((-h, -g), (-g, -h)), ((g, -h), (h, -g)),
                ((h, g), (g, h)), ((-g, h), (-h, g))]
        p1, p2 = arms[i]
        pts = [p1, corners[i], p2]
        return (self.W / 2 + sum(p[0] for p in pts) / 3,
                self.H / 2 + sum(p[1] for p in pts) / 3)

    def end_center(self, i: int) -> tuple[float, float]:
        """左上→右上、右上→右下… と時計回りにひとつずれた隅へ。"""
        dest = (i + 1) % 4
        sx = -1 if dest in (0, 3) else 1
        sy = -1 if dest in (0, 1) else 1
        pad = self.inset + self.arm / 2
        return (self.W / 2 + sx * (self.W / 2 - pad),
                self.H / 2 + sy * (self.H / 2 - pad))

    # --- 1フレーム描く ----------------------------------------------------
    def frame(self, t: float, text_layer: Image.Image) -> Image.Image:
        img = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))

        # 幕（黒）。正方形の内側だけ先に抜け、そのあと全体が引いていく
        open_p = _smooth(_phase(t, 0.0, self.t_open))
        fly_p = _ease_out(_phase(t, self.t_open, self.t_fly))
        curtain = int(255 * (1.0 - _smooth(_phase(t, self.t_open, self.t_fly))))
        if curtain > 0:
            alpha = Image.new("L", (self.W, self.H), curtain)
            # 窓はパーツが飛ぶのに合わせて画面いっぱいまで広がる。
            # 大きさを変えずに幕だけ薄くすると、中央に四角い跡が残ってしまう。
            h = (self.side / 2 - self.lw / 2) + fly_p * max(self.W, self.H)
            ImageDraw.Draw(alpha).rectangle(
                [self.W / 2 - h, self.H / 2 - h, self.W / 2 + h, self.H / 2 + h],
                fill=int(curtain * (1.0 - open_p)))
            img.paste(Image.new("RGBA", (self.W, self.H), (0, 0, 0, 255)), (0, 0), alpha)

        # L字のパーツ
        line_a = int(255 * min(open_p, 1.0 - _smooth(_phase(t, self.t_fly, self.dur))))
        if line_a > 0:
            for i in range(4):
                self._draw_piece(img, i, fly_p, line_a)

        # 文字（四隅から寄ってくる）
        text_p = _smooth(_phase(t, self.t_fly, self.dur))
        if text_p > 0:
            img.alpha_composite(self._text(text_layer, text_p))
        return img

    def _draw_piece(self, img: Image.Image, i: int, p: float, alpha: int) -> None:
        pts = self.piece_points(i)
        ang = math.radians(90.0 * p)                      # 1/4回転
        cos, sin = math.cos(ang), math.sin(ang)
        sx, sy = self.start_center(i)
        ex, ey = self.end_center(i)
        cx, cy = sx + (ex - sx) * p, sy + (ey - sy) * p
        world = [(cx + x * cos - y * sin, cy + x * sin + y * cos) for x, y in pts]

        pad = self.lw * 2
        x0 = min(x for x, _ in world) - pad
        y0 = min(y for _, y in world) - pad
        x1 = max(x for x, _ in world) + pad
        y1 = max(y for _, y in world) + pad
        w, h = max(1, int(x1 - x0)), max(1, int(y1 - y0))

        tile = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
        ImageDraw.Draw(tile).line(
            [((x - x0) * SS, (y - y0) * SS) for x, y in world],
            fill=self.color, width=self.lw * SS, joint="curve")
        tile = tile.resize((w, h), Image.LANCZOS)
        if alpha < 255:
            tile.putalpha(tile.getchannel("A").point(lambda a: a * alpha // 255))
        img.alpha_composite(tile, (int(x0), int(y0)))

    def _text(self, layer: Image.Image, p: float) -> Image.Image:
        """文字レイヤーを4つに切り、それぞれ隅の側から定位置へ寄せる。"""
        out = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        shift = (1.0 - p) * self.H * 0.045
        halves = ((0, 0, self.W // 2, self.H // 2), (self.W // 2, 0, self.W, self.H // 2),
                  (self.W // 2, self.H // 2, self.W, self.H), (0, self.H // 2, self.W // 2, self.H))
        signs = ((-1, -1), (1, -1), (1, 1), (-1, 1))
        for box, (sx, sy) in zip(halves, signs):
            part = layer.crop(box)
            if p < 1.0:
                part.putalpha(part.getchannel("A").point(lambda a: int(a * p)))
            out.alpha_composite(part, (int(box[0] + sx * shift), int(box[1] + sy * shift)))
        return out


def render_frames(b, text_png, out_dir):
    """OPのフレームをPNGとして書き出し、枚数を返す。"""
    op = Op(b)
    layer = Image.open(text_png).convert("RGBA")
    out_dir.mkdir(parents=True, exist_ok=True)
    n = op.n_frames
    for k in range(n):
        op.frame(k / op.fps, layer).save(out_dir / f"op_{k:04d}.png", compress_level=1)
    return n
