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
解析（FFT・平滑化・帯域の分け方）は `spectrum.py` と同じ計算なので、
エディタでの見え方がそのまま動画になります。フレームレートを変えると
プレビューの描画回数も連動します（平滑化はフレームごとに掛かるため）。
最終的な色味は `--preview` で実フレームを確認してください。

## ファイル
| ファイル | 役割 |
|---|---|
| `brand.json` | **全動画で共通の設定**（チャンネル名・登録促進テキスト・スペクトラムの形/色/濃さ・解像度など） |
| `make_video.py` | 1本ぶんの生成。レイヤー描画 → ffmpeg 合成 |
| `make_thumbnail.py` | **サムネイル画像の生成**。背景に曲名を大きく乗せて `media/<曲>/thumbnail.png` に置く |
| `studio.py` | **アプリをコマンドから操作する**。サブエージェントはこれを使う（下の「サブエージェント」） |
| `.claude/agents/` | YouTube / Spotify / YouTube Music の担当サブエージェント |
| `batch.py` | CSV を読んで連続生成。失敗した曲はスキップして続行 |
| `editor.html` | **ブラウザで円の大きさなどを調整して `brand.json` を書き出すツール**（依存なし・単体で動く） |
| `brand.demo.json` | 720p・低画質の確認用プリセット（`--brand brand.demo.json` で素早く試せる） |
| `make_demo_assets.py` | デモ用のダミー素材生成（実運用では不要） |

## サムネイル
背景イラストに**大きく曲名**を乗せた 1280×720 の画像を作り、その曲のフォルダに
`thumbnail.png` として置きます。動画と同じ `brand.json` を読むので、フォント・
文字色・チャンネル名はチャンネル全体で揃います。

```bash
# media/ の全曲ぶんをまとめて作り直す（.env の MEDIA_ROOT も見る）
python3 make_thumbnail.py --all

# 単発で試す
python3 make_thumbnail.py --bg cover.png --title "夜明けのまえに" \
                          --subtitle "Music by AI × Kotaro" -o thumbnail.png
```

Webアプリでは、**カバー画像を差し替えたとき**と**動画を書き出したとき**に自動で
作り直します。ライブラリの「サムネを作り直す」からいつでも作り直せます。

### サムネ画面で文字を編集する
サイドバーの**「サムネ」**（動画エディタとは別の画面）で、曲ごとに文字と
見た目を変えられます。打つそばからできあがりが出ます。

| 項目 | 内容 |
|---|---|
| 大きい文字 | 空にすると曲名に戻る。**改行を入れるとそこで必ず行が変わる**（自動の折り返し行数より優先） |
| 小さい文字 | 作者クレジットなど。空にすると出ない |
| いちばん下の文字 | ふだんはチャンネル名。空にすると出ない |
| 文字の位置 | 上下（上・中央・下）× 左右（左・中央・右）の**9か所**から選ぶ。黒幕も選んだ側に寄る |
| 文字の大きさ / 入る横幅 / 折り返す行数 / 区切り線 / 黒幕の濃さ | `brand.json` の既定を、この曲だけ上書きする |

編集した内容は `media/<曲>/thumb.json` に入ります。無い項目は曲名と
`brand.json` の既定が使われるので、**触った曲だけが変わります**。
「既定に戻す」で `thumb.json` を捨てて元に戻せます。

**YouTube へ投稿すると、そのままサムネイルとして設定されます。** 投稿時に画像が
無ければその場で作ります。`thumbnails.set` は連携済みの `youtube.upload` の許可で
通るので、連携のやり直しは要りません。ただし**チャンネルの電話番号確認**が必要で、
済んでいないと YouTube 側に断られます。その場合も動画の投稿自体は成功扱いのまま、
理由をログに残します（サムネイルは YouTube が選んだ静止画になります）。

