# -*- coding: utf-8 -*-
"""music studio — 曲と画像から動画を作り、YouTube へ投稿するまでのWebアプリ。

    python3 -m server.app          # http://localhost:8000

画面(static/index.html)から叩かれるAPIをすべてここで受ける。
重い処理（動画の書き出し・投稿）は server/jobs.py のバックグラウンドに逃がし、
画面は /api/jobs/<id> を覗いて進捗を出す。
"""
from __future__ import annotations

import dataclasses
import io
import os
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT))                    # make_video.py を読み込めるようにする

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile  # noqa: E402
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,  # noqa: E402
                               RedirectResponse, Response)
from fastapi.staticfiles import StaticFiles  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402

from . import imagegen, jobs, release, store, youtube  # noqa: E402

import make_thumbnail  # noqa: E402
import make_video  # noqa: E402

STATIC = ROOT / "static"
DELETE_AFTER_UPLOAD = (os.getenv("DELETE_VIDEO_AFTER_UPLOAD", "true").lower()
                       in ("1", "true", "yes", "on"))
LINKS = {
    "suno": os.getenv("SUNO_URL", "https://suno.com/create"),
    "github": os.getenv("GITHUB_REPO_URL", "https://github.com/nukolook7-sketch/Music"),
    "youtube_studio": "https://studio.youtube.com",
    "youtube_music": "https://music.youtube.com",
    "spotify_artists": "https://artists.spotify.com",
    "distrokid": "https://distrokid.com/dashboard/",
    # 自分の動画が Content ID で申し立てられたときに外す場所（動画ごとにしか外せない）
    "distrokid_allowlist": "https://distrokid.com/youtubeAllowlist",
}

app = FastAPI(title="music studio", docs_url=None, redoc_url=None)


@app.exception_handler(StarletteHTTPException)
async def _as_json(_request: Request, exc: StarletteHTTPException):
    """画面側は {error: ...} を読むので、エラーも必ずJSONで返す。"""
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


def bad(msg: str, code: int = 400):
    return HTTPException(status_code=code, detail=msg)


def need(slug: str) -> dict:
    try:
        rec = store.load_track(slug)
    except ValueError as e:
        raise bad(str(e))
    if not rec:
        raise bad("その曲は見つかりません", 404)
    return rec


# ================================================================ 画面
# 画面のHTMLは毎回ディスクから読み直す。ブラウザにも残させない
# （git pull したのに古い画面が出る、という事故を防ぐため）。
NO_CACHE = {"Cache-Control": "no-store, must-revalidate", "Pragma": "no-cache"}


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8"), headers=NO_CACHE)


@app.get("/static/editor.html", response_class=HTMLResponse)
def editor():
    """動画エディタは編集の本体と同じ1ファイルを使う（リポジトリ直下）。"""
    return HTMLResponse((ROOT / "editor.html").read_text(encoding="utf-8"), headers=NO_CACHE)


# ================================================================ トラック
@app.get("/api/tracks")
def api_tracks():
    return store.list_tracks()


@app.get("/api/tracks/{slug}")
def api_track(slug: str):
    return need(slug)


@app.post("/api/tracks")
async def api_track_create(
    title: str = Form(...), subtitle: str = Form(""), description: str = Form(""),
    tags: str = Form(""), file: UploadFile = File(...), cover: UploadFile | None = File(None),
):
    title = title.strip()
    if not title:
        raise bad("タイトルを入力してください")
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    rec = store.new_track(title, subtitle.strip(), description, tag_list)
    d = store.track_dir(rec["slug"])
    warning = None
    try:
        await save_audio(file, d / "music.mp3")
        if cover is not None and cover.filename:
            warning = await save_image(cover, d / "cover.png")
    except Exception as e:                                        # noqa: BLE001
        store.delete_track(rec["slug"])
        raise bad(f"保存に失敗しました: {e}")
    refresh_thumbnail(rec["slug"])
    return {"slug": rec["slug"], "warning": warning}


@app.delete("/api/tracks/{slug}")
def api_track_delete(slug: str):
    need(slug)
    store.delete_track(slug)
    return {"ok": True}


