# -*- coding: utf-8 -*-
"""配信（Spotify / YouTube Music など）に出すための準備と、出したあとの記録。

Spotify にも YouTube Music にも、個人が曲をアップロードできる API は無い。
DistroKid などのディストリビューター経由で出すことになり、そちらにも公開 API は
無い。なのでここでは次のことを受け持ち、申請そのものは人がディストリビューターの
画面で行う。

  - ディストリビューターの入力欄をそのまま埋められるメタデータを持つ
  - 規定（正方形のジャケット、可逆圧縮の音源、AI 使用の申告…）を満たすか確かめる
  - アップロードする一式（音源・ジャケット・メタデータ）をまとめて書き出す
  - 各サービスで公開されたかどうかと URL を記録する

曲ごとの内容は MEDIA_ROOT/<slug>/release.json に置く。
"""
from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import unicodedata
import zipfile
from pathlib import Path
from urllib.parse import quote

from PIL import Image

from . import store

if str(store.ROOT) not in sys.path:
    sys.path.insert(0, str(store.ROOT))
import make_video  # noqa: E402

RELEASE_NAME = "release.json"
MASTER_NAMES = ("master.wav", "master.flac", "master.aiff", "master.aif")
LOSSLESS_EXT = {".wav", ".flac", ".aiff", ".aif"}

# ジャケットの規定（DistroKid: 1000×1000 以上の正方形、3000×3000 推奨、RGB の JPG）
COVER_MIN, COVER_BEST = 1000, 3000

# Spotify for Artists でプレイリスト担当者に売り込めるのは公開日の7日以上前まで
PITCH_DAYS = 7

PLATFORMS = ("distributor", "spotify", "youtube_music")
STATUSES = ("none", "submitted", "live", "rejected")

DISTRIBUTORS = ("DistroKid", "TuneCore", "TuneCore Japan", "その他")

# 入力欄の既定値。artist などは設定画面の値で埋める。
META_DEFAULTS = {
    "artist": "", "title": "", "version": "",
    "genre": "", "subgenre": "",
    "instrumental": True, "language": "ja", "lyrics": "",
    "composer": "", "lyricist": "",
    "release_date": "", "explicit": False, "label": "",
    "ai_generated": True, "ai_tool": "Suno", "ai_model": "", "suno_plan": "",
    "isrc": "", "upc": "",
    "distributor": "",
}


# ---------------------------------------------------------------- 保存と読み出し
def _path(slug: str) -> Path:
    return store.track_dir(slug) / RELEASE_NAME


def load(slug: str) -> dict:
    """その曲の配信情報。無い項目は設定画面の既定と曲の情報で埋める。"""
    rec = store.load_track(slug) or {}
    s = store.settings()
    raw = store.read_json(_path(slug), {})
    meta = dict(META_DEFAULTS)
    meta.update({
        "artist": s.get("release_artist", ""),
        "label": s.get("release_label", ""),
        "distributor": s.get("distributor", ""),
        "suno_plan": s.get("suno_plan", ""),
        "title": rec.get("title", ""),
    })
    meta.update({k: v for k, v in (raw.get("meta") or {}).items() if k in META_DEFAULTS})

    plats = {p: {"status": "none", "url": "", "note": "", "updated": 0} for p in PLATFORMS}
    for p, v in (raw.get("platforms") or {}).items():
        if p in plats and isinstance(v, dict):
            plats[p].update({k: v[k] for k in ("status", "url", "note", "updated") if k in v})
    return {"meta": meta, "platforms": plats}


def save(slug: str, patch: dict) -> dict:
    """meta と platforms を部分的に更新する。知らないキーは捨てる。"""
    cur = load(slug)
    for k, v in (patch.get("meta") or {}).items():
        if k not in META_DEFAULTS:
            continue
        if isinstance(META_DEFAULTS[k], bool):
            v = bool(v)
        elif v is None:
            v = ""
        else:
            v = str(v).strip() if k != "lyrics" else str(v)
        cur["meta"][k] = v
    cur["meta"]["isrc"] = cur["meta"]["isrc"].replace("-", "").upper()

    for p, v in (patch.get("platforms") or {}).items():
        if p not in PLATFORMS or not isinstance(v, dict):
            continue
        if "status" in v:
            if v["status"] not in STATUSES:
                raise ValueError(f"状態は {', '.join(STATUSES)} のどれかです")
            cur["platforms"][p]["status"] = v["status"]
        for k in ("url", "note"):
            if k in v:
                cur["platforms"][p][k] = str(v[k] or "").strip()
        # URL が入ったら公開済みとみなす（入れ忘れで状態がずれないように）
        if cur["platforms"][p]["url"] and p != "distributor":
            cur["platforms"][p]["status"] = "live"
        cur["platforms"][p]["updated"] = store.now()

    store.write_json(_path(slug), cur)
    return cur