一覧では縮小して表示されるため、曲名は動画の隅に出すものよりずっと大きく描き、
2行に収まる範囲でいちばん大きいサイズを自動で選びます。日本語は文字単位、
英語は単語単位で折り返し、行頭に句読点が来たら前の行へ送ります。
明るいイラストでも白文字が読めるよう、**文字が乗る範囲に合わせた黒幕**を
ぼかして重ねてから描いています。

| `brand.json` の項目 | 既定 | 意味 |
|---|---|---|
| `thumb_width` / `thumb_height` | 1280 / 720 | 出力サイズ（YouTube の推奨） |
| `thumb_align` | `bottom-right` | 文字の置き場所。`top`/`middle`/`bottom` と `left`/`center`/`right` を `-` でつなぐ |
| `thumb_scrim` | 0.85 | 黒幕の濃さ。0 で無効 |
| `thumb_title_scale` | 1.0 | 曲名の大きさの倍率 |
| `thumb_title_width` | 0.72 | 曲名を入れてよい横幅（画面幅に対する割合） |
| `thumb_title_lines` | 2 | 曲名の最大行数。超えると自動で小さくなる |

2MB（YouTube の上限）を超えたときだけ、自動で `thumbnail.jpg` に切り替わります。

## 仕組み
1. **Pillow / numpy** で下ごしらえのレイヤーを作る
   - 文字レイヤー（透過PNG）… `drawtext` を使わないので日本語・改行・縁取り・自動縮小が自由
   - バー形状マスク（PNG）… バーのすき間を「乗算するだけ」で表現する
   - 極座標変換マップ（16bit PGM 2枚）… 帯状のスペクトラムを円環に貼り替えるための座標表
2. **ffmpeg の filter_complex** で1パス合成
   ```
   背景(整形済み＋ゆっくりドリフト)
     └─ 半透明overlay ← スペクトラム
     │     バーの帯(spectrum.pyが計算) → マスク乗算 → 発光 → remap(円環化)
     │     → 明るさをそのまま不透明度に変換
     └─ overlay ← 文字レイヤー
          └─ フェードイン/アウト → H.264 + AAC
   ```

### 円形スペクトラムの作り方
ffmpeg に極座標の可視化フィルタは無いので、**横長の帯を `remap` で円環に貼り替える**。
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

### エディタと動画で同じ見た目になる仕組み
バーの高さは **`spectrum.py` が計算し、その結果を帯の画像にして ffmpeg に渡しています**。
ffmpeg の `showfreqs` は使っていません。

`showfreqs` とブラウザの `AnalyserNode` は、FFTの窓関数・正規化・周波数軸の取り方が
すべて違うため、補正値をかけても見た目が一致しませんでした
（同じ設定でバーの高さが平均3.5倍、showfreqs側は4本に1本が最大長に張り付く状態）。

いまは計算が1か所（`spectrum.py`）にあり、`editor.html` の `barValues()` が
同じ式をそのまま持っています。**片方を直したら、必ずもう片方も直してください。**

解析のパラメータはエディタのスライダーで変えられ、そのまま `brand.json` に入って動画に効きます。

| 設定 | 効果 |
|---|---|
| `analyser_fft_size` | 大きいほど周波数が細かく分かれ、反応は鈍くなる（512〜8192） |
| `analyser_smoothing` | 大きいほどバーの動きが滑らか・小さいほど機敏（0〜0.95） |
| `spectrum_min_hz` / `spectrum_max_hz` | 円周に割り当てる周波数の下端と上端 |
| `spectrum_tilt_db_oct` | 高域を持ち上げる傾斜(dB/oct)。0で無効。低音だけ巨大になるのを防ぐ |
| `spectrum_gain_db` | バー全体の振れ幅 |
| `spectrum_ascale` | 振幅の圧し方 `sqrt`／`cbrt`／`log`／`lin` |

窓関数は Blackman（Web Audio の仕様のため固定）、解析の標本化周波数は 48000Hz
（ブラウザの既定に合わせてある）です。

