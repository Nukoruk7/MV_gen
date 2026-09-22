# -*- coding: utf-8 -*-
"""すでに持っている OAuth のファイルを secrets/ に取り込むコマンド。

    python3 -m server.import_token ~/Downloads/client_secret_xxx.json
    python3 -m server.import_token ~/token.json
    python3 -m server.import_token            # いま入っているものを確認するだけ

ファイルの中身を見て「クライアント情報」か「トークン」かを自動で判別し、
正しい名前で secrets/ に置いて、その場で使えるかどうかを確かめる。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from . import youtube
from .store import SECRETS_ROOT


def kind_of(data: dict) -> str:
    if "web" in data or "installed" in data:
        return "client"
    if {"refresh_token", "access_token", "token"} & set(data):
        return "token"
    return "unknown"


def install(src: Path) -> str:
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except ValueError:
        raise SystemExit(
            f"✖ {src.name} は JSON として読めませんでした。\n"
            "  token.pickle など古い形式の場合は、アカウント画面から連携をやり直すのが確実です。")
    kind = kind_of(data)

    if kind == "client":
        SECRETS_ROOT.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, youtube.CLIENT_SECRET)
        youtube.CLIENT_SECRET.chmod(0o600)
        cfg = data.get("web") or data.get("installed")
        style = "ウェブ アプリケーション" if "web" in data else "デスクトップ アプリ"
        print(f"✔ クライアント情報を {youtube.CLIENT_SECRET} に置きました（{style}）")
        uris = cfg.get("redirect_uris") or []
        if "web" in data:
            print(f"  登録済みのリダイレクトURI: {', '.join(uris) or '（なし）'}")
            if not any("/oauth/youtube/callback" in u for u in uris):
                print("  ※ Google Cloud 側に http://localhost:8000/oauth/youtube/callback を"
                      "追加してください（ブラウザから連携する場合）")
        return "client"

    if kind == "token":
        SECRETS_ROOT.mkdir(parents=True, exist_ok=True)
        info = youtube.normalize_token(data)
        missing = [k for k in ("refresh_token", "client_id", "client_secret") if not info.get(k)]
        if missing:
            print(f"⚠ このトークンには {', '.join(missing)} が入っていません。")
            if "refresh_token" in missing:
                raise SystemExit("  refresh_token が無いと使い続けられません。連携をやり直してください。")
            print("  先に client_secret.json を取り込むと補完できます。")
        youtube.TOKEN.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        youtube.TOKEN.chmod(0o600)
        print(f"✔ トークンを {youtube.TOKEN} に置きました")
        return "token"

    raise SystemExit(f"✖ {src.name} が何のファイルか判別できませんでした（中身のキー: {list(data)[:6]}）")


def status() -> None:
    print("\n--- いまの状態 ---")
    print(f"client_secret.json : {'あり' if youtube.has_client_secret() else 'なし'}  ({youtube.CLIENT_SECRET})")
    print(f"token.json         : {'あり' if youtube.has_token() else 'なし'}  ({youtube.TOKEN})")
    if not youtube.has_token():
        return
    creds = youtube.credentials()
    if not creds:
        print("✖ トークンを使える状態にできませんでした（期限切れ・取り消し済みかもしれません）")
        print("  アカウント画面の「YouTube と連携する」からやり直してください。")
        return
    scopes = list(creds.scopes or [])
    print("✔ トークンは有効です")
    print("  許可されている範囲:")
    for s in scopes:
        print(f"    - {s}")
    if not any(s.endswith("youtube.upload") or s.endswith("/youtube") for s in scopes):
        print("  ⚠ 投稿に必要な youtube.upload が含まれていません。連携をやり直してください。")
    ch = youtube.channel()
    if ch.get("connected"):
        print(f"✔ チャンネル: {ch.get('title')} "
              f"({ch.get('custom_url') or ch.get('channel_id') or '—'})")
    if ch.get("error"):
        print(f"  補足: {ch['error']}")


def main(argv: list[str]) -> int:
    for arg in argv:
        src = Path(arg).expanduser()
        if not src.exists():
            raise SystemExit(f"✖ ファイルがありません: {src}")
        install(src)
    status()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
