# MVGen — 曲・背景イラスト・曲名から YouTube 用動画を自動生成する

画面中央に**円形オーディオスペクトラム**（低音→高音を1周に巻きつけ）、
左上に曲名と作者、左下にチャンネル名、右下に登録促進テキスト。
曲ごとに変えるのは「音声・背景イラスト・曲名」の3つだけ。

## 必要なもの
```bash
pip install pillow numpy imageio-ffmpeg   # imageio-ffmpeg が ffmpeg 本体を同梱する
# 自前の ffmpeg が PATH にあればそちらが優先される
# numpy は円形スペクトラム（極座標変換マップの生成）にのみ必要
```
日本語フォントが必要（Linux は `fonts-ipafont-gothic`、mac/Win は標準搭載のものを自動検出）。

## 使い方
```bash
# 1本だけ
python3 make_video.py --audio assets/song.wav --bg assets/art.png \
                      --title "名前" --subtitle "Music by Kotaro" \
                      -o out/song.mp4

# CSV でまとめて
python3 batch.py songs.csv

# 設定を詰めるとき：12秒地点の1フレームだけをPNGで書き出す（数秒で終わる）
python3 make_video.py --audio assets/song.wav --bg assets/art.png \
                      --title "名前" -o out/check.png --preview 12
```

### 円の大きさを手で調整する — `editor.html`
スライダーで円の半径・バーの本数・濃さなどを動かしながら見た目を確認できるツールです。
デモ音源とデモ背景を内蔵しているので、開いた時点で動いた状態から始められます。

- ローカル: `editor.html` をダブルクリック（またはブラウザにドラッグ）で開く
- Web版: https://claude.ai/artifact/CoAPueJbsrhZm8Fx3mQjZM （非公開・所有者のみ）

1. 「背景イラストを開く」「曲を開く」で自分の素材に差し替え →「再生」
2. スライダーを調整
3. 「コピー」または「ファイルに保存」で `brand.json` を取得し、このフォルダに上書き
4. `make_video.py --preview` で最終確認

既存の `brand.json` は「読み込む」から取り込めるので、前回の設定から続けて調整できます。
プレビューは Canvas による**近似**です（ffmpeg の FFT とは計算が異なります）。
円の大きさ・本数・濃さといったレイアウトの判断には十分ですが、
最終的な見え方は必ず `--preview` で実フレームを確認してください。

## ファイル
| ファイル | 役割 |
|---|---|
| `brand.json` | **全動画で共通の設定**（チャンネル名・登録促進テキスト・スペクトラムの形/色/濃さ・解像度など） |
| `make_video.py` | 1本ぶんの生成。レイヤー描画 → ffmpeg 合成 |
| `batch.py` | CSV を読んで連続生成。失敗した曲はスキップして続行 |
| `editor.html` | **ブラウザで円の大きさなどを調整して `brand.json` を書き出すツール**（依存なし・単体で動く） |
| `brand.demo.json` | 720p・低画質の確認用プリセット（`--brand brand.demo.json` で素早く試せる） |
| `make_demo_assets.py` | デモ用のダミー素材生成（実運用では不要） |

## 仕組み
1. **Pillow / numpy** で下ごしらえのレイヤーを作る
   - 文字レイヤー（透過PNG）… `drawtext` を使わないので日本語・改行・縁取り・自動縮小が自由
   - バー形状マスク（PNG）… バーのすき間を「乗算するだけ」で表現する
   - 極座標変換マップ（16bit PGM 2枚）… 帯状のスペクトラムを円環に貼り替えるための座標表
2. **ffmpeg の filter_complex** で1パス合成
   ```
   背景(cover配置+暗幕+ゆっくりドリフト)
     └─ 半透明overlay ← スペクトラム
     │     showfreqs(白いバーの帯) → マスク乗算 → remap(円環化) → 発光
     │     → 明るさをそのまま不透明度に変換
     └─ overlay ← 文字レイヤー
          └─ フェードイン/アウト → H.264 + AAC
   ```

### 円形スペクトラムの作り方
ffmpeg に極座標の可視化フィルタは無いので、**`showfreqs` で作った横長の帯を `remap` で円環に貼り替える**。
`remap` は「出力画素ごとに、入力画像のどこを持ってくるか」を2枚のグレースケール画像（xmap/ymap）で指定するフィルタ。