async def save_audio(up: UploadFile, dest: Path) -> None:
    """mp3はそのまま、それ以外（wav等）はmp3に変換して置く。

    動画と YouTube には mp3 で足りるが、Spotify などへの配信には可逆圧縮の
    原本が要る。WAV / FLAC / AIFF で上げられたときは master.<ext> として残す。
    """
    raw = dest.with_suffix(".upload" + Path(up.filename or "").suffix.lower())
    with raw.open("wb") as f:
        shutil.copyfileobj(up.file, f)
    if raw.suffix == ".upload.mp3" or raw.name.endswith(".mp3"):
        raw.replace(dest)
        return
    if raw.suffix in release.LOSSLESS_EXT:
        release.keep_master(raw, dest.parent)       # mp3 に変換する前に原本を写しておく
    ff = make_video.ffmpeg_exe()
    r = subprocess.run([ff, "-y", "-hide_banner", "-loglevel", "error", "-i", str(raw),
                        "-c:a", "libmp3lame", "-b:a", "320k", str(dest)],
                       capture_output=True, text=True)
    raw.unlink(missing_ok=True)
    if r.returncode != 0 or not dest.exists():
        raise RuntimeError("音声ファイルを読み込めませんでした")


async def save_image(up: UploadFile, dest: Path) -> str | None:
    from PIL import Image
    raw = dest.with_name("upload.bin")
    with raw.open("wb") as f:
        shutil.copyfileobj(up.file, f)
    try:
        with Image.open(raw) as im:
            im.convert("RGB").save(dest, "PNG")
    except Exception:                                             # noqa: BLE001
        raw.unlink(missing_ok=True)
        return "画像を読み込めなかったので、曲だけ追加しました"
    raw.unlink(missing_ok=True)
    return None


def thumbnail_path(slug: str) -> Path | None:
    d = store.track_dir(slug)
    return next((p for p in (d / "thumbnail.png", d / "thumbnail.jpg") if p.exists()), None)


def refresh_thumbnail(slug: str) -> str | None:
    """カバー画像か曲名が変わったらサムネイルを作り直す。

    サムネイルは cover.png と track.json から決まるので、元が変わったら
    その場で追従させる。ここで失敗しても本来の操作（曲やカバーの保存）は
    通してよいので、例外は握りつぶして名前だけ返す。
    """
    try:
        out = make_thumbnail.for_track(store.track_dir(slug))
    except Exception:                                             # noqa: BLE001
        return None
    return out.name if out else None


# ================================================================ カバー画像
@app.post("/api/cover")
async def api_cover(slug: str = Form(...), file: UploadFile = File(...)):
    rec = need(slug)
    warn = await save_image(file, store.track_dir(rec["slug"]) / "cover.png")
    if warn:
        raise bad("画像を読み込めませんでした")
    refresh_thumbnail(rec["slug"])
    return {"ok": True}


@app.get("/api/covers")
def api_covers():
    return store.list_covers()


@app.post("/api/covers/upload")
async def api_covers_upload(file: UploadFile = File(...)):
    cid = store.new_cover_id()
    dest = store.COVER_POOL / cid / "cover.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    warn = await save_image(file, dest)
    if warn:
        shutil.rmtree(dest.parent, ignore_errors=True)
        raise bad("画像を読み込めませんでした")
    return {"id": cid}


@app.delete("/api/covers/{cover_id}")
def api_cover_delete(cover_id: str):
    try:
        shutil.rmtree(store.cover_path(cover_id).parent, ignore_errors=True)
    except ValueError as e:
        raise bad(str(e))
    return {"ok": True}


@app.post("/api/tracks/{slug}/cover-from-pool")
async def api_cover_from_pool(slug: str, payload: dict):
    rec = need(slug)
    try:
        src = store.cover_path(payload.get("cover_id", ""))
    except ValueError as e:
        raise bad(str(e))
    if not src.exists():
        raise bad("その画像は見つかりません", 404)
    shutil.copyfile(src, store.track_dir(rec["slug"]) / "cover.png")
    refresh_thumbnail(rec["slug"])
    return {"ok": True}


# ================================================================ 見た目設定(brand.json)
@app.get("/api/tracks/{slug}/brand")
def api_brand_get(slug: str):
    import json
    need(slug)
    return json.loads(store.brand_for(slug).read_text(encoding="utf-8"))


@app.post("/api/tracks/{slug}/brand")
def api_brand_set(slug: str, payload: dict):
    need(slug)
    store.write_json(store.track_dir(slug) / "brand.json", payload)
    return {"ok": True}


