# -*- coding: utf-8 -*-
"""YouTube の OAuth 連携と動画投稿。

必要なもの:
  secrets/client_secret.json … Google Cloud で作った OAuth クライアント
  secrets/token.json         … 初回の連携で自動生成される（アクセス権の保管場所）

client_secret.json は「ウェブ アプリケーション」「デスクトップ アプリ」の
どちらでも動く。前者を使う場合は、承認済みのリダイレクトURIに
  http://localhost:8000/oauth/youtube/callback
（サーバーに置くならそのURL）を登録しておくこと。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from . import store

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
CLIENT_SECRET = store.SECRETS_ROOT / "client_secret.json"
TOKEN = store.SECRETS_ROOT / "token.json"

# 進行中の認証。state をキーに、戻り先URLと PKCE の code_verifier を覚えておく。
# code_verifier は同意画面へ送った検証値で、トークン交換のときに同じものが要る。
# サーバーを再起動すると消えるが、その場合は連携をやり直せばよい。
_PENDING: dict[str, tuple[str, str | None]] = {}


def has_client_secret() -> bool:
    return CLIENT_SECRET.exists()


def has_token() -> bool:
    return TOKEN.exists()


def _prepare_oauthlib(redirect_uri: str) -> None:
    """oauthlib の既定の制約を、この使い方に合わせて緩める。

    - insecure_transport: oauthlib は https 以外のコールバックを拒否する。
      Google は http://localhost（ループバック）だけは例外として認めているので、
      宛先がループバックのときに限って許可する。外部のURLでは緩めない。
    - relax_token_scope: include_granted_scopes を使うと、Googleが要求と違う
      並び・数の scope を返すことがあり、そのままだと連携全体が失敗する。
      実際に許可された範囲はトークンに入っており、画面でも確認できるので、
      ここでの厳密一致は求めない。
    """
    host = (urlparse(redirect_uri).hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1"):
        os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
    else:
        os.environ.pop("OAUTHLIB_INSECURE_TRANSPORT", None)
    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"


def _flow(redirect_uri: str) -> Flow:
    if not has_client_secret():
        raise RuntimeError("secrets/client_secret.json がありません")
    _prepare_oauthlib(redirect_uri)
    return Flow.from_client_secrets_file(str(CLIENT_SECRET), scopes=SCOPES, redirect_uri=redirect_uri)


def start_auth(redirect_uri: str) -> str:
    """Googleの同意画面のURLを返す。"""
    flow = _flow(redirect_uri)
    url, state = flow.authorization_url(
        access_type="offline",          # 再認証なしで使い続けるための refresh token をもらう
        include_granted_scopes="true",
        prompt="consent",
    )
    _PENDING[state] = (redirect_uri, flow.code_verifier)
    if len(_PENDING) > 8:               # 途中でやめた分が溜まらないようにする
        for k in list(_PENDING)[:-8]:
            _PENDING.pop(k, None)
    return url


def finish_auth(state: str, full_url: str, fallback_redirect: str) -> None:
    """コールバックで受け取った認可コードをトークンに交換して保存する。"""
    pending = _PENDING.pop(state, None)
    if pending is None:
        raise RuntimeError("連携の途中経過が見つかりません（サーバーを再起動した可能性があります）。"
                           "アカウント画面からやり直してください")
    redirect_uri, code_verifier = pending
    flow = _flow(redirect_uri)
    # 同意画面へ送ったのと同じ検証値を渡す（PKCE）。これが無いと
    # Google は "Missing code verifier" を返す。
    flow.code_verifier = code_verifier
    flow.fetch_token(authorization_response=full_url)
    TOKEN.write_text(flow.credentials.to_json(), encoding="utf-8")
    TOKEN.chmod(0o600)


def disconnect() -> None:
    TOKEN.unlink(missing_ok=True)


def client_config() -> dict:
    """client_secret.json の中身（web / installed のどちらでも取り出す）。"""
    if not has_client_secret():
        return {}
    try:
        data = json.loads(CLIENT_SECRET.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    return data.get("web") or data.get("installed") or data


def normalize_token(info: dict) -> dict:
    """いろいろな形式のトークンを google-auth が読める形にそろえる。

    - 新しい形式（Credentials.to_json）… そのまま
    - 古い形式（access_token / token_expiry など）… 名前を移し替える
    - client_id / client_secret が入っていない場合は client_secret.json から補う
    """
    info = dict(info)
    if "token" not in info and "access_token" in info:
        info["token"] = info.pop("access_token")
    if "scopes" not in info and "scope" in info:
        info["scopes"] = str(info.pop("scope")).split()
    cfg = client_config()
    for key in ("client_id", "client_secret"):
        if not info.get(key) and cfg.get(key):
            info[key] = cfg[key]
    info.setdefault("token_uri", cfg.get("token_uri", "https://oauth2.googleapis.com/token"))
    info.setdefault("scopes", SCOPES)
    return info


def credentials() -> Credentials | None:
    """保存済みのアクセス権を返す。期限切れ・未取得なら黙って更新する。"""
    if not has_token():
        return None
    try:
        info = normalize_token(json.loads(TOKEN.read_text(encoding="utf-8")))
        creds = Credentials.from_authorized_user_info(info, info["scopes"])
    except (ValueError, OSError, KeyError):
        return None
    # 取り込んだばかりのトークンはアクセストークンを持たないことがある。
    # refresh_token さえあればその場で取り直せる。
    if not creds.valid and creds.refresh_token:
        try:
            creds.refresh(Request())
            TOKEN.write_text(creds.to_json(), encoding="utf-8")
            TOKEN.chmod(0o600)
        except Exception:                                  # noqa: BLE001 更新できない＝要再連携
            return None
    return creds if creds.valid else None


def creds_scopes() -> list[str]:
    creds = credentials()
    return list(creds.scopes or []) if creds else []


def service():
    creds = credentials()
    return build("youtube", "v3", credentials=creds, cache_discovery=False) if creds else None


def channel() -> dict:
    """接続状態とチャンネルの概要。落ちてもUIを壊さないよう必ず辞書を返す。"""
    yt = service()
    if yt is None:
        return {"connected": False}
    upload_ok = any(s.endswith("youtube.upload") or s.endswith("/youtube") for s in (creds_scopes() or []))
    try:
        items = yt.channels().list(part="snippet,statistics", mine=True).execute().get("items", [])
    except HttpError as e:
        # youtube.readonly が無いトークンでもアップロードはできる
        if e.status_code in (401, 403) and upload_ok:
            return {"connected": True, "title": "(チャンネル情報なし)",
                    "error": "チャンネル名の取得には youtube.readonly の許可が要ります"}
        return {"connected": False, "error": f"APIエラー: {e.status_code}"}
    except Exception as e:                                 # noqa: BLE001
        return {"connected": False, "error": str(e)}
    if not items:
        return {"connected": False, "error": "このアカウントにはチャンネルがありません"}
    it = items[0]
    sn, st = it.get("snippet", {}), it.get("statistics", {})
    return {
        "connected": True,
        "channel_id": it.get("id"),
        "title": sn.get("title"),
        "custom_url": sn.get("customUrl"),
        "subscribers": None if st.get("hiddenSubscriberCount") else st.get("subscriberCount"),
        "videos": st.get("videoCount"),
    }


def video_stats(ids: list[str]) -> dict[str, dict]:
    """投稿した動画の再生数など。youtube.readonly の許可で読める。

    収益や総再生時間は YouTube Analytics API（別の許可）が要るので、ここでは扱わない。
    """
    yt = service()
    if yt is None or not ids:
        return {}
    out: dict[str, dict] = {}
    for i in range(0, len(ids), 50):                     # 1回に50本まで
        res = yt.videos().list(part="statistics,status,snippet",
                               id=",".join(ids[i:i + 50])).execute()
        for it in res.get("items", []):
            st, sn = it.get("statistics", {}), it.get("snippet", {})
            out[it["id"]] = {
                "views": int(st.get("viewCount", 0)),
                "likes": int(st.get("likeCount", 0)) if "likeCount" in st else None,
                "comments": int(st.get("commentCount", 0)) if "commentCount" in st else None,
                "privacy": it.get("status", {}).get("privacyStatus"),
                "published": sn.get("publishedAt"),
            }
    return out


def upload(job, rec: dict, video: Path, privacy: str) -> dict:
    """動画を投稿して {id, url} を返す。job のログに進捗を書く。"""
    yt = service()
    if yt is None:
        raise RuntimeError("YouTube と連携していません。アカウント画面から接続してください")

    body = {
        "snippet": {
            "title": (rec.get("title") or "untitled")[:100],
            "description": (rec.get("description") or "")[:5000],
            "tags": [t for t in (rec.get("tags") or []) if t][:30],
            "categoryId": "10",                                   # Music
        },
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    job.log(f"[+] タイトル: {body['snippet']['title']}")
    job.log(f"[+] 公開範囲: {privacy} / タグ {len(body['snippet']['tags'])}件")

    media = MediaFileUpload(str(video), chunksize=4 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)

    res, last = None, -1
    while res is None:
        job.check_cancel()
        status, res = req.next_chunk()
        if status:
            pct = int(status.progress() * 100)
            if pct >= last + 5:
                job.log(f"[=] アップロード {pct}%")
                last = pct
    vid = res["id"]
    return {"id": vid, "url": f"https://www.youtube.com/watch?v={vid}"}


# サムネイルの制限。thumbnails.set は youtube.upload の許可で通るので、
# 連携をやり直してもらう必要はない。
THUMB_MAX_BYTES = 2 * 1024 * 1024
THUMB_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


def set_thumbnail(video_id: str, image: Path) -> None:
    """投稿した動画にサムネイルを設定する。

    受け付けてもらえない条件は先に自分で弾く。通信してから断られるより、
    理由がはっきりするため。
    """
    yt = service()
    if yt is None:
        raise RuntimeError("YouTube と連携していません")

    mime = THUMB_MIME.get(image.suffix.lower())
    if mime is None:
        raise RuntimeError(f"PNG か JPEG にしてください（{image.suffix}）")
    size = image.stat().st_size
    if size > THUMB_MAX_BYTES:
        raise RuntimeError(f"2MBを超えています（{size / 1e6:.1f} MB）")

    media = MediaFileUpload(str(image), mimetype=mime, resumable=False)
    yt.thumbnails().set(videoId=video_id, media_body=media).execute()


def explain(e: Exception) -> str:
    """APIの失敗を、次にどうすればよいか分かる日本語にする。"""
    if not isinstance(e, HttpError):
        return str(e)
    reason = ""
    try:
        errors = json.loads(e.content.decode("utf-8"))["error"].get("errors") or []
        reason = errors[0].get("reason", "")
    except Exception:                                      # noqa: BLE001
        pass
    known = {
        "forbidden": "チャンネルの電話番号確認が済んでいないと、"
                     "サムネイルは設定できません（YouTube Studio から確認できます）",
        "mediaBodyRequired": "画像が空でした",
        "invalidImage": "画像を読めませんでした。PNG か JPEG か確認してください",
        "mediaBodyTooLarge": "画像が2MBを超えています",
        "videoNotFound": "その動画が見つかりません（反映待ちの可能性があります）",
        "rateLimitExceeded": "短時間に要求が多すぎます。しばらく待ってからやり直してください",
        "quotaExceeded": "今日のAPI利用量を使い切りました",
    }
    return known.get(reason) or f"APIエラー {e.status_code}" + (f" ({reason})" if reason else "")