# ---------------------------------------------------------------- 音源とジャケット
def master_path(slug: str) -> Path | None:
    d = store.track_dir(slug)
    return next((d / n for n in MASTER_NAMES if (d / n).exists()), None)


def keep_master(src: Path, d: Path) -> Path:
    """可逆圧縮の原本を曲のフォルダに master.<ext> として残す（前の原本は消す）。"""
    for n in MASTER_NAMES:
        (d / n).unlink(missing_ok=True)
    ext = src.suffix.lower()
    dest = d / ("master" + (".aiff" if ext == ".aif" else ext))
    shutil.copyfile(src, dest)
    return dest


_PROBE_CACHE: dict[tuple[str, float], dict] = {}


def probe(path: Path) -> dict:
    """ffprobe が無くても動くよう、ffmpeg の出力から音声の中身を読む。"""
    key = (str(path), path.stat().st_mtime)
    if key in _PROBE_CACHE:
        return _PROBE_CACHE[key]
    ff = make_video.ffmpeg_exe()
    err = subprocess.run([ff, "-hide_banner", "-i", str(path)],
                         capture_output=True, text=True).stderr
    info = {"codec": "", "rate": 0, "channels": "", "bits": 0, "duration": 0.0}
    m = re.search(r"Duration:\s*(\d+):(\d\d):(\d\d\.\d+)", err)
    if m:
        h, mi, s = m.groups()
        info["duration"] = int(h) * 3600 + int(mi) * 60 + float(s)
    m = re.search(r"Audio:\s*([^,\s]+)[^,]*,\s*(\d+)\s*Hz,\s*([^,]+)(?:,\s*([^,\n]+))?", err)
    if m:
        info["codec"], info["rate"], info["channels"] = m.group(1), int(m.group(2)), m.group(3).strip()
        fmt = m.group(4) or ""
        b = re.search(r"\((\d+) bit\)", fmt)
        info["bits"] = int(b.group(1)) if b else (16 if "s16" in fmt else 32 if "s32" in fmt else 0)
    _PROBE_CACHE[key] = info
    return info


def cover_source(slug: str) -> Path | None:
    """配信用ジャケットの元。専用に上げた正方形があればそれ、無ければ動画の背景。"""
    d = store.track_dir(slug)
    for n in ("release_cover.png", "cover.png"):
        if (d / n).exists():
            return d / n
    return None


def cover_plan(src: Path) -> dict:
    """元画像から、どの大きさの正方形を作れるか。"""
    with Image.open(src) as im:
        w, h = im.size
    side = min(w, h)
    out = COVER_BEST if side >= COVER_BEST else max(side, COVER_MIN)
    return {"width": w, "height": h, "square": w == h, "side": side,
            "out": out, "upscaled": out > side}


def make_cover(src: Path, dest: Path) -> Path:
    """中央を正方形に切り抜いて RGB の JPG にする。"""
    plan = cover_plan(src)
    with Image.open(src) as im:
        im = im.convert("RGB")
        w, h = im.size
        s = min(w, h)
        im = im.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s))
        if im.size[0] != plan["out"]:
            im = im.resize((plan["out"], plan["out"]), Image.LANCZOS)
        im.save(dest, "JPEG", quality=95, subsampling=0)
    return dest


# ---------------------------------------------------------------- 点検
def _item(key: str, level: str, label: str, detail: str = "") -> dict:
    return {"key": key, "level": level, "label": label, "detail": detail}