@app.post("/api/brand")
def api_brand_default(payload: dict):
    """全曲の既定にする（data/brand.json に保存。Git管理下は触らない）。"""
    store.write_json(store.DATA_ROOT / "brand.json", payload)
    return {"ok": True}


# ================================================================ サムネイル
@app.get("/api/tracks/{slug}/thumbnail")
def api_thumb_get(slug: str):
    """サムネ画面の初期表示。上書きと、上書きが無いときの文字を返す。"""
    need(slug)
    d = store.track_dir(slug)
    b = make_video.Brand.load(store.brand_for(slug))
    return {
        "spec": make_thumbnail.load_spec(d),
        "defaults": make_thumbnail.defaults_for(d, store.brand_for(slug)),
        "look": {k: getattr(b, k) for k in make_thumbnail.LOOK_KEYS},
        "file": (t.name if (t := thumbnail_path(slug)) else None),
    }


@app.post("/api/tracks/{slug}/thumbnail")
def api_thumb_save(slug: str, payload: dict):
    rec = need(slug)
    if not rec["has_cover"]:
        raise bad("先にカバー画像を用意してください")
    d = store.track_dir(slug)
    make_thumbnail.save_spec(d, payload)
    name = refresh_thumbnail(slug)
    if not name:
        raise bad("サムネイルを作れませんでした")
    return {"ok": True, "file": name}


@app.delete("/api/tracks/{slug}/thumbnail")
def api_thumb_reset(slug: str):
    """曲ごとの上書きを捨てて、曲名と brand.json の既定に戻す。"""
    need(slug)
    make_thumbnail.clear_spec(store.track_dir(slug))
    refresh_thumbnail(slug)
    return {"ok": True}


