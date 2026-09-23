#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
studio.py -- music studio（Webアプリ）をコマンドから操作する。

サブエージェント（.claude/agents/）はこれを通してアプリを動かす。人が使っても良い。
アプリが起動している必要がある（./run.sh）。

    python3 studio.py status                       # アプリと YouTube 連携の状態
    python3 studio.py tracks                       # 曲の一覧と、各サービスでの状況
    python3 studio.py show <曲>                    # 1曲の詳細
    python3 studio.py video <曲>                   # 動画を作る（終わるまで待つ）
    python3 studio.py thumb <曲>                   # サムネイルを作り直す
    python3 studio.py upload <曲> --yes            # YouTube に投稿する（--yes が無いと何もしない）
    python3 studio.py yt-stats                     # 投稿した動画の再生数など

    python3 studio.py release overview             # 全曲の配信状況
    python3 studio.py release check <曲>           # ディストリビューターに出す前の点検
    python3 studio.py release set <曲> genre=Electronic release_date=2026-10-20 ...
    python3 studio.py release defaults artist="Kotaro Sound" distributor=DistroKid suno_plan=pro
    python3 studio.py release export <曲>          # 配信用の一式を ZIP に書き出す
    python3 studio.py release mark <曲> spotify https://open.spotify.com/track/...
    python3 studio.py release mark <曲> distributor submitted

<曲> は slug（media/ のフォルダ名）か、曲名の一部。
--json を付けると、結果をそのまま JSON で出す（プログラムから読む用）。
接続先は環境変数 STUDIO_URL で変えられる（既定 http://127.0.0.1:8000）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import unicodedata
import urllib.error
import urllib.request

BASE = os.getenv("STUDIO_URL", "http://127.0.0.1:8000").rstrip("/")
STATUS_JA = {"none": "未", "submitted": "申請済", "live": "公開中", "rejected": "却下"}
MARK = {"ok": "✓", "warn": "!", "error": "✕", "info": "i"}


class Fail(Exception):
    pass


def pad(s: str, w: int) -> str:
    """全角を2文字ぶんとして数えて右を埋める（表の列を揃えるため）。"""
    width = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)
    return s + " " * max(0, w - width)