def check(slug: str, rel: dict | None = None) -> list[dict]:
    """ディストリビューターに出す前の点検。level は ok / warn / error / info。"""
    rel = rel or load(slug)
    m = rel["meta"]
    out: list[dict] = []
    d = store.track_dir(slug)

    # --- 音源 ---
    master = master_path(slug)
    if master:
        p = probe(master)
        if p["rate"] and p["rate"] < 44100:
            out.append(_item("audio", "error", "音源のサンプリング周波数が足りません",
                             f"{p['rate']} Hz です。44100 Hz 以上が必要です"))
        else:
            bits = f" / {p['bits']} bit" if p["bits"] else ""
            out.append(_item("audio", "ok", "可逆圧縮の原本があります",
                             f"{master.name}（{p['rate']} Hz{bits}, {p['duration']:.0f} 秒）"))
    elif (d / "music.mp3").exists():
        out.append(_item("audio", "warn", "原本が MP3 しかありません",
                         "配信は WAV / FLAC が推奨です。Suno の有料プランなら WAV を"
                         "ダウンロードして「原本を差し替え」から入れてください。"
                         "このまま書き出すと MP3 を WAV に広げたもの（音質は MP3 のまま）になります"))
    else:
        out.append(_item("audio", "error", "音源がありません"))

    # --- ジャケット ---
    src = cover_source(slug)
    if not src:
        out.append(_item("cover", "error", "ジャケット画像がありません"))
    else:
        c = cover_plan(src)
        crop = "" if c["square"] else f"（{c['width']}×{c['height']} の中央を正方形に切り抜きます）"
        if c["side"] >= COVER_BEST:
            out.append(_item("cover", "ok", f"ジャケットは {COVER_BEST}×{COVER_BEST} で書き出せます", crop))
        elif c["side"] >= COVER_MIN:
            out.append(_item("cover", "warn", f"ジャケットが {c['side']}×{c['side']} です",
                             f"受け付けられる大きさですが、{COVER_BEST}×{COVER_BEST} が推奨です。"
                             f"正方形の大きい画像を「配信用ジャケット」に入れると良くなります{crop}"))
        else:
            out.append(_item("cover", "warn", f"ジャケットが小さすぎます（{c['side']}×{c['side']}）",
                             f"{COVER_MIN}×{COVER_MIN} まで引き伸ばして書き出すのでぼやけます。"
                             f"正方形の大きい画像を「配信用ジャケット」に入れてください{crop}"))
        if src.name == "cover.png":
            out.append(_item("cover_text", "ok", "ジャケットに余計な文字は入りません",
                             "サムネイル（文字入り）ではなく、文字の無い背景から作ります"))

    # --- 必須の入力 ---
    labels = {"artist": "アーティスト名", "title": "曲名", "genre": "ジャンル",
              "release_date": "公開日"}
    missing = [labels[k] for k in labels if not m.get(k)]
    if missing:
        out.append(_item("meta", "error", "入力が足りません", "、".join(missing)))
    else:
        out.append(_item("meta", "ok", "必須の項目は入っています"))

    # --- 公開日 ---
    if m.get("release_date"):
        try:
            day = dt.date.fromisoformat(m["release_date"])
            left = (day - dt.date.today()).days
            if left < 0:
                out.append(_item("date", "warn", "公開日が過去の日付です",
                                 "ディストリビューターによっては当日扱いになります"))
            elif left < PITCH_DAYS:
                out.append(_item("date", "warn", f"公開日まで {left} 日しかありません",
                                 f"Spotify for Artists でプレイリストに売り込めるのは"
                                 f"公開日の {PITCH_DAYS} 日以上前までです。"
                                 f"審査にも数日かかるので、2〜3週間先を勧めます"))
            else:
                out.append(_item("date", "ok", f"公開日まで {left} 日あります"))
        except ValueError:
            out.append(_item("date", "error", "公開日の書き方が違います", "YYYY-MM-DD で入れてください"))

    # --- AI と権利 ---
    if m.get("ai_generated"):
        plan = (m.get("suno_plan") or "").lower()
        if m.get("ai_tool", "").lower().startswith("suno"):
            if plan == "free":
                out.append(_item("rights", "error", "無料プランで作った曲は配信できません",
                                 "Suno は、有料プラン（Pro / Premier）に入っている間に作った曲に"
                                 "しか商用の権利を与えません。あとから加入しても遡りません"))
            elif plan in ("pro", "premier"):
                out.append(_item("rights", "ok", f"Suno {plan.title()} で作った曲です",
                                 "作った時点で有料プランなら商用利用できます"))
            else:
                out.append(_item("rights", "warn", "作ったときの Suno のプランが未入力です",
                                 "商用で使えるのは Pro / Premier で作った曲だけです"))
        out.append(_item("ai", "info", "申請のときに AI の使用を申告してください",
                         "ディストリビューターの申請画面で AI 生成であることを必ず申告します。"
                         "申告しないと、あとから収益を取り消されることがあります"))
        if m.get("distributor") == "TuneCore":
            out.append(_item("distributor", "error", "TuneCore は AI だけで作った曲を配信しません",
                             "TuneCore は 100% AI 生成の作品を扱わないと明言しています。"
                             "DistroKid など AI 作品を受け付けるところを選んでください"))
        elif m.get("distributor") == "TuneCore Japan":
            out.append(_item("distributor", "warn", "TuneCore Japan の AI 作品の扱いを確認してください",
                             "TuneCore（米国）は 100% AI 生成を扱いません。日本法人の規約も"
                             "申請前に確かめてください"))

    # --- 歌詞 ---
    if not m.get("instrumental") and not (m.get("lyrics") or "").strip():
        out.append(_item("lyrics", "warn", "歌詞が入っていません",
                         "歌ものなら、歌詞を入れておくと Spotify などに表示されます"))

    if not m.get("distributor"):
        out.append(_item("distributor_set", "warn", "ディストリビューターが未選択です"))
    return out


