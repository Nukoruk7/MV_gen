# -*- coding: utf-8 -*-
"""冒頭の演出（OP）を1フレームずつ描く。

流れ（既定で2.4秒）:
  1. 真っ黒な幕。中央の小さな正方形の内側だけが透けて、背景が見えてくる
  2. 正方形が各辺の中点で4つのL字に割れる。そのまま1/4回転しながら
     画面いっぱいの長方形の四隅へ広がる（左上のパーツは右上へ、と時計回り）。
     枠の内側は常に透けていて、広がるのに合わせて本編の画面が現れる
  3. 四隅に収まったあと、文字が縦の棒の陰から横に滑り出てくる

パーツは消さない。動画の最後まで四隅に残る（通常表示の枠と同じ位置・同じ形）。
最後のフレームは通常表示のレイヤーと重なるので、切り替わりは見えない。
"""
from __future__ import annotations

import math

from PIL import Image, ImageDraw

SS = 2          # 線を滑らかに描くための拡大率


def _ease_in_out_quint(x: float) -> float:
    """行きも帰りもゆっくり、真ん中で一気に動く。"""
    x = min(1.0, max(0.0, x))
    return 16 * x ** 5 if x < 0.5 else 1 - ((-2 * x + 2) ** 5) / 2


def _ease_out(x: float) -> float:
    return 1.0 - (1.0 - min(1.0, max(0.0, x))) ** 3


def _smooth(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3.0 - 2.0 * x)


def _phase(t: float, a: float, b: float) -> float:
    """区間 [a,b] のどこにいるかを 0〜1 で返す。"""
    if b <= a:
        return 1.0 if t >= b else 0.0
    return min(1.0, max(0.0, (t - a) / (b - a)))


