"""音源とサムネ画像から動画を生成するデモサイト。生成本体は make_video.py。"""
import json
import re
import shutil
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from PIL import Image

import make_video

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
AUDIO_EXT = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
QUALITY = {
    "full": {},                                                              # brand.json のまま
    "draft": {"width": 1280, "height": 720, "fps": 30, "preset": "veryfast"},
}
FITS = {"center", "top", "contain"}
TIME_RE = re.compile(rb"time=(\d+):(\d\d):(\d\d\.\d+)")

app = FastAPI()
jobs: dict[str, dict] = {}                    # 再起動で消去
worker = ThreadPoolExecutor(max_workers=1)    # 同時生成は1本


def save(upload: UploadFile, dest_dir: Path, stem: str, allowed: set[str]) -> Path:
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in allowed:
        raise HTTPException(400, f"未対応の形式: {ext or '拡張子なし'}")
    dest = dest_dir / f"{stem}{ext}"          # 利用者のファイル名はパスに不使用
    with dest.open("wb") as f:
        while chunk := upload.file.read(1 << 20):
            f.write(chunk)
    return dest


def run_job(job: dict, cmd: list[str], duration: float) -> None:
    job["status"] = "running"
    tail = b""
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        while chunk := proc.stdout.read1(4096):
            tail = (tail + chunk)[-4000:]
            if found := TIME_RE.findall(tail):
                h, m, s = found[-1]
                sec = int(h) * 3600 + int(m) * 60 + float(s)
                job["progress"] = min(99, int(sec / duration * 100))
        if proc.wait() != 0:
            raise RuntimeError(tail.decode("utf-8", "replace")[-800:])
        job.update(status="done", progress=100)
    except Exception as e:                    # 失敗内容は画面に表示
        job.update(status="error", error=str(e))


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.post("/api/jobs")
def create_job(audio: UploadFile = File(...), image: UploadFile = File(...),
               title: str = Form(""), subtitle: str = Form(""),
               quality: str = Form("full"), fit: str = Form("center")):
    if quality not in QUALITY or fit not in FITS:
        raise HTTPException(400, "不正な指定")
    job_id = uuid.uuid4().hex[:12]
    job_dir = DATA / job_id
    job_dir.mkdir(parents=True)

    try:
        audio_path = save(audio, job_dir, "audio", AUDIO_EXT)
        image_path = save(image, job_dir, "image", IMAGE_EXT)
        try:
            with Image.open(image_path) as im:
                im.verify()
            duration = make_video.audio_duration(make_video.ffmpeg_exe(), audio_path)
        except (Exception, SystemExit):
            raise HTTPException(400, "音源または画像の読み込み失敗")
    except Exception:
        shutil.rmtree(job_dir, ignore_errors=True)   # 拒否した入力は保存しない
        raise

    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    brand.update(QUALITY[quality], bg_fit=fit)
    brand_path = job_dir / "brand.json"
    brand_path.write_text(json.dumps(brand, ensure_ascii=False), encoding="utf-8")

    title = title.strip() or Path(audio.filename).stem
    out = job_dir / "video.mp4"
    cmd = [sys.executable, "-u", str(ROOT / "make_video.py"),
           f"--audio={audio_path}", f"--bg={image_path}", f"--title={title}",
           f"--subtitle={subtitle.strip()}", f"--brand={brand_path}", f"--out={out}"]
    job = jobs[job_id] = {"status": "queued", "progress": 0, "title": title}
    worker.submit(run_job, job, cmd, duration)
    return {"id": job_id}


def find(job_id: str) -> dict:
    if job_id not in jobs:
        raise HTTPException(404, "該当なし")
    return jobs[job_id]


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    return find(job_id)


@app.get("/api/jobs/{job_id}/video")
def job_video(job_id: str, download: bool = False):
    job = find(job_id)
    if job["status"] != "done":
        raise HTTPException(409, "生成未完了")
    name = re.sub(r'[\\/:*?"<>|]', "_", job["title"]) + ".mp4"
    return FileResponse(DATA / job_id / "video.mp4", media_type="video/mp4",
                        filename=name if download else None)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8765)