# ---------------------------------------------------------------- 通信
def call(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error") or e.reason
        except ValueError:
            msg = e.reason
        raise Fail(f"{msg}（HTTP {e.code}）") from None
    except urllib.error.URLError as e:
        raise Fail(f"アプリにつながりません（{BASE}）。./run.sh で起動しているか確かめてください: {e.reason}") from None
    return json.loads(raw) if raw else {}


def wait_job(job_id: str) -> dict:
    """ジョブが終わるまで待ち、ログを流す。失敗したら例外にする。"""
    shown = 0
    while True:
        j = call("GET", f"/api/jobs/{job_id}")
        for line in j["logs"][shown:]:
            print("  " + line, file=sys.stderr)
        shown = len(j["logs"])
        if j["status"] != "running":
            if j["status"] != "done":
                raise Fail(f"ジョブが {j['status']} で終わりました")
            return j
        time.sleep(1)


def resolve(key: str) -> dict:
    """slug そのもの、または曲名の一部から曲を1つに決める。"""
    tracks = call("GET", "/api/tracks")
    exact = [t for t in tracks if t["slug"] == key]
    if exact:
        return exact[0]
    hit = [t for t in tracks if key.lower() in t["title"].lower()]
    if len(hit) == 1:
        return hit[0]
    if not hit:
        raise Fail(f"「{key}」に当たる曲がありません。`studio.py tracks` で確かめてください")
    raise Fail("候補が複数あります。slug で指定してください: " + ", ".join(t["slug"] for t in hit))


def kv(pairs: list[str]) -> dict:
    out = {}
    for p in pairs:
        if "=" not in p:
            raise Fail(f"key=value の形で指定してください: {p}")
        k, v = p.split("=", 1)
        out[k.strip()] = {"true": True, "false": False}.get(v.strip().lower(), v)
    return out


# ---------------------------------------------------------------- コマンド
def cmd_status(a):
    acc = call("GET", "/api/accounts")
    yt = acc["youtube"]
    ch = yt["channel"]
    out = {"app": BASE, "version": acc["version"]["commit"],
           "youtube_connected": ch.get("connected", False), "channel": ch.get("title"),
           "subscribers": ch.get("subscribers"), "videos": ch.get("videos"),
           "privacy": yt["privacy"], "ffmpeg": acc["ffmpeg"]}
    if a.json:
        return out
    print(f"アプリ        : {BASE}（{out['version']}）")
    print(f"YouTube       : {'連携済み · ' + str(ch.get('title')) if out['youtube_connected'] else '未連携'}")
    if out["youtube_connected"]:
        print(f"登録者 / 動画 : {ch.get('subscribers') or '非公開'} / {ch.get('videos')}")
    print(f"投稿の公開範囲: {yt['privacy']}")


def cmd_tracks(a):
    rows = call("GET", "/api/release/overview")["rows"]
    tracks = {t["slug"]: t for t in call("GET", "/api/tracks")}
    if a.json:
        return [{**r, "stage": tracks.get(r["slug"], {}).get("stage")} for r in rows]
    if not rows:
        print("曲がありません")
        return
    cols = [("slug", 30), ("段階", 9), ("YouTube", 8), ("申請", 7), ("Spotify", 8),
            ("YTMusic", 8), ("点検", 5)]
    print(" ".join(pad(n, w) for n, w in cols) + " 曲名")
    for r in rows:
        p, c = r["platforms"], r["checks"]
        chk = f"✕{c['error']}" if c["error"] else f"!{c['warn']}" if c["warn"] else "OK"
        vals = [r["slug"], tracks.get(r["slug"], {}).get("stage", ""),
                STATUS_JA[r["youtube"]["status"]], STATUS_JA[p["distributor"]["status"]],
                STATUS_JA[p["spotify"]["status"]], STATUS_JA[p["youtube_music"]["status"]], chk]
        print(" ".join(pad(v, w) for v, (_, w) in zip(vals, cols)) + " " + r["title"])


def cmd_show(a):
    t = resolve(a.track)
    rel = call("GET", f"/api/tracks/{t['slug']}/release")
    if a.json:
        return {"track": t, "release": rel}
    print(f"{t['title']}  ({t['slug']})")
    print(f"  段階: {t['stage']} / ファイル: {', '.join(t['files'].values())}")
    print(f"  YouTube: {t.get('youtube_url') or '未投稿'}")
    for k, name in (("distributor", "申請"), ("spotify", "Spotify"), ("youtube_music", "YouTube Music")):
        p = rel["platforms"][k]
        print(f"  {name}: {STATUS_JA[p['status']]} {p['url']} {p['note']}".rstrip())
    m = rel["meta"]
    print(f"  メタデータ: {m['artist'] or '(アーティスト未入力)'} / {m['genre'] or '(ジャンル未入力)'} / "
          f"公開日 {m['release_date'] or '未定'} / ディストリビューター {m['distributor'] or '未選択'}")


def cmd_video(a):
    t = resolve(a.track)
    r = call("POST", "/api/generate/video", {"slug": t["slug"]})
    print(f"動画を作っています: {t['title']}", file=sys.stderr)
    wait_job(r["job_id"])
    print(f"完成: {BASE}/media/{t['slug']}/video.mp4")


def cmd_thumb(a):
    t = resolve(a.track)
    r = call("POST", "/api/generate/thumbnail", {"slug": t["slug"]})
    print(f"サムネイルを作り直しました: {BASE}/media/{t['slug']}/{r['file']}")


def cmd_upload(a):
    t = resolve(a.track)
    privacy = call("GET", "/api/accounts")["youtube"]["privacy"]
    if not t["has_video"]:
        raise Fail("先に動画を作ってください（studio.py video）")
    if t.get("youtube_url"):
        raise Fail(f"投稿済みです: {t['youtube_url']}")
    if not a.yes:
        # 投稿は外に出る操作なので、確認を取ってから --yes で実行してもらう
        print(f"投稿はまだしていません。次の内容で投稿するなら --yes を付けて実行してください。\n"
              f"  曲名    : {t['title']}\n  公開範囲: {privacy}\n"
              f"  サムネ  : {'あり' if t.get('has_thumbnail') else 'なし（投稿時に作ります）'}")
        return 2
    r = call("POST", "/api/upload", {"slug": t["slug"]})
    print(f"YouTube に投稿しています（{privacy}）: {t['title']}", file=sys.stderr)
    wait_job(r["job_id"])
    t = resolve(t["slug"])
    print(f"投稿しました: {t.get('youtube_url')}")


def cmd_yt_stats(a):
    s = call("GET", "/api/youtube/stats")
    if a.json:
        return s
    ch = s["channel"]
    if not ch.get("connected"):
        raise Fail("YouTube と連携していません")
    print(f"{ch.get('title')}: 登録者 {ch.get('subscribers') or '非公開'} / 動画 {ch.get('videos')}")
    for v in sorted(s["videos"], key=lambda v: -(v.get("views") or 0)):
        print(f"  {v.get('views', 0):>8} 回  {v.get('likes') if v.get('likes') is not None else '-':>5} 高評価  "
              f"{v.get('privacy') or '?':8} {v['title']}  {v['url']}")


def cmd_release(a):
    sub = a.sub
    if sub == "overview":
        return cmd_tracks(a)
    if sub == "defaults":
        body = kv(a.args)
        body = {{"artist": "release_artist", "label": "release_label"}.get(k, k): v for k, v in body.items()}
        r = call("POST", "/api/release/settings", body)
        return r if a.json else print("共通設定: " + json.dumps(
            {k: v for k, v in r.items() if k != "distributors"}, ensure_ascii=False))

    if not a.args:
        raise Fail("曲を指定してください")
    t = resolve(a.args[0])
    rest = a.args[1:]
    base = f"/api/tracks/{t['slug']}/release"

    if sub == "check":
        r = call("GET", base)
        if a.json:
            return {"checks": r["checks"], "summary": r["summary"]}
        print(f"{t['title']} の点検:")
        for c in r["checks"]:
            print(f"  {MARK[c['level']]} {c['label']}" + (f"\n      {c['detail']}" if c["detail"] else ""))
        s = r["summary"]
        print(f"→ 要修正 {s['error']} / 注意 {s['warn']} / OK {s['ok']}")
        return 1 if s["error"] else 0
    if sub == "set":
        r = call("POST", base, {"meta": kv(rest)})
        return r["meta"] if a.json else print("保存しました: " + ", ".join(f"{k}={r['meta'][k]}" for k in kv(rest)))
    if sub == "export":
        r = call("POST", base + "/export")
        return r if a.json else print(f"書き出しました（{r['size'] / 1e6:.1f} MB）: {BASE}{r['url']}\n"
                                      f"  中身: audio.wav / cover.jpg / metadata.txt / metadata.json"
                                      f"\n  置き場所: media/{t['slug']}/release/")
    if sub == "mark":
        if len(rest) < 2:
            raise Fail("release mark <曲> <distributor|spotify|youtube_music> <状態 または URL> [メモ]")
        plat, val = rest[0], rest[1]
        body = {"url": val} if val.startswith("http") else {"status": val}
        if len(rest) > 2:
            body["note"] = " ".join(rest[2:])
        r = call("POST", base, {"platforms": {plat: body}})
        p = r["platforms"].get(plat)
        if p is None:
            raise Fail("サービス名は distributor / spotify / youtube_music のどれかです")
        return p if a.json else print(f"{plat}: {STATUS_JA[p['status']]} {p['url']}".rstrip())
    raise Fail(f"知らない操作です: {sub}")


# ---------------------------------------------------------------- 入口
def main() -> int:
    ap = argparse.ArgumentParser(description="music studio をコマンドから操作する")
    ap.add_argument("--json", action="store_true", help="結果を JSON で出す")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("status", help="アプリと YouTube 連携の状態")
    sp.add_parser("tracks", help="曲の一覧と各サービスでの状況")
    for name, h in (("show", "1曲の詳細"), ("video", "動画を作る"), ("thumb", "サムネイルを作り直す")):
        sp.add_parser(name, help=h).add_argument("track")
    up = sp.add_parser("upload", help="YouTube に投稿する（--yes が必要）")
    up.add_argument("track")
    up.add_argument("--yes", action="store_true", help="確認済みとして本当に投稿する")
    sp.add_parser("yt-stats", help="投稿した動画の再生数など")
    rp = sp.add_parser("release", help="配信（Spotify / YouTube Music）の準備と記録")
    rp.add_argument("sub", choices=["overview", "check", "set", "defaults", "export", "mark"])
    rp.add_argument("args", nargs="*")
    # --json は前後どちらに置いても効くようにする
    argv = sys.argv[1:]
    want_json = "--json" in argv
    a = ap.parse_args([x for x in argv if x != "--json"])
    a.json = want_json

    fn = {"status": cmd_status, "tracks": cmd_tracks, "show": cmd_show, "video": cmd_video,
          "thumb": cmd_thumb, "upload": cmd_upload, "yt-stats": cmd_yt_stats,
          "release": cmd_release}[a.cmd]
    try:
        out = fn(a)
    except Fail as e:
        if want_json:
            print(json.dumps({"error": str(e)}, ensure_ascii=False))
        else:
            print(f"エラー: {e}", file=sys.stderr)
        return 1
    if want_json and out is not None and not isinstance(out, int):
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    return out if isinstance(out, int) else 0


if __name__ == "__main__":
    sys.exit(main())
