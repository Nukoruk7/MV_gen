# -*- coding: utf-8 -*-
"""Gemini API で曲ごとのイラストを作る。

1曲につき、まず正方形の元絵（配信用ジャケット）を作り、それを参照させて
16:9 に広げたもの（動画の背景）を作る。同じ絵から作るので、Spotify と
YouTube で見た目が揃う。

画像AIには文字を描かせない。曲名はサムネイル生成（make_thumbnail.py）で
あとから乗せる。AI は日本語の文字をよく崩すうえ、配信用ジャケットは余計な
文字があると却下されることがあるため。

作った画像は候補として MEDIA_ROOT/<slug>/art/ に置き、使うと決めたものだけを
ジャケット（release_cover.png）や動画の背景（cover.png）に写す。どのモデル・
どのプロンプトで作ったかは art/index.json に残す（AI 使用の申告や、権利を
聞かれたときに答えられるように）。

料金は Google Cloud に請求される。Google AI Pro に付く月 $10 のクレジットを
使い切ると、登録したカードに請求が行くので、ここでも月の目安額で止める。
"""
from __future__ import annotations

import datetime as dt
import io
import os
import secrets
import shutil
from pathlib import Path

from PIL import Image

from . import store

MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image-preview")
COVER_SIZE = os.getenv("GEMINI_COVER_SIZE", "4K")          # 4K なら 3000×3000 を拡大なしで満たす
BACKGROUND_SIZE = os.getenv("GEMINI_BACKGROUND_SIZE", "2K")  # 動画は 1920×1080 なので 2K で足りる
SIZES = ("1K", "2K", "4K")

# 1枚あたりの目安（米ドル）。gemini-3.1-flash-image-preview の出力料金（2026年）。
# 参照画像を渡すときの入力分はごくわずかなので、少しだけ足しておく。
# 正確な請求額は Google Cloud コンソールで見る。ここは使いすぎを止めるための目安。
PRICE_USD = {"1K": 0.067, "2K": 0.101, "4K": 0.151}
REFERENCE_USD = 0.001

DEFAULT_STYLE = ("soft anime-style illustration, gentle pastel colors, lo-fi aesthetic, "
                 "cinematic lighting, rich detailed background")
NO_TEXT = ("absolutely no text, no letters, no words, no numbers, no logos, no signature, "
           "no watermark, no frame, no border")
COMPOSITION = {
    "cover": "square album cover artwork with one clear focal point and a balanced composition",
    "background": ("a wide 16:9 scene. A circular audio visualizer will be drawn over the center "
                   "and small captions in the corners, so keep the center and the four corners calm "
                   "and uncluttered"),
}
KINDS = {"cover": "1:1", "background": "16:9"}


class ImageGenError(Exception):
    quiet = True          # ジョブのログにトレースバックを出さない（理由は文面で分かる）


# ---------------------------------------------------------------- 設定と使用量
def api_key() -> str:
    return os.getenv("GEMINI_API_KEY", "").strip()


def budget_usd() -> float:
    try:
        return float(os.getenv("GEMINI_MONTHLY_BUDGET_USD", "10"))
    except ValueError:
        return 10.0


def size_for(kind: str) -> str:
    s = COVER_SIZE if kind == "cover" else BACKGROUND_SIZE
    return s if s in SIZES else "2K"


def estimate(kind: str, with_reference: bool) -> float:
    return PRICE_USD[size_for(kind)] + (REFERENCE_USD if with_reference else 0.0)


_USAGE = store.DATA_ROOT / "imagegen_usage.json"


def _month() -> str:
    return dt.date.today().strftime("%Y-%m")


def usage() -> dict:
    """今月の使用量（目安）。"""
    u = store.read_json(_USAGE, {}).get(_month(), {})
    spent = round(float(u.get("usd", 0.0)), 3)
    return {"month": _month(), "usd": spent, "images": int(u.get("images", 0)),
            "budget_usd": budget_usd(), "left_usd": round(max(0.0, budget_usd() - spent), 3)}


def _add_usage(usd: float) -> None:
    all_ = store.read_json(_USAGE, {})
    m = all_.setdefault(_month(), {"usd": 0.0, "images": 0})
    m["usd"] = round(float(m.get("usd", 0.0)) + usd, 4)
    m["images"] = int(m.get("images", 0)) + 1
    store.write_json(_USAGE, all_)


def status() -> dict:
    return {"configured": bool(api_key()), "model": MODEL,
            "sizes": {"cover": size_for("cover"), "background": size_for("background")},
            "estimate_usd": {k: estimate(k, k == "background") for k in KINDS},
            "usage": usage(), "style": style()}


def style() -> str:
    return store.settings().get("art_style") or DEFAULT_STYLE


def save_style(text: str) -> str:
    store.save_settings({"art_style": (text or "").strip()})
    return style()


