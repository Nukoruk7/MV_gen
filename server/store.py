# -*- coding: utf-8 -*-
"""ディスク上の保管場所を扱う層。

トラック1件 = MEDIA_ROOT/<slug>/ ディレクトリ:
    track.json   … メタデータ
    music.mp3    … 元の楽曲
    cover.png    … 背景イラスト
    video.mp4    … 書き出した動画（投稿後は消すこともある）
    thumbnail.png… サムネイル画像（2MBを超えるときだけ .jpg になる）
    brand.json   … この曲だけの見た目設定（無ければ全体の既定を使う）

カバー画像プールは MEDIA_ROOT/_covers/<id>/cover.png、
アプリ全体の設定は DATA_ROOT/settings.json と presets.json に置く。
MEDIA_ROOT は .env で変更できるので、外付けドライブやNAS、
サーバー上のパスを指定すればPCの容量を使わずに済む。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MEDIA_ROOT = Path(os.getenv("MEDIA_ROOT") or ROOT / "media").expanduser().resolve()
DATA_ROOT = Path(os.getenv("DATA_ROOT") or ROOT / "data").expanduser().resolve()
SECRETS_ROOT = Path(os.getenv("SECRETS_ROOT") or ROOT / "secrets").expanduser().resolve()
COVER_POOL = MEDIA_ROOT / "_covers"

for d in (MEDIA_ROOT, DATA_ROOT, SECRETS_ROOT, COVER_POOL):
    d.mkdir(parents=True, exist_ok=True)

DEFAULT_TEMPLATE = """[TITLE]

[NOTE]

──────────────
🎧 オリジナル楽曲です。作業・勉強・睡眠のおともにどうぞ。
🔔 チャンネル登録・高評価していただけると励みになります！