バーが最大長に達すると、そこで頭打ちになります（エディタも動画も同じ挙動）。
張り付いている割合はエディタの再生ボタン横に「振り切れ ◯%」と出ます。
気になる場合は **解析ゲインを下げる**か、**バーの最大長を伸ばして**ください。
動画の書き出し時にも、1%以上張り付いていると警告を出します。

### つまずきやすい点
- **`blend` の直後には必ず `format=rgb24` を置く。** 省略するとフォーマット交渉で YUV になり、
  `screen` / `multiply` が色差平面にも適用されて画面全体の色が壊れる。
  同じ理由で `overlay` にも `format=rgb` を明示している。
- **スペクトラムが低音だけ巨大になる。** `spectrum_tilt_db_oct` で高域を持ち上げて防ぐ。
  解析だけに掛かるので、出力音声の音質には影響しない。
- **バーの本数**は本数ぶんの幅で帯を作り、`scale=...:flags=neighbor` で引き伸ばす。
- **背景は `prepare_background()` で先に画面サイズまで整えておく。** ffmpeg 側で
  拡大縮小すると、静止画でも毎フレーム走って重い。
- **発光は帯のうちに掛ける。** 円環にしてから全画面にぼかしを掛けると、画素数が6倍以上になる。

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

---

# music studio（Webアプリ）

曲と背景イラストをアップロード → 動画を書き出し → YouTube へ投稿、までをブラウザから行うアプリです。
`make_video.py` をそのまま呼んでいるので、動画の見た目は上のツールと同じです。

## Ubuntu で動かす（いちばん簡単な手順）

```bash
sudo apt update
sudo apt install -y python3-venv fonts-ipafont-gothic    # フォントは動画の文字に必要
git clone https://github.com/nukolook7-sketch/Music.git
cd Music
./run.sh                                                  # → http://localhost:8000
```

`run.sh` が仮想環境の作成・依存のインストール・`.env` の用意までやります。
2回目以降も `./run.sh` だけで起動します。止めるときは `Ctrl+C`。

ffmpeg は `imageio-ffmpeg` が同梱するので別途入れなくて構いません
（`sudo apt install ffmpeg` で入れてあれば、そちらが優先されます）。

