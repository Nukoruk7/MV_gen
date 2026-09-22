#!/usr/bin/env bash
# music studio を起動する。初回に必要なもの（仮想環境・依存・.env）は自動で用意する。
#
#   ./run.sh
#
set -euo pipefail
cd "$(dirname "$0")"

# ---- 仮想環境 --------------------------------------------------------------
if [ ! -d .venv ]; then
  echo "== 仮想環境を作ります (.venv)"
  python3 -m venv .venv || {
    echo "✖ 仮想環境を作れませんでした。まず: sudo apt install -y python3-venv" >&2
    exit 1
  }
fi
# shellcheck disable=SC1091
source .venv/bin/activate

# ---- 依存パッケージ（requirements.txt が新しければ入れ直す）----------------
if [ ! -f .venv/.installed ] || [ requirements.txt -nt .venv/.installed ]; then
  echo "== 依存パッケージを入れます（初回は数分かかります）"
  pip install --quiet --upgrade pip
  pip install --quiet -r requirements.txt
  touch .venv/.installed
fi

# ---- 設定ファイル ----------------------------------------------------------
[ -f .env ] || { cp .env.example .env; echo "== .env を作りました（必要なら編集してください）"; }

# ---- 日本語フォント（動画の文字に必要）-------------------------------------
if ! ls /usr/share/fonts/truetype/fonts-japanese-gothic.ttf \
        /usr/share/fonts/opentype/ipafont-gothic/ipagp.ttf \
        /usr/share/fonts/opentype/noto/NotoSansCJK*.ttc 2>/dev/null | grep -q .; then
  echo "⚠ 日本語フォントが見つかりません。動画の文字が出ません。"
  echo "   sudo apt install -y fonts-ipafont-gothic"
fi

exec python3 -m server.app