@app.post("/api/tracks/{slug}/thumbnail/preview")
def api_thumb_preview(slug: str, payload: dict):
    """編集中の見た目を返す。保存はしない。

    打つたびに呼ばれるので、半分の大きさの JPEG にして速くしている
    （比率で組み立てているので、縮めても見え方は変わらない）。
    """
    rec = need(slug)
    if not rec["has_cover"]:
        raise bad("先にカバー画像を用意してください")
    d = store.track_dir(slug)
    b, title, subtitle = make_thumbnail.resolve(d, payload, store.brand_for(slug))
    b = dataclasses.replace(b, thumb_width=b.thumb_width // 2, thumb_height=b.thumb_height // 2)
    im = make_thumbnail.compose(b, d / "cover.png", title, subtitle)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return Response(buf.getvalue(), media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


@app.post("/api/generate/thumbnail")
def api_generate_thumbnail(payload: dict):
    rec = need(payload.get("slug", ""))
    if not rec["has_cover"]:
        raise bad("先にカバー画像を用意してください")
    name = refresh_thumbnail(rec["slug"])
    if not name:
        raise bad("サムネイルを作れませんでした")
    return {"ok": True, "file": name}


# ================================================================ 配信（Spotify / YouTube Music）
# 個人が曲を上げられる API はどちらにも無いので、ディストリビューターに出す一式を
# 整えて書き出し、公開されたかどうかを記録するところまでを受け持つ。
@app.get("/api/release/overview")
def api_release_overview():
    return {"rows": release.overview(), "settings": _release_settings(),
            "links": {k: LINKS[k] for k in ("distrokid", "spotify_artists", "youtube_music",
                                            "distrokid_allowlist")}}


def _release_settings() -> dict:
    s = store.settings()
    return {"release_artist": s.get("release_artist", ""), "release_label": s.get("release_label", ""),
            "distributor": s.get("distributor", ""), "suno_plan": s.get("suno_plan", ""),
            "distributors": list(release.DISTRIBUTORS)}


@app.post("/api/release/settings")
def api_release_settings(payload: dict):
    """全曲共通の既定（アーティスト名など）。曲ごとの値はこれより優先される。"""
    keep = {k: str(payload[k]).strip() for k in
            ("release_artist", "release_label", "distributor", "suno_plan") if k in payload}
    if keep.get("suno_plan") not in (None, "", "free", "pro", "premier"):
        raise bad("Suno のプランは free / pro / premier のどれかです")
    store.save_settings(keep)
    return _release_settings()


@app.get("/api/tracks/{slug}/release")
def api_release_get(slug: str):
    need(slug)
    rel = release.load(slug)
    items = release.check(slug, rel)
    d = store.track_dir(slug)
    master = release.master_path(slug)
    zp = d / "release.zip"
    return {**rel, "checks": items, "summary": release.summary(items),
            "search": release.search_links(rel["meta"]),
            "master": master.name if master else None,
            "release_cover": (d / "release_cover.png").exists(),
            "package": {"file": "release.zip", "ts": int(zp.stat().st_mtime)} if zp.exists() else None}


@app.post("/api/tracks/{slug}/release")
def api_release_save(slug: str, payload: dict):
    need(slug)
    try:
        release.save(slug, payload)
    except ValueError as e:
        raise bad(str(e))
    return api_release_get(slug)


@app.post("/api/tracks/{slug}/release/export")
def api_release_export(slug: str):
    need(slug)
    try:
        z = release.export(slug)
    except ValueError as e:
        raise bad(str(e))
    except RuntimeError as e:
        raise bad(str(e), 500)
    return {"ok": True, "file": z.name, "size": z.stat().st_size,
            "url": f"/media/{slug}/{z.name}?ts={int(z.stat().st_mtime)}"}


@app.post("/api/tracks/{slug}/master")
async def api_master(slug: str, file: UploadFile = File(...)):
    """配信用の原本（WAV / FLAC / AIFF）。動画用の mp3 はそのまま残す。"""
    need(slug)
    ext = Path(file.filename or "").suffix.lower()
    if ext not in release.LOSSLESS_EXT:
        raise bad("原本は WAV / FLAC / AIFF で上げてください（MP3 は非可逆なので配信には向きません）")
    d = store.track_dir(slug)
    raw = d / ("upload" + ext)
    with raw.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    try:
        info = release.probe(raw)
        if not info["rate"]:
            raise bad("音声として読めませんでした")
        master = release.keep_master(raw, d)
    finally:
        raw.unlink(missing_ok=True)
    return {"ok": True, "file": master.name, "info": release.probe(master)}


@app.post("/api/tracks/{slug}/release-cover")
async def api_release_cover(slug: str, file: UploadFile = File(...)):
    """配信用の正方形ジャケット。動画の背景（16:9）とは別に持てる。"""
    need(slug)
    dest = store.track_dir(slug) / "release_cover.png"
    if await save_image(file, dest):
        raise bad("画像を読み込めませんでした")
    return {"ok": True, "plan": release.cover_plan(dest)}


@app.delete("/api/tracks/{slug}/release-cover")
def api_release_cover_delete(slug: str):
    need(slug)
    (store.track_dir(slug) / "release_cover.png").unlink(missing_ok=True)
    return {"ok": True}


# ================================================================ イラスト（Gemini API）
@app.get("/api/art/status")
def api_art_status():
    return imagegen.status()


@app.post("/api/art/style")
def api_art_style(payload: dict):
    """チャンネル共通の画風。曲ごとの場面と組み合わせてプロンプトになる。"""
    imagegen.save_style(payload.get("style", ""))
    return imagegen.status()


@app.get("/api/tracks/{slug}/art")
def api_art_get(slug: str):
    need(slug)
    return {**imagegen.track_art(slug), "status": imagegen.status()}


@app.post("/api/tracks/{slug}/art/scene")
def api_art_scene(slug: str, payload: dict):
    need(slug)
    imagegen.save_scene(slug, payload.get("scene", ""))
    return imagegen.track_art(slug)


@app.post("/api/tracks/{slug}/art/generate")
def api_art_generate(slug: str, payload: dict):
    """候補を1枚作る。数十秒かかるのでジョブで走らせる。料金が掛かる操作。"""
    need(slug)
    kind = payload.get("kind", "cover")
    if kind not in imagegen.KINDS:
        raise bad("kind は cover か background です")
    if kind == "background" and not payload.get("reference"):
        raise bad("背景は元にするジャケットを選んでから作ります")
    if not imagegen.api_key():
        raise bad("GEMINI_API_KEY が設定されていません。README の手順で .env に入れてください")
    if jobs.running_for(slug):
        raise bad("この曲の処理がすでに動いています")
    scene = payload.get("scene")
    if scene is not None:
        imagegen.save_scene(slug, scene)

    def work(job: jobs.Job):
        job.log(f"=== イラストを作成（{'ジャケット' if kind == 'cover' else '動画の背景'}）")
        imagegen.generate(slug, kind, scene=scene, reference=payload.get("reference"), log=job.log)
        job.log(f"[+] 今月の目安 ${imagegen.usage()['usd']:.2f} / ${imagegen.budget_usd():.2f}")

    return {"job_id": jobs.start("art", slug, work).id}


@app.post("/api/tracks/{slug}/art/{item_id}/adopt")
def api_art_adopt(slug: str, item_id: str, payload: dict):
    need(slug)
    target = payload.get("target", "")
    try:
        imagegen.adopt(slug, item_id, target)
    except imagegen.ImageGenError as e:
        raise bad(str(e))
    thumb = refresh_thumbnail(slug) if target == "background" else None   # 背景が変わったらサムネも
    return {"ok": True, "thumbnail": thumb, **imagegen.track_art(slug)}


@app.delete("/api/tracks/{slug}/art/{item_id}")
def api_art_delete(slug: str, item_id: str):
    need(slug)
    imagegen.delete(slug, item_id)
    return imagegen.track_art(slug)


# ================================================================ YouTube の数字
@app.get("/api/youtube/stats")
def api_youtube_stats():
    """投稿済みの曲ごとの再生数と、チャンネルの概要。"""
    tracks = [t for t in store.list_tracks() if t.get("youtube_id")]
    try:
        stats = youtube.video_stats([t["youtube_id"] for t in tracks])
    except Exception as e:                                        # noqa: BLE001
        raise bad(f"YouTube から読めませんでした: {youtube.explain(e)}")
    return {
        "channel": youtube.channel(),
        "videos": [{"slug": t["slug"], "title": t["title"], "url": t["youtube_url"],
                    **stats.get(t["youtube_id"], {})} for t in tracks],
    }


# ================================================================ 動画の書き出し
@app.post("/api/generate/video")
def api_generate_video(payload: dict):
    rec = need(payload.get("slug", ""))
    if not rec["has_music"] or not rec["has_cover"]:
        raise bad("曲とカバー画像の両方が必要です")
    if jobs.running_for(rec["slug"]):
        raise bad("この曲の処理がすでに動いています")

    d = store.track_dir(rec["slug"])
    out = d / "video.mp4"

    def work(job: jobs.Job):
        job.log(f"=== 動画を作成: {rec['title']}")
        job.log(f"[+] 設定: {store.brand_for(rec['slug']).name}")
        job.run_process([
            sys.executable, str(ROOT / "make_video.py"),
            "--audio", str(d / "music.mp3"), "--bg", str(d / "cover.png"),
            "--title", rec["title"], "--subtitle", rec.get("subtitle") or "",
            "--brand", str(store.brand_for(rec["slug"])), "-o", str(out),
        ], "make_video.py")
        size = out.stat().st_size / 1e6
        job.log(f"✔ 完成しました（{size:.1f} MB）")
        name = refresh_thumbnail(rec["slug"])
        job.log(f"[+] サムネイル: {name}" if name else "[!] サムネイルは作れませんでした")
        store.save_track(store.strip(rec))

    return {"job_id": jobs.start("video", rec["slug"], work).id}


# ================================================================ YouTube 投稿
@app.post("/api/upload")
def api_upload(payload: dict):
    rec = need(payload.get("slug", ""))
    video = store.track_dir(rec["slug"]) / "video.mp4"
    if not video.exists():
        raise bad("先に動画を作成してください")
    if rec.get("youtube_url"):
        raise bad("この曲はすでに投稿済みです")
    if not youtube.credentials():
        raise bad("YouTube と連携していません。アカウント画面から接続してください")
    if jobs.running_for(rec["slug"]):
        raise bad("この曲の処理がすでに動いています")

    privacy = store.settings()["privacy"]

    def work(job: jobs.Job):
        job.log(f"=== YouTube へ投稿: {rec['title']}")
        res = youtube.upload(job, rec, video, privacy)

        # サムネイルの設定は投稿のあと。ここで失敗しても動画はもう上がって
        # いるので、投稿自体は成功として扱い、理由だけログに残す。
        if not thumbnail_path(rec["slug"]):
            refresh_thumbnail(rec["slug"])          # 古い曲にはまだ無いので作る
        thumb = thumbnail_path(rec["slug"])
        if thumb:
            try:
                youtube.set_thumbnail(res["id"], thumb)
                job.log(f"[+] サムネイルを設定しました（{thumb.name}）")
            except Exception as e:                                # noqa: BLE001
                job.log(f"[!] サムネイルは設定できませんでした: {youtube.explain(e)}")
        else:
            job.log("[!] サムネイル画像が無いので、YouTube が自動で選んだ静止画になります")

        fresh = store.load_track(rec["slug"]) or rec
        fresh["youtube_id"], fresh["youtube_url"] = res["id"], res["url"]
        store.save_track(store.strip(fresh))
        job.log(f"✔ 投稿が完了しました: {res['url']}")
        if DELETE_AFTER_UPLOAD:
            mb = video.stat().st_size / 1e6
            video.unlink(missing_ok=True)
            job.log(f"[+] 保管容量の節約のため、手元の動画を削除しました（{mb:.1f} MB）")

    return {"job_id": jobs.start("upload", rec["slug"], work).id}


# ================================================================ ジョブ
@app.get("/api/jobs/{job_id}")
def api_job(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise bad("そのジョブは見つかりません", 404)
    return job.as_dict()


@app.post("/api/jobs/{job_id}/cancel")
def api_job_cancel(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise bad("そのジョブは見つかりません", 404)
    job.cancel()
    return {"ok": True}


# ================================================================ 設定・プロンプト
@app.get("/api/description-template")
def api_template():
    return {"template": store.settings()["description_template"]}


@app.post("/api/description-template")
def api_template_save(payload: dict):
    store.save_settings({"description_template": payload.get("template", "")})
    return {"ok": True}


@app.get("/api/presets")
def api_presets():
    return store.presets()


@app.post("/api/presets")
def api_preset_add(payload: dict):
    items = store.presets()
    items.insert(0, {
        "id": store.new_cover_id(),
        "name": (payload.get("name") or "無題").strip(),
        "music_prompt": payload.get("music_prompt", ""),
        "style": payload.get("style", ""),
        "tags": payload.get("tags", []),
    })
    store.save_presets(items)
    return {"ok": True}


@app.delete("/api/presets/{preset_id}")
def api_preset_delete(preset_id: str):
    store.save_presets([p for p in store.presets() if p["id"] != preset_id])
    return {"ok": True}


@app.get("/api/history")
def api_history():
    tracks = store.list_tracks()
    counts: dict[str, int] = {}
    for t in tracks:
        for tag in t.get("tags") or []:
            counts[tag] = counts.get(tag, 0) + 1
    return {
        "tags": [{"tag": k, "count": v} for k, v in sorted(counts.items(), key=lambda x: -x[1])],
        "prompts": [{"title": t["title"], "music_prompt": t.get("music_prompt") or t.get("subtitle") or "",
                     "style": t.get("style") or "", "updated": t.get("updated", 0)} for t in tracks[:20]],
    }


# ================================================================ アカウント
@app.get("/api/accounts")
def api_accounts():
    font = next((p for p in make_video.FONT_CANDIDATES if Path(p).exists()), None)
    version = code_version()
    try:
        ff = bool(make_video.ffmpeg_exe())
    except SystemExit:
        ff = False
    return {
        "youtube": {
            "channel": youtube.channel(),
            "privacy": store.settings()["privacy"],
            "client_secret": youtube.has_client_secret(),
            "token": youtube.has_token(),
        },
        "ffmpeg": ff,
        "video_font": font,
        "gemini": {k: v for k, v in imagegen.status().items() if k in ("configured", "model", "usage")},
        "storage": {**store.disk_usage(), "delete_after_upload": DELETE_AFTER_UPLOAD},
        "links": LINKS,
        "version": version,
    }


def code_version() -> dict:
    """いま動いているコードの目印。git pull が効いているかを画面で確かめられる。"""
    import datetime
    import subprocess as sp
    try:
        rev = sp.run(["git", "-C", str(ROOT), "log", "-1", "--format=%h %cd", "--date=format:%m/%d %H:%M"],
                     capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:                                             # noqa: BLE001
        rev = ""
    newest = max((f.stat().st_mtime for f in
                  (ROOT / "editor.html", ROOT / "make_video.py", ROOT / "spectrum.py",
                   STATIC / "index.html") if f.exists()), default=0)
    return {
        "commit": rev or "(gitなし)",
        "files": datetime.datetime.fromtimestamp(newest).strftime("%m/%d %H:%M") if newest else "-",
        "analyser_controls": "analyser_fft_size" in (ROOT / "editor.html").read_text(encoding="utf-8"),
    }


@app.post("/api/accounts/privacy")
def api_privacy(payload: dict):
    v = payload.get("privacy")
    if v not in ("public", "unlisted", "private"):
        raise bad("公開範囲が不正です")
    store.save_settings({"privacy": v})
    return {"ok": True}


# ================================================================ OAuth
def _redirect_uri(request: Request) -> str:
    base = os.getenv("PUBLIC_URL") or str(request.base_url).rstrip("/")
    return f"{base}/oauth/youtube/callback"


@app.get("/oauth/youtube/start")
def oauth_start(request: Request):
    try:
        return RedirectResponse(youtube.start_auth(_redirect_uri(request)))
    except Exception as e:                                        # noqa: BLE001
        raise bad(str(e))


@app.get("/oauth/youtube/callback", response_class=HTMLResponse)
def oauth_callback(request: Request):
    err = request.query_params.get("error")
    if err:
        return _closing_page(f"連携をキャンセルしました（{err}）", ok=False)
    try:
        youtube.finish_auth(request.query_params.get("state", ""),
                            str(request.url), _redirect_uri(request))
    except Exception as e:                                        # noqa: BLE001
        return _closing_page(f"連携に失敗しました: {e}", ok=False)
    return _closing_page("YouTube と連携しました。アカウント画面に戻ります。", ok=True)


@app.post("/api/youtube/disconnect")
def oauth_disconnect():
    youtube.disconnect()
    return {"ok": True}


HINTS = {
    "redirect_uri_mismatch":
        "Google Cloud の「承認済みのリダイレクト URI」に、いま使っているURLが登録されていません。",
    "insecure_transport":
        "http のコールバックが拒否されています。最新のコードに更新して起動し直してください。",
    "Missing code verifier":
        "同意画面に送った検証値を引き継げていません。最新のコードに更新して起動し直してください。",
    "途中経過が見つかりません":
        "サーバーを再起動すると、進行中の連携は失われます。もう一度はじめからやり直してください。",
    "invalid_client":
        "client_secret.json が、いま使っている OAuth クライアントと一致していません。",
    "access_denied":
        "同意画面で拒否されたか、OAuth 同意画面のテストユーザーに登録されていません。",
}

_AUTO_CLOSE = ('<p style="color:#8d8b9c;font-size:13px">この画面は自動で閉じます</p>'
               '<script>setTimeout(function(){ try{window.close()}catch(e){} '
               'location.href="/"; }, 1600);</script>')
_BACK_LINK = ('<p style="margin-top:22px">'
              '<a href="/" style="color:#c77dff;font-size:13px">アカウント画面に戻る</a></p>')


def _closing_page(msg: str, ok: bool) -> HTMLResponse:
    """成功したときだけ自動で閉じる。失敗したときは原因を読めるよう残す。"""
    if ok:
        tail = _AUTO_CLOSE
    else:
        hint = next((h for k, h in HINTS.items() if k in msg), "")
        note = (f'<p style="color:#8d8b9c;font-size:13px;margin-top:14px">{hint}</p>'
                if hint else "")
        tail = note + _BACK_LINK
    color = "#57d38c" if ok else "#ff6b6b"
    return HTMLResponse(f"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<title>YouTube 連携</title></head>
<body style="margin:0;background:#0b0b0d;color:#f3f2f6;font-family:system-ui,sans-serif;
display:grid;place-items:center;min-height:100vh;padding:24px">
<div style="text-align:center;max-width:44rem;line-height:1.7">
<p style="color:{color};font-size:15px;word-break:break-word">{msg}</p>
{tail}</div></body></html>""")


# ================================================================ 静的ファイル
app.mount("/media", StaticFiles(directory=str(store.MEDIA_ROOT)), name="media")
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


if __name__ == "__main__":
    import uvicorn
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    v = code_version()
    print(f"music studio → http://{host}:{port}   （保管場所: {store.MEDIA_ROOT}）")
    print(f"  コード: {v['commit']} / ファイル更新 {v['files']}"
          f" / エディタの解析設定 {'あり' if v['analyser_controls'] else 'なし(要 git pull)'}")
    uvicorn.run(app, host=host, port=port, log_level="warning")