class Op:
    """OPの幾何と時間配分。通常表示の四隅の枠も、ここの p=1 の形。"""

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
        self.t_open = 0.42 * self.dur     # ここまでで正方形が現れる
        self.t_fly = 0.80 * self.dur      # ここまでで画面いっぱいに広がる
        self.arm = self.side / 2 - self.gap / 2

    @property
    def n_frames(self) -> int:
        # 最後の1枚が t = dur ちょうどになるよう1枚多く作る。
        # そうしないと通常表示に切り替わる瞬間に文字が跳ねる。
        return max(1, int(round(self.dur * self.fps)) + 1)

    # --- パーツの形と位置 ------------------------------------------------
    def piece_arms(self, i: int) -> list[tuple[float, float]]:
        """i番目のL字を、角の頂点を原点とした2本の腕の先で返す。"""
        h, g = self.side / 2, self.gap / 2
        corners = [(-h, -h), (h, -h), (h, h), (-h, h)]        # 左上・右上・右下・左下
        arms = [((-h, -g), (-g, -h)), ((g, -h), (h, -g)),
                ((h, g), (g, h)), ((-g, h), (-h, g))]
        cx, cy = corners[i]
        p1, p2 = arms[i]
        return [(p1[0] - cx, p1[1] - cy), (0.0, 0.0), (p2[0] - cx, p2[1] - cy)]

    def start_vertex(self, i: int) -> tuple[float, float]:
        h = self.side / 2
        corners = [(-h, -h), (h, -h), (h, h), (-h, h)]
        return (self.W / 2 + corners[i][0], self.H / 2 + corners[i][1])

    def end_vertex(self, i: int) -> tuple[float, float]:
        """時計回りにひとつずれた、画面いっぱいの長方形の隅へ。"""
        d = self.inset
        rect = [(d, d), (self.W - d, d), (self.W - d, self.H - d), (d, self.H - d)]
        return rect[(i + 1) % 4]

    def window(self, p: float) -> list[float]:
        """いま透けている枠の内側。正方形から画面いっぱいの長方形へ素直に広がる。

        パーツは回転しながら隣の隅へ向かうので、その4点を結ぶと途中で
        ねじれた四角形になってしまう。窓はねじらず、まっすぐ広げる。
        """
        h, d = self.side / 2, self.inset
        lerp = lambda a, b: a + (b - a) * p
        return [lerp(self.W / 2 - h, d), lerp(self.H / 2 - h, d),
                lerp(self.W / 2 + h, self.W - d), lerp(self.H / 2 + h, self.H - d)]

    def vertices(self, p: float) -> list[tuple[float, float]]:
        """いまの4つの角（パーツの頂点）の位置。"""
        out = []
        for i in range(4):
            sx, sy = self.start_vertex(i)
            ex, ey = self.end_vertex(i)
            out.append((sx + (ex - sx) * p, sy + (ey - sy) * p))
        return out

    def piece_world(self, i: int, p: float) -> list[tuple[float, float]]:
        ang = math.radians(90.0 * p)                          # 1/4回転
        cos, sin = math.cos(ang), math.sin(ang)
        vx, vy = self.vertices(p)[i]
        return [(vx + x * cos - y * sin, vy + x * sin + y * cos) for x, y in self.piece_arms(i)]

    # --- 描画 -------------------------------------------------------------
    def draw_pieces(self, img: Image.Image, p: float, alpha: int = 255) -> None:
        if alpha <= 0:
            return
        for i in range(4):
            world = self.piece_world(i, p)
            pad = self.lw * 2
            x0 = min(x for x, _ in world) - pad
            y0 = min(y for _, y in world) - pad
            x1 = max(x for x, _ in world) + pad
            y1 = max(y for _, y in world) + pad
            w, h = max(1, int(x1 - x0)), max(1, int(y1 - y0))
            tile = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
            ImageDraw.Draw(tile).line([((x - x0) * SS, (y - y0) * SS) for x, y in world],
                                      fill=self.color, width=self.lw * SS, joint="curve")
            tile = tile.resize((w, h), Image.LANCZOS)
            if alpha < 255:
                tile.putalpha(tile.getchannel("A").point(lambda a: a * alpha // 255))
            img.alpha_composite(tile, (int(x0), int(y0)))

    def frame(self, t: float, text_layer: Image.Image) -> Image.Image:
        img = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        open_p = _smooth(_phase(t, 0.0, self.t_open))
        grow = _ease_in_out_quint(_phase(t, self.t_open, self.t_fly))

        # 幕。枠の内側（4つの角を結んだ内側）だけが抜ける。
        # 広がりきると幕そのものが消え、本編の画面になる。
        curtain = int(255 * (1.0 - _smooth(_phase(t, self.t_open, self.t_fly))))
        if curtain > 0:
            alpha = Image.new("L", (self.W, self.H), curtain)
            ImageDraw.Draw(alpha).rectangle(self.window(grow),
                                            fill=int(curtain * (1.0 - open_p)))
            img.paste(Image.new("RGBA", (self.W, self.H), (0, 0, 0, 255)), (0, 0), alpha)

        # L字のパーツ。現れたあとは消えない
        self.draw_pieces(img, grow, int(255 * open_p))

        # 文字は縦の棒の陰から横に滑り出てくる
        text_p = _phase(t, self.t_fly, self.dur)
        if text_p > 0:
            img.alpha_composite(self._text(text_layer, text_p))
        return img

    def _text(self, layer: Image.Image, p: float) -> Image.Image:
        """文字を左右から滑り出させ、縦の棒より外側は見せない。"""
        slide = (1.0 - _ease_out(p)) * self.W * 0.05
        out = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        halves = ((0, 0, self.W // 2, self.H // 2), (self.W // 2, 0, self.W, self.H // 2),
                  (self.W // 2, self.H // 2, self.W, self.H), (0, self.H // 2, self.W // 2, self.H))
        for box in halves:
            left = box[0] == 0
            part = layer.crop(box)
            if p < 1.0:
                part.putalpha(part.getchannel("A").point(lambda a: int(a * _smooth(p))))
            dx = -slide if left else slide          # 左側は左から、右側は右から出てくる
            out.alpha_composite(part, (int(box[0] + dx), box[1]))

        if p < 1.0:                                  # 縦の棒より外側は隠す
            mask = Image.new("L", (self.W, self.H), 0)
            ImageDraw.Draw(mask).rectangle(
                [self.inset, 0, self.W - self.inset, self.H], fill=255)
            out.putalpha(Image.composite(out.getchannel("A"),
                                         Image.new("L", out.size, 0), mask))
        return out


def corner_frame(b) -> Image.Image:
    """OPが終わったあともずっと出しておく、四隅の枠。"""
    o = Op(b)
    img = Image.new("RGBA", (o.W, o.H), (0, 0, 0, 0))
    o.draw_pieces(img, 1.0, 255)
    return img


def render_frames(b, text_png, out_dir):
    """OPのフレームをPNGとして書き出し、枚数を返す。"""
    o = Op(b)
    layer = Image.open(text_png).convert("RGBA")
    out_dir.mkdir(parents=True, exist_ok=True)
    n = o.n_frames
    for k in range(n):
        o.frame(k / o.fps, layer).save(out_dir / f"op_{k:04d}.png", compress_level=1)
    return n