<details><summary>手動で動かす場合</summary>

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python3 -m server.app
```
</details>

### 常時動かす（サーバーに置く場合）

`systemd` に登録すると、再起動後も自動で立ち上がります。

```bash
sudo cp deploy/music-studio.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now music-studio
journalctl -u music-studio -f        # ログを見る
```

ユニットファイルの `User` と `WorkingDirectory` は自分の環境に合わせて書き換えてください。
別のPCやスマホからも開くなら `.env` に次を書きます。

```
HOST=0.0.0.0
PUBLIC_URL=http://<サーバーのアドレス>:8000
```

認証は付いていません。外から触れる場所に置くときは
**Tailscale や VPN、nginx の Basic 認証の内側**に入れてください。


## 画面

| タブ | できること |
|---|---|
| **スタジオ** | 曲（mp3/wav）と背景イラストをアップロードしてライブラリに追加。進捗ログもここ |
| **ライブラリ** | 曲ごとに「画像を差替 / 見た目を調整 / 動画を作成 / YouTubeへ投稿」 |
| **動画エディタ** | 上の `editor.html` をそのまま表示。ライブラリの曲を選んで `brand.json` を直接保存できる |
| **イラスト** | Gemini で曲ごとのジャケット（正方形）と動画の背景（16:9）を作り、使うものを選ぶ |
| **サムネ** | 曲ごとにサムネイルの文字・位置・見た目を編集 |
| **配信** | Spotify・YouTube Music に出すための曲情報、申請前の点検、一式の書き出し、各サービスでの状況 |
| **プロンプト** | YouTube説明文のテンプレート、Suno用プロンプトのプリセットとタグ集計 |
| **アカウント** | YouTube連携の状態、Suno / 自分のチャンネル / YouTube Studio / YouTube Music / Spotify for Artists / DistroKid / GitHub へのリンク、保管容量 |

## イラストを作る（Gemini）

「イラスト」画面で、曲ごとの絵を Gemini API に作らせます。

1. **ジャケットを作る** … 正方形・4K（4096×4096）。配信の 3000×3000 を拡大なしで満たす
2. 気に入った候補で **これから背景を作る** … その絵を参照させて 16:9・2K に広げる
3. **配信用ジャケットに使う** / **動画の背景に使う** … 選んだものだけが実際に使われる。
   背景を変えるとサムネイルも自動で作り直す

同じ絵から作るので、Spotify と YouTube で見た目が揃います。プロンプトは
「チャンネル共通の画風」＋「曲ごとの場面」＋自動で足す指示（文字を描かない、
中央と四隅を空ける）でできています。どのモデル・どのプロンプトで作ったかは
`media/<曲>/art/index.json` に残ります（AI 使用の申告や、権利を聞かれたときのため）。

### 準備（Google AI Pro のクレジットを使う）
**Google AI Pro の月額料金そのものには API の利用は含まれていません**（Gemini アプリや
AI Studio の画面で使う分だけ）。ただし特典として **毎月 $10 の Google Cloud クレジット**が
付き、これを Gemini API の支払いに回せます。

**注意: 2026年3月から、AI Studio で新しく請求を設定すると「前払い（Prepay）」になります。**
前払いでは、**前払いの残高が 0 のままだと AI Pro のクレジットも使われません。**
最低額（$5〜10）を一度入金すると、以後は**クレジットが先に使われ**、入金した分はその後に使われます
（入金分は払い戻しできず、1年で失効します）。そのための手順です。

1. **Google Developer Program に参加する**
   AI Pro に加入している Google アカウントで https://developers.google.com/program を開き、
   「参加」してプロフィールを作ります。
2. **クレジットを有効にする**
   特典のページ（https://developers.google.com/program/my-benefits）で Google Cloud の
   クレジットを有効にし、**請求先アカウント**（Cloud Billing）を選んで適用します。
   請求先アカウントが無ければここで作ります（カードの登録が必要です）。
3. **API キーを作る**
   https://aistudio.google.com/apikey で「API キーを作成」。どのプロジェクトのキーかを覚えておきます。
4. **そのプロジェクトに前払いで入金する**
   AI Studio のプロジェクト一覧（https://ai.studio/projects）でキーのプロジェクトを開き、Billing から
   **最低額を入金**します。このとき選ぶ請求先アカウントが、**2 でクレジットを適用したものと同じ**か
   確かめてください（Google Cloud コンソールの「お支払い」→「クレジット」に Developer Program の
   クレジットが出ていれば合っています）。
   **自動チャージ（auto-reload）は切ったまま**にしておくと、残高より多く使われることはありません。
5. **`.env` にキーを書く**
   ```
   GEMINI_API_KEY=ここに作ったキー
   ```
   `./run.sh` で起動し直すと、必要なパッケージ（`google-genai`）も自動で入ります。
   `.env` は git に入らないので、キーが GitHub に上がることはありません。

### うまくいかないとき
| 表示 | 原因と対処 |
|---|---|
| 前払い残高が 0 です（`prepayment credits are depleted`） | 上の手順 4。前払い方式では残高 0 だとクレジットも使われません。入金後、反映に数分かかることがあります。**入金済みで残高も表示されているのに続く**場合は Google 側の請求の同期の不具合として報告が多く、AI Studio のフォーラムで同期を依頼している例があります |
| API キーが使えませんでした | キーの貼り間違い（前後の空白・引用符）か、別のプロジェクトのキー |
| モデルが見つかりません | モデルの提供終了。`GEMINI_IMAGE_MODEL` を今の名前に変える |
| GEMINI_API_KEY が設定されていません | `.env` がリポジトリの一番上（`run.sh` と同じ場所）にあるか、書いたあとアプリを起動し直したか |

### 料金の目安と止め方
| 作るもの | 大きさ | 1枚の目安 |
|---|---|---|
| ジャケット | 4K | 約 $0.15 |
| 動画の背景 | 2K | 約 $0.10 |

1曲（ジャケット＋背景）で約 $0.25、クレジットの $10 で**月に約40曲分**です（作り直した分も数えます）。
アプリも今月の使用額を数えていて、`.env` の `GEMINI_MONTHLY_BUDGET_USD`（既定 10）を超えそうなら
生成を止めます。ここは目安なので、正確な請求額は Google Cloud コンソールで見てください。

### 知っておくこと
- **モデルの入れ替わりが速いです。** 以前の Nano Banana（`gemini-2.5-flash-image`）は
  2026年10月2日に提供終了です。ここでは `gemini-3.1-flash-image-preview` を使っています。
  「モデルが見つかりません」と出たら、`.env` の `GEMINI_IMAGE_MODEL` を今の名前に変えてください。
- Gemini の画像には、目に見えない AI 生成の印（SynthID）が入ります。配信では AI 使用を申告するので問題ありません。
- 商用利用はできます（Google は生成物の所有権を主張しません）。ただし AI だけで作った絵は、
  多くの国で著作権が認められにくく、他人に使われても止めにくいことは知っておいてください。
- 「〇〇（実在の作家）風」とは書かないでください。似ているだけでも配信で苦情や却下の元になります。

参考:
[前払いと後払い](https://ai.google.dev/gemini-api/docs/billing) /
[AI Pro のクレジットと前払い（フォーラム）](https://discuss.ai.google.dev/t/10-monthly-developer-program-credits-visible-in-gcp-billing-but-ai-studio-forces-prepay-top-up-no-available-credits/143815) /
[Google AI Pro と API](https://ai.google.dev/gemini-api/docs/google-ai-plans) /
[AI Pro のクレジット](https://blog.google/innovation-and-ai/technology/developers-tools/gdp-premium-ai-pro-ultra/) /
[Gemini の画像生成](https://ai.google.dev/gemini-api/docs/image-generation) /
[料金](https://ai.google.dev/gemini-api/docs/pricing)

## 収益化と配信（Spotify / YouTube Music）

### 先に知っておくこと
- **Spotify にも YouTube Music にも、個人が曲を上げる API はありません。**
  ディストリビューター（DistroKid など）経由で配信します。ディストリビューターにも
  公開 API は無いので、**申請そのものはディストリビューターの画面で手作業**です。
  このアプリは「申請に要るものを揃えて点検し、一式を書き出し、公開後の状況を記録する」
  ところまでを受け持ちます。
- **ディストリビューター選び。** DistroKid は AI 生成の曲を、申告すれば受け付けます。
  TuneCore（米国）は 100% AI 生成の作品を配信しないと明言しています。
  どこでも**申請時に AI 使用の申告が必要**で、申告しないと後から収益を取り消されることがあります。
- **Suno の権利。** 商用に使えるのは**有料プラン（Pro / Premier）に入っている間に作った曲だけ**。
  あとから加入しても遡りません。2026年9月からダウンロードに月の上限があります（Pro は月20回）。
- **YouTube の収益化。** 広告収益には登録者 1,000 人 ＋ 12か月で総再生時間 4,000 時間
  （またはショート 90日で 1,000 万回）が必要です。加えて「不自然なコンテンツ」ポリシーで、
  テンプレートで量産した変化の乏しい動画は収益化の対象外になります。曲ごとに背景を変える、
  説明文にその曲だけの内容を書く、短期間に大量に上げない、が大事です。
- **Content ID の落とし穴。** ディストリビューターで YouTube Content ID を有効にすると、
  **自分のチャンネルの動画に自分の曲の申し立てが付く**ことがあります。DistroKid では
  動画ごとに Allowlist で外します（チャンネル丸ごとは外せません）。

### 配信の流れ
1. 「配信」画面の**共通設定**でアーティスト名・ディストリビューター・Suno のプランを入れる
2. 曲を選び、ジャンルと公開日を入れる（公開日は **2〜3週間先**がおすすめ。Spotify for Artists で
   プレイリストに売り込めるのは公開日の7日以上前まで）
3. **原本（WAV / FLAC）**を入れる。取り込み時に WAV で上げた曲は自動で原本として残っています。
   MP3 しか無い曲は点検で注意が出ます
4. 点検に「要修正」が無くなったら**「配信用に書き出す」**。`audio.wav`・正方形の `cover.jpg`・
   入力欄に写すための `metadata.txt` が ZIP になります
5. ディストリビューターの画面で申請し（**AI 使用を申告**）、「申請済み」にする
6. 公開されたら Spotify / YouTube Music の URL を入れる（「探す」ボタンで検索を開けます）

ジャケットは文字の無い背景から中央を正方形に切り抜いて作ります（1000×1000 以上、3000×3000 推奨）。
動画用の背景は 16:9 なので、正方形の大きい画像があれば「配信用ジャケット」に入れてください。

配信の情報は曲ごとに `media/<曲>/release.json`、原本は `master.wav` などに入ります。

### 自分の公式アーティストチャンネル
ディストリビューター経由のリリースが **1つ**あれば、自分のチャンネルを公式アーティストチャンネル（OAC）に
できます。トピックチャンネルと統合され、登録者も合算されます。申請はディストリビューター経由です。

参考:
[Suno × Warner の変更](https://www.digitalmusicnews.com/2025/12/22/suno-warner-music-deal-changes/) /
[DistroKid・TuneCore の AI 方針](https://undetectr.com/blog/distrokid-tunecore-cdbaby-ai-policies-compared) /
[DistroKid のジャケット要件](https://support.distrokid.com/hc/en-us/articles/360013534334-What-Are-the-Requirements-for-Album-Artwork) /
[DistroKid と Content ID](https://support.distrokid.com/hc/en-us/articles/360013535314-What-is-YouTube-Content-ID) /
[YouTube 収益化ポリシー](https://support.google.com/youtube/answer/1311392?hl=en) /
[公式アーティストチャンネル](https://support.google.com/youtube/answer/7336634?hl=en)

## サブエージェント

Claude Code で、このリポジトリを開いて頼むと、内容に応じて担当に振り分けられます
（`/agents` で一覧を確認できます）。担当はアプリを `studio.py` 経由で操作するので、
**アプリを起動しておいてください**（`./run.sh`）。

| 担当 | 頼めること |
|---|---|
| `youtube-manager` | 動画・サムネイルの作成、YouTube への投稿、再生数の確認、収益化の条件の確認 |
| `spotify-manager` | 配信用の曲情報の入力、申請前の点検、一式の書き出し、状況の記録、プレイリスト申請文の下書き |
| `youtube-music-manager` | YouTube Music への掲載の確認と記録、公式アーティストチャンネル、Content ID の対処 |

頼み方の例:
- 「今週追加した曲の動画を作って、できたら一覧を見せて」
- 「夜明けのまえにを Spotify に出したい。何が足りない？」
- 「配信した曲で YouTube Music に載ってないのはどれ？」

**安全のための決まり:** YouTube への投稿は、依頼の中であなたがその曲の投稿を
はっきり承認したときだけ行います（`studio.py upload` は `--yes` が無いと投稿しません）。
アーティスト名・公開日・ISRC・URL などは推測で入れず、分からなければ聞き返します。
`secrets/` と `.env` には触れず、git の操作もしません。モデルは `sonnet` にしてあります
（各ファイルの `model:` で変えられます）。

### studio.py（コマンドで操作する）
```bash
python3 studio.py status                 # アプリと YouTube 連携の状態
python3 studio.py tracks                 # 全曲の段階と各サービスでの状況
python3 studio.py video 夜明け           # 曲名の一部でも指定できる
python3 studio.py upload 夜明け          # 内容の確認だけ。投稿するなら --yes
python3 studio.py yt-stats               # 再生数など
python3 studio.py release check 夜明け   # 配信前の点検
python3 studio.py release export 夜明け  # 配信用の一式を書き出す
python3 studio.py release mark 夜明け spotify https://open.spotify.com/track/...
```
`--json` を付けると JSON で出ます。別のマシンのアプリを操作するときは `STUDIO_URL` を指定します。

## 投稿用の説明文

「プロンプト」タブの説明文テンプレートに `[TITLE]` と `[NOTE]` を書いておくと、
曲を取り込むときにタイトルと「説明文への追記」で置き換わり、その曲の説明文として保存されます。
投稿時はその文章がそのまま YouTube の概要欄になります。

## YouTube の認証情報を置く

置き場所は `secrets/` の下、名前は次の2つに決まっています。

| ファイル | 中身 | 必須 |
|---|---|---|
| `secrets/client_secret.json` | Google Cloud で作った OAuth クライアント | ◯ |
| `secrets/token.json` | 連携後のアクセス権（refresh token） | 連携すれば自動でできる |

### すでにファイルを持っている場合

取り込みコマンドを使うと、**中身を見て種類を判別し、正しい名前で置いて、使えるかどうか確かめます**。

```bash
python3 -m server.import_token ~/Downloads/client_secret_xxx.json
python3 -m server.import_token ~/token.json
python3 -m server.import_token                 # いまの状態を確認するだけ
```

古い形式のトークン（`access_token` / `scope` という名前で入っているもの）も自動で変換します。
`client_id` や `client_secret` が入っていないトークンは、先に `client_secret.json` を
取り込んでおくと補完されます。手で置く場合は上の表の名前で `secrets/` に入れるだけです。

確認すると、許可されている範囲まで表示されます。

```
✔ トークンは有効です
  許可されている範囲:
    - https://www.googleapis.com/auth/youtube.upload
    - https://www.googleapis.com/auth/youtube.readonly