```
出力画素(x, y) → 中心からの角度  → 帯の横位置（低音が真上、時計回り）
                 中心からの距離  → 帯の縦位置（円周＝帯の下端＝バーの根元）
円環の外側は範囲外の座標を書いておき、remap の fill=black で黒く埋める
```
マップは解像度と円のサイズだけで決まるので、numpy で1回作れば全フレームで使い回せる（＝速い）。
`circle_mirror: false`（既定）は低音→高音を1周に巻きつける。真上が境目になる。
`true` にすると左右対称になり、低音が真上・高音が真下に並ぶ。

### 半透明にする方法
スペクトラムは白いバーが黒地に乗った映像なので、**明るさをそのまま不透明度に変換**して重ねている。

```
colorchannelmixer=aa=0:ar=k:ag=k:ab=k   (k = spectrum_opacity / 3)
→ 黒い部分は完全に透明、白いバーは spectrum_opacity の濃さで合成される
```
`blend=screen` でも重ねられるが、明るい背景の上でバーが飛んでしまう。
alpha 合成なら背景の明暗によらず「同じ薄さ」で乗るので、こちらを採用している。

### つまずきやすい点
- **`blend` の直後には必ず `format=rgb24` を置く。** 省略するとフォーマット交渉で YUV になり、
  `screen` / `multiply` が色差平面にも適用されて画面全体の色が壊れる。
  同じ理由で `overlay` にも `format=rgb` を明示している。
- **スペクトラムが低音だけ巨大になる。** 解析用の音声だけ `aresample`（表示上限を 8kHz に制限）と
  傾斜EQ `firequalizer` に通す。`asplit` で分岐しているので出力音声の音質には影響しない。
- **バーの本数**は `showfreqs` を本数ぶんの幅で描き、`scale=...:flags=neighbor` で引き伸ばす。

## 調整の勘どころ（`brand.json`）
| キー | 効果 |
|---|---|
| `spectrum_shape` | `circle`=円形 / `bar`=横一列（上下対称） |
| `spectrum_opacity` | バーの濃さ。**下げるほど背景が透ける**（0.55 が既定） |
| `spectrum_colors` | `["#ffffff", "#ffffff"]` で白一色。2色を変えると左右（円形なら上下）でグラデーション |
| `spectrum_bars` / `spectrum_gap_ratio` | バーの本数（＝表示する周波数ビンの数。既定60）・すき間 |
| `spectrum_gain_db` | バーの伸び具合。円形は既定 16dB（曲が静かなら上げる） |
| `spectrum_ascale` | `sqrt`=メリハリ大 / `cbrt`・`log`=平坦 |
| `spectrum_max_hz` | 1周に割り当てる周波数の上限。下げるほど低〜中音が広がる |
| `spectrum_glow` | 発光の強さ（0で無効＝軽くなる） |
| `circle_inner_ratio` / `circle_bar_ratio` | 円の半径・バーの最大長（いずれも画面高に対する比） |
| `circle_mirror` | `false`（既定）=1周に巻きつけ。`true`=左右対称 |
| `circle_ring_alpha` | 円周に引く細い線の濃さ（0で消える） |
| `title_position` | `corner`（既定）=左上に小さく / `center`=画面中央に大きく |
| `motion` | `drift`=背景をゆっくり動かす / `none`=静止（エンコードが速い） |

曲名は置き場所の幅に収まるようフォントサイズが自動で縮む。
`title_position: "center"` にすると円の内側に大きく入る（`circle_inner_ratio` を上げると余裕ができる）。

## この先の自動化
0. （初回のみ）`python3 make_demo_assets.py` でデモ素材を作って動作確認
1. 作曲AIの出力（wav）と背景イラストを `assets/` に置く
2. 曲名などを `songs.csv` に1行追加
3. `python3 batch.py songs.csv` で動画を書き出し
4. アップロードは **YouTube Data API v3** の `videos.insert` を使うと完全自動化できる
   （`google-api-python-client` + OAuth。タイトル・説明文・タグ・サムネイルも同時に設定可能）