# ---------------------------------------------------------------- 曲ごとの候補
def _dir(slug: str) -> Path:
    return store.track_dir(slug) / "art"


def _index(slug: str) -> dict:
    return store.read_json(_dir(slug) / "index.json", {"scene": "", "items": []})


def _save_index(slug: str, idx: dict) -> None:
    store.write_json(_dir(slug) / "index.json", idx)


def default_scene(rec: dict) -> str:
    """曲の情報から場面の説明を下書きする。画面で書き換えてもらう前提。"""
    parts = [f'A scene that matches the mood of a song titled "{rec.get("title", "")}"']
    if rec.get("style"):
        parts.append(f"music style: {rec['style']}")
    if rec.get("music_prompt"):
        parts.append(rec["music_prompt"])
    return ", ".join(parts)


def track_art(slug: str) -> dict:
    rec = store.load_track(slug) or {}
    idx = _index(slug)
    items = [dict(i, url=f"/media/{slug}/art/{i['file']}") for i in idx["items"]
             if (_dir(slug) / i["file"]).exists()]
    return {"scene": idx.get("scene") or default_scene(rec), "scene_is_default": not idx.get("scene"),
            "items": sorted(items, key=lambda i: -i["created"])}


def save_scene(slug: str, scene: str) -> None:
    idx = _index(slug)
    idx["scene"] = (scene or "").strip()
    _save_index(slug, idx)


def build_prompt(kind: str, scene: str, with_reference: bool) -> str:
    if kind == "background" and with_reference:
        return (f"Using the provided image as the reference, create a wide 16:9 version of the same "
                f"artwork: the same world, style, colors and lighting. Extend the scene naturally to "
                f"the left and right. {COMPOSITION['background']}. Style: {style()}. {NO_TEXT}.")
    return f"{scene}. {COMPOSITION[kind]}. Style: {style()}. {NO_TEXT}."


# ---------------------------------------------------------------- 生成
def _client():
    if not api_key():
        raise ImageGenError("GEMINI_API_KEY が設定されていません。.env に API キーを入れてアプリを起動し直してください")
    from google import genai
    from google.genai import types
    base = os.getenv("GEMINI_BASE_URL")                  # 試験用に差し替えられるようにしておく
    opts = types.HttpOptions(base_url=base) if base else None
    return genai.Client(api_key=api_key(), http_options=opts)


def _reference_bytes(path: Path) -> bytes:
    """参照画像は縮めて JPEG で送る（4K の PNG をそのまま送ると重い）。"""
    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((1536, 1536), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=90)
        return buf.getvalue()


