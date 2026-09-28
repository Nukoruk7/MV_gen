# -*- coding: utf-8 -*-
"""バックグラウンドの仕事（動画書き出し・YouTube投稿）を1本ずつ走らせる。

フロントは /api/jobs/<id> を1.2秒ごとに叩いて logs と status を見る。
ログの行頭記号はフロントの色分けに合わせてある:
    === 見出し / ✔ 成功 / ✖ 失敗 / [..] 補足
"""
from __future__ import annotations

import subprocess
import threading
import time
import traceback
import uuid
from typing import Callable

_JOBS: dict[str, "Job"] = {}
_LOCK = threading.Lock()
MAX_KEEP = 40


class Cancelled(Exception):
    """中止ボタンが押されたときに投げる。"""


class Job:
    def __init__(self, kind: str, slug: str):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.slug = slug
        self.status = "running"          # running / done / error / cancelled
        self.logs: list[str] = []
        self.created = time.time()
        self._cancel = threading.Event()
        self._proc: subprocess.Popen | None = None

    # --- ジョブの中から呼ぶもの ------------------------------------------
    def log(self, line: str = "") -> None:
        self.logs.append(line)
        del self.logs[:-400]             # 無限に伸びないよう頭を捨てる

    def check_cancel(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    def run_process(self, cmd: list[str], label: str) -> None:
        """外部コマンドを動かし、出力をそのままログに流す。中止できる。"""
        self.log(f"[$] {label}")
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, bufsize=1, encoding="utf-8", errors="replace")
        try:
            for line in self._proc.stdout:                       # type: ignore[union-attr]
                line = line.rstrip()
                if line and not line.startswith("frame="):        # ffmpegの進捗は間引く
                    self.log(line)
                elif line.startswith("frame="):
                    tail = line.split("time=")[-1].split(" ")[0] if "time=" in line else ""
                    if tail:
                        self.logs[-1:] = ([self.logs[-1]] if self.logs and not
                                          self.logs[-1].startswith("[=]") else [])
                        self.log(f"[=] 書き出し中… {tail}")
            code = self._proc.wait()
        finally:
            self._proc = None
        if self._cancel.is_set():
            raise Cancelled()
        if code != 0:
            raise RuntimeError(f"コマンドが失敗しました（終了コード {code}）")

    # --- 外から呼ぶもの ---------------------------------------------------
    def cancel(self) -> None:
        self._cancel.set()
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def as_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "slug": self.slug,
                "status": self.status, "logs": self.logs}


def start(kind: str, slug: str, work: Callable[[Job], None]) -> Job:
    job = Job(kind, slug)
    with _LOCK:
        _JOBS[job.id] = job
        for old in sorted(_JOBS.values(), key=lambda j: j.created)[:-MAX_KEEP]:
            if old.status != "running":
                _JOBS.pop(old.id, None)

    def runner():
        try:
            work(job)
            job.status = "done"
        except Cancelled:
            job.status = "cancelled"
            job.log("✖ 中止しました")
        except Exception as e:                                    # noqa: BLE001
            job.status = "error"
            job.log(f"✖ エラー: {e}")
            if not getattr(e, "quiet", False):    # 理由が分かっている失敗ではトレースを出さない
                for l in traceback.format_exc().splitlines()[-6:]:
                    job.log(l)

    threading.Thread(target=runner, daemon=True).start()
    return job


def get(job_id: str) -> Job | None:
    return _JOBS.get(job_id)


def running_for(slug: str) -> Job | None:
    return next((j for j in _JOBS.values() if j.slug == slug and j.status == "running"), None)