#作業用BGM #オリジナル曲 #AI音楽
"""


# ---------------------------------------------------------------- 小さな道具
def now() -> int:
    return int(time.time())


def read_json(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)                      # 書き込み途中のファイルを読ませない


def slugify(title: str) -> str:
    """日本語タイトルでも安全なディレクトリ名にする。"""
    s = unicodedata.normalize("NFKC", title).lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:40]
    return s or time.strftime("track-%Y%m%d-%H%M%S")


def unique_slug(title: str) -> str:
    base = slugify(title)
    slug, n = base, 2
    while (MEDIA_ROOT / slug).exists():
        slug = f"{base}-{n}"
        n += 1
    return slug


def safe_slug(slug: str) -> str:
    """URLから来た slug を検証する（ディレクトリ外への脱出を防ぐ）。"""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", slug or ""):
        raise ValueError("不正なIDです")
    return slug


# ---------------------------------------------------------------- トラック
def track_dir(slug: str) -> Path:
    return MEDIA_ROOT / safe_slug(slug)


def load_track(slug: str) -> dict | None:
    rec = read_json(track_dir(slug) / "track.json", None)
    return decorate(rec) if rec else None


def save_track(rec: dict) -> dict:
    rec["updated"] = now()
    write_json(track_dir(rec["slug"]) / "track.json", strip(rec))
    return decorate(rec)


def list_tracks() -> list[dict]:
    out = []
    for d in MEDIA_ROOT.iterdir():
        if not d.is_dir() or d.name.startswith("_"):
            continue
        rec = read_json(d / "track.json", None)
        if rec:
            out.append(decorate(rec))
    return sorted(out, key=lambda r: r.get("created", 0), reverse=True)


def delete_track(slug: str) -> None:
    shutil.rmtree(track_dir(slug), ignore_errors=True)


def strip(rec: dict) -> dict:
    """保存しない（毎回計算する）項目を落とす。"""
    return {k: v for k, v in rec.items()
            if k not in ("has_music", "has_cover", "has_video", "has_thumbnail",
                         "stage", "files", "ts")}


def decorate(rec: dict) -> dict:
    """フロントが必要とする派生項目を足す。"""
    d = track_dir(rec["slug"])
    files = {}
    for key, name in (("music", "music.mp3"), ("cover", "cover.png"), ("video", "video.mp4")):
        if (d / name).exists():
            files[key] = name
    for name in ("thumbnail.png", "thumbnail.jpg"):     # 2MB超のときだけ .jpg
        if (d / name).exists():
            files["thumbnail"] = name
            break
    # 画像を差し替えても track.json の updated は動かないので、
    # ブラウザのキャッシュ避けにはファイル自身の更新時刻を使う。
    rec = dict(rec, files=files,
               ts={k: int((d / v).stat().st_mtime) for k, v in files.items()})
    rec["has_music"] = "music" in files
    rec["has_cover"] = "cover" in files
    rec["has_video"] = "video" in files
    rec["has_thumbnail"] = "thumbnail" in files
    if rec.get("youtube_url"):
        rec["stage"] = "uploaded"
    elif rec["has_video"]:
        rec["stage"] = "video"
    elif rec["has_cover"]:
        rec["stage"] = "assets"
    elif rec["has_music"]:
        rec["stage"] = "music"
    else:
        rec["stage"] = "empty"
    return rec


def new_track(title: str, subtitle: str, description: str, tags: list[str]) -> dict:
    slug = unique_slug(title)
    track_dir(slug).mkdir(parents=True, exist_ok=True)
    return save_track({
        "slug": slug, "title": title, "subtitle": subtitle,
        "description": description, "tags": tags,
        "music_prompt": "", "style": "",
        "created": now(), "youtube_url": None, "youtube_id": None,
    })


# ---------------------------------------------------------------- カバー画像プール
def list_covers() -> list[dict]:
    out = []
    for d in COVER_POOL.iterdir():
        f = d / "cover.png"
        if d.is_dir() and f.exists():
            out.append({"id": d.name, "created": int(f.stat().st_mtime)})
    return sorted(out, key=lambda c: c["created"], reverse=True)


def cover_path(cover_id: str) -> Path:
    return COVER_POOL / safe_slug(cover_id) / "cover.png"


def new_cover_id() -> str:
    return time.strftime("c%Y%m%d-%H%M%S-") + os.urandom(2).hex()


# ---------------------------------------------------------------- 設定・プリセット
SETTINGS = DATA_ROOT / "settings.json"
PRESETS = DATA_ROOT / "presets.json"


def settings() -> dict:
    s = read_json(SETTINGS, {})
    s.setdefault("description_template", DEFAULT_TEMPLATE)
    s.setdefault("privacy", os.getenv("YOUTUBE_PRIVACY", "unlisted"))
    return s


def save_settings(patch: dict) -> dict:
    s = settings()
    s.update(patch)
    write_json(SETTINGS, s)
    return s


def presets() -> list[dict]:
    return read_json(PRESETS, [])


def save_presets(items: list[dict]) -> None:
    write_json(PRESETS, items)


# ---------------------------------------------------------------- 見た目設定
def default_brand() -> Path:
    """アプリ全体の既定の見た目。

    Git管理下の brand.json を画面から書き換えると、次の git pull で衝突して
    「更新したのに反映されない」ことになる。そこで画面から保存したものは
    data/ に置き、無ければリポジトリ同梱の brand.json を使う。
    """
    own = DATA_ROOT / "brand.json"
    return own if own.exists() else ROOT / "brand.json"


def brand_for(slug: str) -> Path:
    """その曲の brand.json があればそれ、無ければ全体の既定を使う。"""
    own = track_dir(slug) / "brand.json"
    return own if own.exists() else default_brand()


def disk_usage() -> dict:
    total = 0
    videos = 0
    for f in MEDIA_ROOT.rglob("*"):
        if f.is_file():
            total += f.stat().st_size
            if f.suffix == ".mp4":
                videos += 1
    free = shutil.disk_usage(MEDIA_ROOT).free
    return {"root": str(MEDIA_ROOT), "used_mb": round(total / 1e6, 1),
            "free_gb": round(free / 1e9, 1), "videos": videos}