def generate(slug: str, kind: str, scene: str | None = None, reference: str | None = None,
             log=print) -> dict:
    """候補を1枚作って art/ に置き、その記録を返す。"""
    from google.genai import types

    if kind not in KINDS:
        raise ImageGenError("kind は cover か background です")
    rec = store.load_track(slug)
    if not rec:
        raise ImageGenError("その曲は見つかりません")

    ref_path = None
    if reference:
        hit = next((i for i in _index(slug)["items"] if i["id"] == reference), None)
        if not hit:
            raise ImageGenError("参照する画像が見つかりません")
        ref_path = _dir(slug) / hit["file"]

    cost = estimate(kind, ref_path is not None)
    u = usage()
    if u["usd"] + cost > u["budget_usd"]:
        raise ImageGenError(
            f"今月の目安額 ${u['budget_usd']:.2f} を超えるので止めました（使用済み ${u['usd']:.2f}、"
            f"この1枚 ${cost:.3f}）。続けるなら .env の GEMINI_MONTHLY_BUDGET_USD を上げてください")

    scene = (scene or "").strip() or track_art(slug)["scene"]
    prompt = build_prompt(kind, scene, ref_path is not None)
    contents: list = [prompt]
    if ref_path:
        contents = [types.Part.from_bytes(data=_reference_bytes(ref_path), mime_type="image/jpeg"), prompt]

    size, aspect = size_for(kind), KINDS[kind]
    log(f"[+] {MODEL} / {aspect} / {size}（目安 ${cost:.3f}）")
    log(f"[+] プロンプト: {prompt}")
    config = types.GenerateContentConfig(
        response_modalities=["TEXT", "IMAGE"],
        image_config=types.ImageConfig(aspect_ratio=aspect, image_size=size),
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
    # Client は with で持っておく。_client().models... と一時オブジェクトのまま使うと、
    # 呼び出しの途中で片付けられて通信が閉じられてしまう。
    try:
        with _client() as client:
            resp = client.models.generate_content(model=MODEL, contents=contents, config=config)
    except ImageGenError:
        raise
    except Exception as e:                                        # noqa: BLE001
        raise ImageGenError(_explain(e)) from None

    data, note = _pick_image(resp)
    if data is None:
        raise ImageGenError("画像が返ってきませんでした" + (f"（{note}）" if note else "")
                            + "。場面の説明を変えてもう一度試してください")

    d = _dir(slug)
    d.mkdir(parents=True, exist_ok=True)
    item_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
    fname = f"{kind}-{item_id}.png"
    with Image.open(io.BytesIO(data)) as im:
        im.convert("RGB").save(d / fname)
        w, h = im.size
    _add_usage(cost)

    item = {"id": item_id, "kind": kind, "file": fname, "width": w, "height": h,
            "model": MODEL, "size": size, "aspect": aspect, "scene": scene, "prompt": prompt,
            "reference": reference, "cost_usd": cost, "created": store.now(), "used_as": []}
    idx = _index(slug)
    idx["items"].append(item)
    if kind == "cover" and not idx.get("scene"):
        idx["scene"] = scene                               # 最初に使った場面を覚えておく
    _save_index(slug, idx)
    log(f"✔ {w}×{h} の画像ができました（{fname}）")
    return item


def _pick_image(resp) -> tuple[bytes | None, str]:
    """応答から画像を取り出す。無ければ理由（安全フィルタ等）を返す。"""
    notes = []
    fb = getattr(resp, "prompt_feedback", None)
    if fb is not None and getattr(fb, "block_reason", None):
        notes.append(f"入力が止められました: {fb.block_reason}")
    for cand in getattr(resp, "candidates", None) or []:
        content = getattr(cand, "content", None)
        for part in (getattr(content, "parts", None) or []):
            inline = getattr(part, "inline_data", None)
            if inline is not None and getattr(inline, "data", None):
                return inline.data, ""
            if getattr(part, "text", None):
                notes.append(part.text.strip()[:200])
        reason = getattr(cand, "finish_reason", None)
        if reason and str(reason) not in ("FinishReason.STOP", "STOP"):
            notes.append(f"終了理由: {reason}")
    return None, " / ".join(n for n in notes if n)


def _explain(e: Exception) -> str:
    code = getattr(e, "code", None) or getattr(e, "status_code", None)
    msg = str(getattr(e, "message", "") or e)
    # 2026年3月から AI Studio の請求は「前払い」が基本。残高が0だと、Google AI Pro に
    # 付く月 $10 のクレジットも使われずに止まる（402 か 429 で返ってくる）。
    if "prepay" in msg.lower() or code == 402:
        return ("Gemini API の前払い残高が 0 です。AI Studio（https://ai.studio/projects）でこのキーの"
                "プロジェクトを開き、Billing から前払いで入金してください（最低 $5〜10）。前払い方式では残高が 0 だと、"
                "Google AI Pro のクレジット（月 $10）も使われません。入金するとクレジットが先に使われ、"
                "入金した分はその後に使われます。API キーの設定は合っています")
    if code in (401, 403) or "API key" in msg or "PERMISSION_DENIED" in msg:
        return ("API キーが使えませんでした。キーが正しいか、そのプロジェクトで請求先（Cloud Billing）が"
                f"有効になっているかを確かめてください（{code}）")
    if code == 404 or "not found" in msg.lower():
        return (f"モデル {MODEL} が見つかりません。提供が終わった可能性があります。"
                ".env の GEMINI_IMAGE_MODEL を今のモデル名に変えてください")
    if code == 429 or "RESOURCE_EXHAUSTED" in msg:
        return "回数の上限に達しました。しばらく待つか、請求先が有効か確かめてください"
    return f"Gemini API のエラー: {msg[:300]}"


# ---------------------------------------------------------------- 使う・消す
def adopt(slug: str, item_id: str, target: str) -> Path:
    """候補を実際に使う。target は release_cover（配信用ジャケット）か background（動画の背景）。"""
    idx = _index(slug)
    item = next((i for i in idx["items"] if i["id"] == item_id), None)
    if not item:
        raise ImageGenError("その画像は見つかりません")
    names = {"release_cover": "release_cover.png", "background": "cover.png"}
    if target not in names:
        raise ImageGenError("使い道は release_cover か background です")
    dest = store.track_dir(slug) / names[target]
    shutil.copyfile(_dir(slug) / item["file"], dest)
    if target not in item["used_as"]:
        item["used_as"].append(target)
    for other in idx["items"]:                              # 同じ使い道は1枚だけ
        if other is not item and target in other.get("used_as", []):
            other["used_as"].remove(target)
    _save_index(slug, idx)
    return dest


def delete(slug: str, item_id: str) -> None:
    idx = _index(slug)
    item = next((i for i in idx["items"] if i["id"] == item_id), None)
    if not item:
        return
    (_dir(slug) / item["file"]).unlink(missing_ok=True)
    idx["items"] = [i for i in idx["items"] if i["id"] != item_id]
    _save_index(slug, idx)