def summary(items: list[dict]) -> dict:
    """件数。info（申請時の注意書き）は数えない。"""
    return {lv: sum(1 for i in items if i["level"] == lv) for lv in ("ok", "warn", "error")}


# ---------------------------------------------------------------- 書き出し
def export(slug: str) -> Path:
    """ディストリビューターに上げる一式を release/ にまとめ、release.zip を作る。"""
    rel = load(slug)
    items = check(slug, rel)
    errors = [i for i in items if i["level"] == "error"]
    if errors:
        raise ValueError("先に直すところがあります: " + " / ".join(i["label"] for i in errors))

    d = store.track_dir(slug)
    out = d / "release"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    m = rel["meta"]

    # 音源: WAV の原本はそのまま、それ以外は WAV にする（ビット深度は保つ）
    master = master_path(slug)
    src = master or (d / "music.mp3")
    wav = out / "audio.wav"
    if src.suffix.lower() == ".wav":
        shutil.copyfile(src, wav)
    else:
        bits = probe(src)["bits"]
        codec = "pcm_s24le" if bits >= 24 else "pcm_s16le"
        rate = max(44100, probe(src)["rate"] or 44100)
        r = subprocess.run([make_video.ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
                            "-i", str(src), "-vn", "-c:a", codec, "-ar", str(rate), str(wav)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("音源を WAV にできませんでした: " + r.stderr.strip()[-200:])

    make_cover(cover_source(slug), out / "cover.jpg")

    if not m.get("instrumental") and m.get("lyrics", "").strip():
        (out / "lyrics.txt").write_text(m["lyrics"].strip() + "\n", encoding="utf-8")

    info = probe(wav)
    meta = {**m, "duration_sec": round(info["duration"], 2),
            "audio": {"file": "audio.wav", "rate": info["rate"], "bits": info["bits"]},
            "cover": {"file": "cover.jpg"}}
    (out / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8")
    (out / "metadata.txt").write_text(_form_text(meta), encoding="utf-8")

    zpath = d / "release.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(out.iterdir()):
            z.write(f, f"{slug}/{f.name}")
    return zpath


def _width(s: str) -> int:
    """等幅表示での幅。全角は2、半角は1と数える。"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def _form_text(m: dict) -> str:
    """ディストリビューターの入力欄に写しやすい形。"""
    yes = lambda b: "はい" if b else "いいえ"               # noqa: E731
    rows = [
        ("アーティスト名", m["artist"]), ("曲名", m["title"]), ("バージョン", m["version"]),
        ("ジャンル", m["genre"]), ("サブジャンル", m["subgenre"]),
        ("公開日", m["release_date"]), ("レーベル", m["label"]),
        ("インスト（歌なし）", yes(m["instrumental"])),
        ("歌詞の言語", "" if m["instrumental"] else m["language"]),
        ("作曲者", m["composer"]), ("作詞者", m["lyricist"]),
        ("露骨な表現", yes(m["explicit"])),
        ("AI 生成", yes(m["ai_generated"])),
        ("AI ツール", f"{m['ai_tool']} {m['ai_model']}".strip() if m["ai_generated"] else ""),
        ("作ったときの Suno プラン", m["suno_plan"] if m["ai_generated"] else ""),
        ("ISRC", m["isrc"] or "（ディストリビューターが発行）"),
        ("UPC", m["upc"] or "（ディストリビューターが発行）"),
        ("長さ", f"{int(m['duration_sec'] // 60)}:{int(m['duration_sec'] % 60):02d}"),
    ]
    rows = [(k, v) for k, v in rows if v not in ("", None)]
    w = max(_width(k) for k, _ in rows)
    body = "\n".join(k + " " * (w - _width(k)) + "  " + str(v) for k, v in rows)
    return ("# 配信用メタデータ\n\n" + body + "\n\n"
            "音源: audio.wav / ジャケット: cover.jpg"
            + (" / 歌詞: lyrics.txt" if not m["instrumental"] and m.get("lyrics") else "") + "\n")


# ---------------------------------------------------------------- 一覧
def search_links(meta: dict) -> dict:
    q = f"{meta.get('artist', '')} {meta.get('title', '')}".strip()
    return {"spotify": "https://open.spotify.com/search/" + quote(q),
            "youtube_music": "https://music.youtube.com/search?q=" + quote(q)}


def overview() -> list[dict]:
    """全曲の配信状況。YouTube は投稿済みかどうかを曲の記録から読む。"""
    rows = []
    for t in store.list_tracks():
        rel = load(t["slug"])
        items = check(t["slug"], rel)
        rows.append({
            "slug": t["slug"], "title": t["title"],
            "youtube": {"status": "live" if t.get("youtube_url") else "none",
                        "url": t.get("youtube_url") or ""},
            "platforms": rel["platforms"],
            "release_date": rel["meta"]["release_date"],
            "checks": summary(items),
        })
    return rows