✔ チャンネル: Kotaro Sound (@kotaro-sound)
```

投稿には `youtube.upload` が必要です。`youtube.readonly` は
チャンネル名や登録者数を表示するためだけのもので、無くても投稿はできます。

### 更新したのに画面が変わらないとき

サーバー起動時に、いま動いているコードが表示されます。
アカウントタブの「環境」カードにも同じものが出ます。

```
music studio → http://127.0.0.1:8000   （保管場所: …/media）
  コード: a65970f 09/22 11:23 / ファイル更新 09/22 11:41 / エディタの解析設定 あり
```

ここが古い場合は、リポジトリが更新できていません。

```bash
cd ~/Music
git status --short        # 変更が残っていると pull が中断されている
git stash                 # 残っていたら退避してから
git pull
```

「エディタの解析設定 あり」なのに画面が古いままなら、ブラウザのキャッシュです。
**Ctrl+Shift+R**（Macは Cmd+Shift+R）で再読み込みしてください。
以降はサーバーがキャッシュを禁止するヘッダを返すので、起きなくなります。

ポート8000を古いサーバーが掴んだままのこともあります。

```bash
ss -ltnp | grep 8000      # 動いているプロセスを確認
```

### うまくいかないとき

| 表示される内容 | 原因と対処 |
|---|---|
| `(insecure_transport) OAuth 2 MUST utilize https` | `http://localhost` のコールバックが拒否されていた。**修正済み**なので `git pull` して起動し直す |
| `(invalid_grant) Missing code verifier.` | 同意画面に送った検証値をトークン交換に引き継げていなかった。**修正済み**なので `git pull` して起動し直す |
| `redirect_uri_mismatch` | Google Cloud の「承認済みのリダイレクト URI」に、いま開いているURLと**完全に同じ文字列**が登録されていない。`http://localhost:8000/oauth/youtube/callback` を登録する（`127.0.0.1` と `localhost` は別物として扱われる） |
| `invalid_client` | `secrets/client_secret.json` が別のプロジェクトのもの。ダウンロードし直して `python3 -m server.import_token` で入れ直す |
| `access_denied` | OAuth 同意画面の「テストユーザー」に自分のGoogleアカウントを追加する |

