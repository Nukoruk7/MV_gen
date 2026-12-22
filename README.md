# Video Maker

音源とサムネ画像から YouTube 用動画を生成。


## デモ

![デモ](demo/demo.gif)


| 素材   | 内容                                                                                         |
| ---- | ------------------------------------------------------------------------------------------ |
| 音源   | [`demo/Sugar Static Bloom (mp3cut.net).mp3`](demo/Sugar Static Bloom (mp3cut.net).mp3)。34秒 |
| サムネ  | [`demo/image.png`](demo/image.png)。1672×941                                                |
| 完成動画 | [`demo/demo.mp4`](demo/demo.mp4)。1080p、60fps、ルートの `brand.json` で生成。音声あり                    |


再現コマンド:

```powershell
.venv\Scripts\python.exe make_video.py --audio "demo\Sugar Static Bloom (mp3cut.net).mp3" --bg demo\image.png --title "Sugar Static Bloom" --subtitle "Demo Track" --out out\demo.mp4
```

## デモサイト

```powershell
powershell -ExecutionPolicy Bypass -File run.ps1
```

[http://127.0.0.1:8765](http://127.0.0.1:8765)

## コマンド

```powershell
.venv\Scripts\python.exe make_video.py --audio song.wav --bg art.jpg --title "曲名" --out out\song.mp4
```

## 構成


| ファイル                          | 内容                   |
| ----------------------------- | -------------------- |
| `make_video.py`、`spectrum.py` | 動画生成                 |
| `brand.json`                  | 全動画共通の見た目、チャンネル名     |
| `app.py`、`static/`            | デモサイト                |
| `demo/`                       | README 用のデモ素材と完成動画   |
| `data/`                       | アップロード素材と生成動画。自動削除なし |


## 前提

- ffmpeg、uv
- 待ち受けは `127.0.0.1` のみ。認証なし