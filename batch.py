#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
batch.py -- songs.csv に並べた曲をまとめて動画化する。

songs.csv の形式（1行目はヘッダ）:
    title,subtitle,audio,bg,out
    夜明けのまえに,Music by Kotaro,assets/song1.wav,assets/art1.png,out/song1.mp4

    python3 batch.py songs.csv
"""
import csv
import sys
import traceback
from pathlib import Path

from make_video import render


def main(csv_path: Path, brand: Path) -> int:
    base = csv_path.parent
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8")))
    ng = 0
    for i, r in enumerate(rows, 1):
        title = r["title"].strip()
        out = base / r.get("out", "").strip() if r.get("out", "").strip() else \
              base / "out" / f"{title}.mp4"
        if out.exists():
            print(f"[{i}/{len(rows)}] skip (既にある): {out}")
            continue
        try:
            print(f"[{i}/{len(rows)}] {title}")
            render(base / r["audio"].strip(), base / r["bg"].strip(),
                   title, r.get("subtitle", "").strip(), out, brand)
        except Exception:                      # 1曲失敗しても残りは続行する
            ng += 1
            traceback.print_exc()
            print(f"[NG] {title}")
    print(f"\n完了: {len(rows) - ng}/{len(rows)} 本")
    return 1 if ng else 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: python3 batch.py songs.csv [brand.json]")
    brand = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("brand.json")
    sys.exit(main(Path(sys.argv[1]), brand))