`http://192.168.x.x:8000` のようなLAN内のアドレスで開いている場合、Googleはそのリダイレクト先を
受け付けません。連携のときだけ**サーバーと同じ端末から `http://localhost:8000` で開いて**ください
（トークンさえ作れば、以降はどの端末から開いても投稿できます）。

### まだ無い場合（初回）

1. 投稿用のGoogleアカウントで YouTube チャンネルを作る
2. [YouTube Data API v3](https://console.cloud.google.com/apis/library/youtube.googleapis.com) を有効化
3. OAuth 同意画面を「外部」で作り、自分をテストユーザーに追加
4. 認証情報 → OAuth クライアント ID → **ウェブ アプリケーション** を選び、
   承認済みのリダイレクト URI に `http://localhost:8000/oauth/youtube/callback` を登録
5. ダウンロードしたJSONを `secrets/client_secret.json` に置いてサーバーを再起動
6. アカウントタブの「YouTube と連携する」を押して許可

以降は投稿ボタンだけで完了します（アクセス権は `secrets/token.json` に保存され、自動で更新されます）。
公開範囲は既定で**限定公開**です。アカウントタブで変更できます。

`secrets/` はチャンネルへの投稿権限そのものです。Git には入りません（`.gitignore` 済み）。
ファイルの権限は取り込み時に自分だけが読める形（600）にしています。

## PCの容量を使わない

3通りあります。組み合わせても構いません。

1. **保管場所を移す** — `.env` の `MEDIA_ROOT` に外付けドライブ・NAS・サーバー上のパスを指定する。
   ```
   MEDIA_ROOT=/mnt/storage/music-studio
   ```
2. **投稿後に動画を消す**（既定で有効） — `DELETE_VIDEO_AFTER_UPLOAD=true`。
   投稿が終われば動画の本体はYouTube側にあるので、手元の mp4 は消してしまってよい。
   曲と画像（数MB）だけが残るので、作り直しもできます。
3. **アプリごとLinuxサーバーに置く** — VPSや自宅サーバー、Raspberry Pi で動かし、ブラウザから使う。
   PC側には何も残りません。

```bash
# サーバーに置く場合
HOST=0.0.0.0
PORT=8000
PUBLIC_URL=https://music.example.com     # OAuthのリダイレクト先にも使われる
MEDIA_ROOT=/srv/music-studio/media
```

認証を付けていないので、外部に公開するときは
**リバースプロキシのBasic認証やVPN、Tailscale などの内側に置いてください**。
`secrets/` にはYouTubeへの投稿権限が入ります（`.gitignore` 済み・Gitには入りません）。

## 構成

```
server/app.py      画面から呼ばれるAPIの入口
server/store.py    ディスク上の保管場所（MEDIA_ROOT配下）
server/jobs.py     動画書き出し・投稿をバックグラウンドで走らせる
server/youtube.py  OAuth連携と動画投稿・サムネイル設定・再生数
server/release.py  配信（Spotify / YouTube Music）の準備・点検・書き出し・記録
server/imagegen.py Gemini API でイラストを作る（候補の管理・使用額の上限）
server/import_token.py  既存のOAuthファイルを取り込むコマンド
run.sh             起動スクリプト（初回の用意もこれ1つ）
deploy/            systemd のユニットファイル
static/index.html  画面
editor.html        動画エディタ（単体でも、アプリの中でも動く）
make_video.py      動画の書き出し本体
make_thumbnail.py  サムネイルの書き出し
studio.py          アプリをコマンドから操作する（サブエージェントが使う）
.claude/agents/    サブエージェントの定義
```

トラック1件は `MEDIA_ROOT/<slug>/` にまとまっています
（`track.json` / `music.mp3` / `cover.png` / `video.mp4` / `thumbnail.png` / その曲用の `brand.json`、
配信まわりの `release.json` / `master.wav` / `release_cover.png` / `release.zip`、
Gemini で作ったイラストの候補 `art/`）。
データベースは使っていないので、フォルダごとコピーすれば引っ越せます。
