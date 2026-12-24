<p><img src="docs/images/logo/lockup-dark.svg" alt="bdmvkit" height="56"></p>

# bdmvkit

**Python だけで Blu-ray（BDMV）をオーサリングするライブラリです。** Blu-ray プレーヤーがディスクを操作するときに読むファイルを書き出します。

* チャプターマーク付きのプレイリスト（`.mpls`）
* プレーヤーがシーク（再生位置の移動）に使う位置表付きのクリップ情報（`.clpi`）
* HDMV のナビゲーション命令を入れた `index.bdmv` と `MovieObject.bdmv`
* メニュー：ボタン、ボタン間の矢印キーの移動先、ボタンが実行する命令を入れた Interactive Graphics ストリーム
* PGS 字幕ストリーム（`.sup`）

ffmpeg と x264 を使い、Blu-ray 向けの設定でクリップをエンコードする機能もあります。標準ライブラリ以外に依存せず、ffmpeg が必要なのはエンコードのときだけです。

**状態：1.0。** チャプター・音声・字幕付きのタイトル、プレイリスト（順番・ランダム・シャッフル）と全再生、ボタンでタイトル・チャプター・プレイリスト・別のメニューへ移ったり音声と字幕を切り替えたり、選ぶボタンを指定してメニューを開いたりするメニューを作れます。ループ回数、終了時の移動先の上書き、リンクのトランジション、タイトルごとに使えなくするリモコンキー、720p にも対応します。このナビゲーションは [oncemore](https://github.com/kajisho5/oncemore) が書くものとバイト単位で同じです。0.4 で再生中のタイトルに重ねるポップアップメニューに、0.5 で動きや音楽のあるメニューに、0.6 で 720p メニューのボタンストリームに、0.7 で DTS-HD の音声トラックに、0.8 で記録ディスクのビットレート計画に、0.9 で動画や BGM を 1 回再生して最後の画面で止まるメニューに、0.10 で強制字幕のトラックに、0.11 で 1 タイトル 32 本までの音声トラックに対応しました。0.11.1 では、正しくない入力に対して、0.11 のように Python の生のエラーで止まるのではなく、何が悪いかを書いた `BdmvError` で止まります（断るものは後述）。0.11.2 では、ffmpeg がデコードできない静止メニューの画像を断ります。0.11.1 では ffmpeg が止まらなくなっていました。0.11.3 では、`disc.json` の値の JSON の型が違うとき、その値を名指しした `BdmvError` で断ります。また、`disc.json` のタイトルで強制字幕のトラックを指定できます（`"forced_subtitle"`）。0.12 でマルチアングルのタイトルに対応しました。同じ場面を別の視点で撮った映像を、リモコンのアングルキーで切り替えます（切り替えには途切れがあり、シームレスではありません。後述）。0.13 では、ディスク上のどのクリップも、規格のとおりアラインドユニットの切れ目で終わるようにしました。また、タイトルに「テール」を付けられます。メニューか停止が続くところで、タイトルの後に再生するクリップです（どちらも後述）。0.14 では、タイトルごとに映像の種類と転送レートを指定できます（AVCHD Progressive のプレーヤー向けの 1080p 59.94）。また、2160 ラインのディスク、つまり SDR か HDR10 の HEVC クリップを入れた Ultra HD Blu-ray のフォルダを書けます。さらに、すでにディスクにあるクリップをそのまま使ったタイトルを作れます。そうしたクリップの一部をエンコードせずに切り出すことも、字幕トラックの時刻をずらすこともできます（いずれも後述）。

## なぜ作ったか

オープンソースの Blu-ray ツール（tsMuxer など）は、映像や音声を BDMV フォルダにまとめるところまでで、その上のナビゲーションの層は作りません。ナビゲーションの層とは、メニュー、ムービーオブジェクト、プレイリストと命令のことです。

bdmvkit はこの層を自前で書き、作ったディスクをすべて libbluray で再生して確かめています。

## インストール

```sh
pip install bdmvkit
```

リリースはバージョン番号で決まります。`pyproject.toml`（と `bdmvkit/__init__.py`）のバージョンがまだタグの無い番号で `main` に入ると、`.github/workflows/release.yml` がテスト・ビルド・タグ付きの GitHub リリース・PyPI 公開（trusted publishing、環境 `pypi`）まで行います。バージョンを上げた PR をマージするだけで済みます。

## 版の番号

1.0.0 の中身は 0.14.0 と同じで、変わったのは番号だけです。[oncemore](https://github.com/kajisho5/oncemore) はこれでBlu-rayを作っています。Python のパッケージと Rust のクレートが書くバイト列は同じです。対象は、この README に書いてある関数、コマンド、`contract/contract.json` です。これからは、それらを使う側が動かなくなる変更と、不具合の修正ではないのに同じ入力から違うバイト列ができる変更のときに、最初の数字を上げます。

## 使い方

```python
from bdmvkit import Disc
from bdmvkit.encode import encode_clip

encode_clip("feature.mov", "feature.m2ts", chapters=[0, 300, 600])   # チャプター位置をキーフレームに
encode_clip("extras.mp4", "extras.m2ts", fps=(25, 1))

disc = Disc()
disc.add_title("feature.m2ts", chapters=[0, 300, 600], audio=[("ac3", 2, "ja")])
disc.add_title("extras.m2ts", fps=(25, 1))
disc.write("out")                       # out/BDMV/...
```

1 つのクリップに複数の音声トラックを入れられます。映像ファイル自身の音声でも別のファイルでもよく、k 番目のトラックがタイトルの k 番目の音声トラックになります（音声の無いファイルは無音、映像より短い音声は無音で埋めます）。

```python
from bdmvkit.encode import AudioTrack

encode_clip("feature.mov", "feature.m2ts", audio=[
    AudioTrack(),                                   # 映像ファイル自身の音声、AC-3
    AudioTrack("commentary.wav", "lpcm"),           # 別のファイル、LPCM
    AudioTrack("feature.mov", "ac3", 6, stream=1),  # 2 本目の音声ストリーム、5.1ch
])
disc.add_title("feature.m2ts", audio=[("ac3", 2, "en"), ("lpcm", 2, "en"), ("ac3", 6, "ja")])
```

`Disc.write` は、タイトルが宣言したトラックがすべてクリップにあるかを確かめます。

拡張ごとコピーした DTS は、その種類どおりに `"dtshd"`（DTS-HD High Resolution Audio）または `"dtshd_ma"`（DTS-HD Master Audio）と宣言し、48 kHz を超えるときはサンプリングレートも書きます（`("dtshd_ma", 8, "en", 96000)`。LPCM も 96・192 kHz にできます）。ffmpeg はクリップ内の DTS を拡張ではなくチャンネル数で区別して書くため、`Disc.write` がディスクに置くコピーの DTS トラックを、タイトルの宣言どおりの種類に書き換えます。

```python
encode_clip("feature.mkv", "feature.m2ts", audio=[AudioTrack("feature.mkv", "copy", 8)])
disc.add_title("feature.m2ts", audio=[("dtshd_ma", 8, "en")])
```

タイトルにはアングルを付けられます。同じ場面を撮った別のクリップで、見る人はリモコンのアングルキーで切り替えます。タイトルのクリップがアングル 1 です。各アングルはタイトルと同じようにエンコードし（同じ音声・字幕トラック、フレームレート、チャプターのキーフレーム）、長さも同じにします。映像の始まりと終わりの時刻がアングル 1 と同じでなければなりません。

```python
for name in ("stage", "left", "right"):
    encode_clip(f"{name}.mov", f"{name}.m2ts", chapters=[0, 300])
disc.add_title("stage.m2ts", chapters=[0, 300], angles=["left.m2ts", "right.m2ts"])
```

`disc.json` では、タイトルに `"angles": ["left.m2ts", "right.m2ts"]` と書きます。そのタイトルを再生するプレイリストや全再生でもアングルを切り替えられます。アングルのあるタイトルにはポップアップメニューを付けられません（ボタンがアングル 1 のクリップにしか入らないため）。

`Program`（`bdmvkit.nav.write_program` が書くもの）のタイトルには、テールを付けられます（`Title(..., tail="black.m2ts")`）。メニューか停止が続くところでタイトルの後に再生するクリップで、タイトルから次のタイトルへ続くところでは再生しません。数秒の黒い画面と無音を入れるためのものです。長いタイトルの終わりを表示しないままメニューへ移るプレーヤーが見つかっています。最後のクリップを読み終えたらすぐ次へ進むプレーヤーなら、省かれるのはタイトルの終わりではなくテールになります。テールは、タイトルと同じフレームレートで、同じ数の音声トラックを同じ言語の順に入れてエンコードしてください（形式が違うときは `tail_audio` で示します。DTS-HD のタイトルの後の AC-3 など）。見る人が選んだトラックの番号を、プレーヤーがそのまま使うためです。いくつかのタイトルで 1 つのクリップを共有でき、ディスクに入るのは 1 つです。テールはチャプターになりません。スライドショー（`hold`）には付きません。`bdmvkit.nav.tailed(program)` は、テールを再生するタイトルを返します（クリップがまだ無くても使えます）。

`Program` のタイトルには、映像の種類と転送レートも指定できます。クリップ情報、プレイリスト、クリップの最後のパケットがそのとおりになります。

```python
from bdmvkit.nav import write_program
from bdmvkit.program import Button, Menu, Program, Title

write_program(Program([
    Title("1", "camera.m2ts", fps=(60000, 1001), video="1080p", ts_rate=28_000_000 // 8),
    Title("2", "film.m2ts")]), "out")
```

`video="1080p"` は 1080 ラインのプログレッシブで、23.976、50、59.94 です（25 と 29.97 は倍のレートで入れます）。AVCHD のディスクとそのプレーヤーのためのものです。2011 年の AVCHD 2.0 には、毎秒 50 枚と 59.94 枚の 1080 ライン（28 Mbit/s まで）があります（[AVCHD](https://en.wikipedia.org/wiki/AVCHD) の AVCHD Progressive）。BD-ROM の規格にある 1080p は 23.976 と 24 だけです（Blu-ray Disc Association のホワイトペーパー 2.B、2005 年 3 月、3.3）。メニューとトランジションは、このときも 1080 ラインの 23.976、25、29.97 のどれかで、指定しなければ最初のタイトルのレートになります。最初のタイトルが 1080p の 50 か 59.94 なら、`Menu` の `fps` か、全体に効く `Program` の `fps` を指定してください（なければ断ります）。`ts_rate` の単位は毎秒のバイト数で、指定しなければ 6,000,000（48 Mbit/s）、これが上限でもあります。タイトルのアングルとテールも、同じ映像の種類と転送レートになります。クリップは自分でエンコードした H.264 で、タイトルの指定どおりの映像かどうかを bdmvkit は調べません。

`video="2160"` の `Program` は **Ultra HD Blu-ray** のフォルダになります。

```python
write_program(Program(
    [Title("1", "film.m2ts", dynamic_range="hdr10", end="menu:main"),
     Title("2", "extra.m2ts", fps=(60000, 1001))],
    menus=[Menu("main", "menu.m2ts", [Button("play", "title:1"), Button("extra", "title:2")],
                fps=(24000, 1001))],
    first_play="menu:main", video="2160"), "out")
```

ファイルのバージョンは 0300 です。クリップは 3840 x 2160 の HEVC（ストリームタイプ 0x24。ほかは断ります）で、23.976、24、25、50、59.94 のどれかです。29.97 は 59.94 で入れます（理由は下の「ディスクの作り」にあります）。タイトルとメニューの `dynamic_range` は `"sdr"` か `"hdr10"` です。SDR が BT.709 でないときは、タイトルの `color_space` に `"bt709"` か `"bt2020"` を指定します（HDR10 は BT.2020 です）。リンクのトランジションのレンジは、それを再生するボタンのあるメニューと同じです。index には、ディスクが最初に再生するもののレンジを書きます。転送レートは、タイトルの `ts_rate` がなければ 63.45 Mbit/s です。メニューのボタンと字幕は、Blu-ray と同じく 1920 x 1080 の上に置きます（`formats.graphics_size("2160")`）。bdmvkit 自身のエンコーダーが作るのは H.264 だけなので、クリップは自分でエンコードします。`disc.json` ではこのディスクを指定できません。ほかにも、`Program` にしかないものは `disc.json` に書けません：タイトルの `video`、`ts_rate`、`dynamic_range`、`color_space`、`ready`、`tail`、`hold`、メニューの `dynamic_range`、リンクのトランジションです。書いてあれば、無視して作るのではなく、キーの名前を示して断ります。

`Program` のタイトルは、暗号化されていないディスクにすでにあるクリップを**そのまま**使って作れます。`Title.ready` に `ReadyPiece` を並べると、1 つが 1 つのプレイアイテムになります。クリップは 1 バイトも変えず、クリップ情報もそのまま書きます。

```python
from bdmvkit.clip import read_clpi
from bdmvkit.cut import cut_clip
from bdmvkit.nav import write_program
from bdmvkit.program import Audio, Program, ReadyPiece, Title

with open("disc/BDMV/CLIPINF/00004.clpi", "rb") as f:
    clpi = f.read()
info = read_clpi(clpi)                                   # ストリーム、時刻、キーフレーム
video, english, japanese = info.streams
part = cut_clip("disc/BDMV/STREAM/00004.m2ts", clpi,
                info.start + 45000 * 60, info.start + 45000 * 90, "part.m2ts")   # 1:00 から 1:30 まで
write_program(Program([
    Title("1", None, chapters=[0, 600], audio=[Audio(0x81)],
          ready=[ReadyPiece("disc/BDMV/STREAM/00004.m2ts", clpi, [video, japanese], info.start, info.end)]),
    Title("2", None, audio=[Audio(0x81)],
          ready=[ReadyPiece("part.m2ts", part.clpi, [video, english.with_lang("eng")],
                            info.start + 45000 * 60, info.start + 45000 * 90)])]), "out")
```

クリップの元のディスクはそのまま残ります。`write_program` がコピーするからです。ディスクのためにエンコードしたクリップのほうは、`move=False` を指定しないかぎり、元のフォルダから新しいフォルダへ移します。`move=True` を指定すると、そのまま使うクリップも移します（すでにコピーしてあるクリップのためのものです）。`"out"` は、クリップのあるフォルダとは別のフォルダにしてください。読む前のクリップにこのディスクのクリップを上書きすることになるときは、断ります。

`streams` は、クリップの映像と、タイトルに入れる音声・字幕トラックです。見る人が切り替える順に並べます。並べなかったものはクリップに残りますが、プレーヤーには出ません。`StreamEntry` は PID と、プレイリストがそのストリームについて書く 5 バイトです。`with_lang` で言語を変えられます。`first` と `end` はプレイアイテムの IN と OUT で、クリップ自身の時間軸の 45 kHz の値です。タイトルの `audio` と `subtitles` は、どのトラックが既定か、強制字幕かを示すもので、並べたトラックと同じ数だけ書きます。チャプターは、すべてのピースを通したタイトルの先頭からの秒数で、キーフレームかピースの始まりに置きます。タイトルの終わりより後のものは、ほかのタイトルと同じく、最後のキーフレームに置きます。`connection` は 1 です。元のディスクでシームレスにつながっていて、ここでも続けて再生するクリップだけは、5 か 6 にできます（そのようなクリップが満たすべき条件は調べません。この番号の意味を書いた公開の資料は見つかっておらず、JP 4228767 B2 の [0199] にあるのは、`connection_condition` が継ぎ目なく再生できるかどうかを示すということだけです。元のディスクにある番号をそのまま渡してください）。いくつかのピースが使うクリップも、ディスクには 1 つだけ入ります。このタイトルにはテールと、使えなくするキーを付けられ、メニューとプレイリストからほかのタイトルと同じようにリンクできます。アングル、ポップアップメニュー、ボタンはありません。テールは最後のクリップと同じようにエンコードしてください。タイトルの `fps`、`video`、`dynamic_range`、`color_space` で指定しなければ、レート、映像の種類、ダイナミックレンジ、色空間は最後のクリップと同じものとして扱います。クリップをこう使えるかどうかは、`nav.check_ready(piece, video)` で前もって分かります。

`cut_clip` は、クリップの一部をエンコードせずに独立したクリップとして書き出します。始まりは指定した開始位置かその前のキーフレーム、終わりは指定した終了位置から 1 秒以上後の最初のキーフレームです。映像より遅れて届く音声も入れるためです。新しいクリップの時刻は元のままなので、指定した IN と OUT の値はそのまま使えます。先頭には、切り出す部分の直前のプログラムテーブルを置きます。切り出す部分より前に始まったものの続きのパケットは省き、終わりで途切れるものはヌルパケットに変え、最後のアラインドユニットをヌルパケットで埋めます。始まりのキーフレームより前に始まった字幕は、そこでまだ表示されているはずのものでも入りません。プレーヤーがそのキーフレームへ飛んだときに表示しないのと同じです。入れたいときは、字幕が始まる前から切り出してください。クリップ情報は作り直します。パケット数、1 つの時刻のシーケンス、残ったキーフレームの位置表です。クリップ全体を切り出すと、最後のユニットを埋めた同じクリップになります。

`pgs.shift(data, by)` は、字幕トラック（`.sup`）の時刻を 90 kHz の単位で `by` だけずらします。クリップから取り出したトラックは、クリップと同じ時刻から始まるためです。0 より前に表示されることになるものは省きますが、0 の時点でまだ表示されている字幕は残します。

メニューは 1 枚の画像とボタンでできています。ボタンは、選択されたときの見た目の画像（指定すれば決定したとき・選択される前の画像も）を 1920 × 1080 のメニュー上の位置に置き、リンク先を付けます。

```python
from bdmvkit import Disc, MenuButton

disc = Disc()
disc.add_title("feature.m2ts", chapters=[0, 300, 600], end="menu:main")
disc.add_menu("main", "menu.png", [
    MenuButton("play", 160, 700, "play-lit.png", "play-on.png", action="title:1"),
    MenuButton("scene2", 160, 800, "scene2-lit.png", action="chapter:1:2"),
])
disc.write("out")
```

ボタンの `action`、タイトルの `end`（再生が終わったときの移動先）、ディスクの最初の再生は「アクション」で書きます：`title:<n>`、`chapter:<n>:<c>`、`playlist:<id>`、`playall`、`menu:<id>`（`menu:<id>:<button>` でそのボタンを選んだ状態）、`lastmenu`、`resume`、`audio:<n>`、`subtitle:<n>` または `subtitle:off`、`stop`。矢印キーは、ボタンの `nav`（`{"down": "scene2"}`）で指定しない限り、その方向でいちばん近いボタンへ移ります。ボタンのストリームだけを作る `bdmvkit.igs` は、ほかのツールからも使えます。`igs.ig_stream(buttons, frame_rate, size=(1280, 720))` で 720p のメニューにボタンを置けます。

```python
disc = Disc(title_key="menu:main")
a = disc.add_title("feature.m2ts", chapters=[0, 300], audio=[("ac3", 6, "en"), ("ac3", 6, "ja")],
                   subtitles=["en", "ja"], default_subtitle=1, end="lastmenu")
n = disc.add_title("notice.m2ts", prohibit=["next", "fast_forward", "menu"], end="title:1")
disc.add_playlist("both", [n, (a, 2, None)], order="shuffle", end="menu:main")
disc.add_menu("main", "menu.png", [
    MenuButton("play", 160, 700, "play.png", action="title:2"),          # 先に注意書き
    MenuButton("ja", 160, 800, "ja.png", action="title:1", audio=2, subtitle=0),
    MenuButton("both", 160, 900, "both.png", action="playlist:both"),
], loop=3, end="playall", seconds=10)
```

メニューの背景には動画も使え、BGM も付けられます。そのようなメニューは最後まで再生するとまた再生し、2 回目からは `loop_point`（秒）から再生します。長さは `seconds` で指定しない限り、動画の長さ、動画が無ければ BGM の長さです。

```python
disc.add_menu("main", "loop.mp4", buttons, music="theme.wav", loop_point=2.0)
```

`still=True` を付けると、そのようなメニューは 1 回だけ再生し、最後の画面で止まってボタンを受け付けたまま、見る人がボタンを押すまで待ちます（プレイアイテムの静止モードが無期限になります。`loop` があるときはメニューの長さだけ止まってから次へ進み、回数が済めば `end` へ移ります。`disc.json` では `"still": true`）。静止するメニューにはループ位置はありません。画像だけのメニューは `still` の有無にかかわらず止まります。

```python
disc.add_menu("main", "intro.mp4", buttons, music="theme.wav", still=True)
```

リターン（戻る）キーの設定はありません。DVD のメニューはこのキーで移るメニューを指定できますが、HDMV にはディスクがこれを設定する仕組みがありません。Blu-ray のタイトルやメニューが使えなくできるリモコンキー（プレイリスト、プレイアイテム、メニューのページの UO マスクテーブル）にリターンは無く、libbluray がプレーヤーから受け取るキー（`keys.h` の `bd_vk_key_e`：数字キー、トップメニュー、ポップアップ、矢印、決定、カラーキー）にもありません。戻るボタンをメニューに置くことはできます（`action="menu:main"`）。

タイトルにはポップアップメニューを付けられます。再生中の映像の上に出るボタンで、リモコンのポップアップメニューキーで開きます。ボタンの画像はメニューと同じく 1920 × 1080 の画面上に置きます。音声や字幕を切り替えるだけのボタンは、押すとメニューを閉じます。

```python
disc.add_popup(a, [
    MenuButton("scenes", 160, 900, "scenes.png", "scenes-on.png", "scenes-off.png",
               action="menu:main"),
    MenuButton("ja", 560, 900, "ja.png", normal="ja-off.png", action="audio:2"),
])
```

その下の層として、`bdmvkit.program` がエンコード済みのクリップ（タイトル、プレイリスト、ボタン入りのメニュークリップ、トランジション）でできたディスクを表し、`bdmvkit.nav.write_program` がそれを書き出します。`nav.Navigation` はメニューのボタンが実行する命令を返すので、IG ストリームを自分で作るツールからも使えます。

```sh
bdmvkit encode feature.mov feature.m2ts --chapters 0,300,600
bdmvkit build disc.json out
bdmvkit plan sessions.txt --disc bd50 --duration 6:00:00   # bit rates for a day of sessions
bdmvkit contract --json      # machine-readable contract (AI Video Production OS registry)
```

`disc.json` には `Disc.add_title`、`add_playlist`、`add_menu`、`add_popup` が受け取るものを書きます（`python -m bdmvkit -h` を参照）。タイトルには "forced_subtitle" と "angles" も書けます。値は何かを読む前に JSON の型を確かめ、型が違えばその値を名指しした `BdmvError` で止まります（`the disc description: titles[0].chapters[1] must be a number, not a string`）。必要なキーがないときもそのキーを示します（`bdmvkit: 'clip'`）。

学会や企業イベントの記録ディスク（2〜8 時間のセッションを 1 枚に収めるもの）は、計画から始めます。`bdmvkit plan` はチャプター一覧（セッションごとに `H:MM:SS タイトル` の 1 行。YouTube のチャプター一覧や slide-sync-skill の `--chapters-out`）か JSON（`{"sessions": [{"title", "start", "end", "floor"}], "duration"}`）を読み、セッションごとにタイトル（`--mode chapters` なら 1 つのタイトルのチャプター）を割り当て、BD-25 / BD-50 でそれぞれに使える映像ビットレート、画質の下限とそれを上回るかどうか、セッション名からのメニュー項目を出します。

```sh
bdmvkit plan sessions.txt --disc bd50 --duration 6:00:00 --floor 6M > plan.json
```

```python
from bdmvkit import plan_disc
from bdmvkit.plan import read_chapters

plan = plan_disc(read_chapters("sessions.txt", duration=6 * 3600), disc="bd50")
plan["all_above_floor"], plan["titles"][0]["video_bps"], plan["menu"][0]
# (True, 16457005, {'label': '開会のあいさつ', 'action': 'title:1'})
encode_clip("session1.mp4", "session1.m2ts", bitrate=plan["titles"][0]["video_bps"])
```

下限を下回るタイトルは `warnings`（と標準エラー。終了コードは 1）に名前で出し、下限を守るのに何枚要るか、どこで分けるか（`split_at_floor`）も示します。セッションごとに下限を指定でき、それを先に満たしてから残りを他のセッションで分けます。計算のしかたと数値の出典は [docs/PLANNING.md](docs/PLANNING.md) にあります。録画の切り出しとメニュー画像の作成はしません。

ディスクの作りは次のとおりです。

* フレームレートは 23.976（1080p）、25、29.97 です。25 と 29.97 は、規格に合わせて 1080i のストリームにプログレッシブのフレームとして入れます。program は 720p（23.976、50、59.94。25 と 29.97 は倍のレートで入れます）と 2160p にもでき、タイトルは 1080p の 50 と 59.94 にもできます（どちらも前述）。`encode_clip` が作るのは 1080 のクリップです。3840 x 2160 について、Blu-ray Disc Association の公開文書（White Paper Blu-ray Disc Format, General、第 4 版、2015 年、1.4.3）は、プログレッシブで毎秒 60 枚までと書いているだけで、レートの一覧はありません。29.97 と 30 が入るかどうかを書いた公開の規格はなく、ほかの資料は食い違っているので、2160 ラインのディスクには 59.94 で入れます。
* 2160 ラインのディスクの転送レート 63.45 Mbit/s は、72 Mbit/s で読まれるディスクのためのものです。72 Mbit/s は、同じ文書が 50 GB の Ultra HD Blu-ray について挙げるいちばん低い値で、25 GB と 50 GB の BD-RE のいちばん高い値でもあります（White Paper 1.A、第 5 版、2018 年、3.2）。その 9 分の 1 は空けておきます。この割合は bdmvkit が決めたもので、公開の資料にはありません。
* 2160 ラインのディスクは、公開されている情報だけで書いています。libbluray の `bluray.h` と `clpi_data.h` にある値（映像の種類、ダイナミックレンジ、色空間）と、libbluray の公開関数がそれを読む場所です。場所は、bdmvkit が書いたフォルダのビットを変えて `bd_read_clpi`、`bd_get_playlist_info`、`bd_get_disc_info` に尋ねて見つけました。公開された説明がないものは 0 にしています：映像ストリームの `cr_flag` と `hdr_plus_flag`、プレイリストの `sdr_conversion_notification_flag`。クリップの種類、アプリケーションの種類、TS の種類 `HDMV` は、バージョン 0200 と同じです。鍵（`AACS`）、証明書、`BDSVM` は入れません。暗号化していないフォルダです。libbluray では読めて再生できます。据え置きのプレーヤーでは試しておらず、暗号化していないこの種の記録ディスクを再生するかどうかは分かっていません。
* そのまま使うクリップのクリップ情報は、書いてあることをすべて残します。プレイリストには、`bluray.h` の値（`bd_stream_type_e`）でストリームを書きます。映像は MPEG-1、MPEG-2、H.264、HEVC、VC-1、音声は次の項目のものと TrueHD、Dolby Digital Plus、MPEG の音声、字幕は PGS です。クリップ情報は、bdmvkit 自身が書くのと同じ配置として読みます。一部を切り出したクリップ（`cut_clip`）の情報では、ほかのクリップとのつながりを示すもの（`is_ATC_delta`）を 0 にし、クリップマークと拡張データは書きません。
* 音声は AC-3、LPCM、DTS、DTS-HD High Resolution Audio、DTS-HD Master Audio です（48 kHz を超える DTS-HD トラックは、48 kHz のコアの上のものとして記録します）。1 タイトルの音声トラックは規格の上限の 32 本までです（プレーヤーは再生中のトラックを 1〜32 の番号で持ちます）。トラックが多いと（音声が 13 本ほどを超えるとき、または音声数本と字幕 16 本以上のとき）クリップのプログラムマップテーブルが複数のパケットにまたがります。bdmvkit はそれをまとめて読み、ストリームの種類を書き換えます（0.10 は最初のパケットしか読んでいませんでした）。
* 字幕はクリップに多重化した PGS ストリームです。`pgs.write_sup` で画像から作り、`encode_clip(..., sups=[...])` で入れます。`pgs.write_sup(..., forced=True)` は強制字幕のトラックを作ります。各コンポジションオブジェクトに強制表示のフラグ（0x40。ffmpeg の PGS デコーダも同じビットを読み、`forced_subs_only` でそれだけを描きます）が付き、プレーヤーは字幕オフでも表示します。`add_title(..., forced_subtitle=n)` でそのトラックを示すと、既定のトラックが無いとき、タイトルはそのトラックを選び、表示はオフの状態で始まります（PG ストリーム番号を有効にし、表示フラグをオフにした Set Stream）。
* ディスクを入れたときとトップメニューキーを押したときは、最初のメニューを開きます（メニューが無ければタイトル 1 を再生。`Disc(first_play=..., title_key=...)` で指定できます）。
* タイトル、プレイリスト、全再生、メニューがこの順に Blu-ray のタイトルになります。ランダムとシャッフルのプレイリストは、項目ごとのプレイリストファイルを、プレーヤーの乱数命令で選んで再生します。汎用レジスタ 1〜8 には、最後に表示したメニュー、リンクで選ぶボタン、メニューのループ回数、終了時の移動先の上書き、ストリームの選択、ランダム再生の状態を入れます（`nav.py`）。
* メニューはタイトルの後に並ぶインタラクティブなタイトルです。画像を静止画として表示し、ボタンはそのクリップに入れた Interactive Graphics ストリームです。メニューはディスクを書き出すときにエンコードします（ffmpeg）。
* ディスク上のクリップはどれも、アラインドユニット（32 ソースパケット、6144 バイト、3 セクタ。BDA の BD-ROM のホワイトペーパー 2.B の 3.1）のちょうど整数倍の長さです。ffmpeg は最後のパケットのところで書き終えるので、`write_program` がディスク上のコピーの最後のユニットをヌルパケットで埋めます（PID 0x1FFF。US 7,865,062 B2 のとおり）。到着時刻は 1 つ前のパケットから 1 パケット分ずつ後で、クリップ情報のパケット数にも数えます。埋めないと、ユニット単位で読む libbluray は最後のユニットの中身を読みません（0.12 以前）。
* タイトルのテールは、タイトルの（プレイリストと全再生では最後のタイトルの）プレイアイテムの後に続く、独立したプレイアイテムです。チャプターマークはありません。そのクリップの番号は、アングルも含めたほかのすべてのクリップの後です（テールのないディスクのクリップ番号は変わりません）。
* アングルのあるタイトルは 1 つのプレイアイテムで、そのアングルブロックが 2 番目以降の各アングルのクリップを示します。各アングルはそれぞれ独立したクリップで、ほかのすべてのクリップの後に番号を付け（アングルのないディスクのクリップ番号は変わりません）、それぞれにクリップ情報と位置表があります。アングルブロックのフィールドは JP 4228767 B2（Sony）の PlayItem() の表のもので、この表にはプレイアイテム自身のクリップが最初のアングルであることも書かれています。ただしこの表は草案なので、is_multi_angle フラグの位置（ref_to_STC_id の前の 16 ビットのうち 0x0010）と、1 アングル分のエントリが 10 バイトであることは、プレイリストを libbluray で読み戻して確かめました（`playlist.py`）。
* アングルの切り替えには途切れがあり、シームレスではありません。アングルブロックにもそう書きます（`is_seamless_angle_change` は 0）。プレーヤーは、もう一方のアングルのクリップで、そこまで再生した時刻のキーフレームから続けます（libbluray では `bd_select_angle` の後に `bd_seek_time`）。シームレスに切り替えるには、アングルをインターリーブの単位に切ってアングルの順に交互にディスクに並べ、アングルを切り替えてよい位置を位置表に印す必要があります。bdmvkit が拠っている公開の資料（上の特許と US 7,720,355 B2）は考え方は説明していますが、単位の大きさ、印、クリップどうしをどうそろえるかは書いていません。また、単位をディスクのどこに置くかはディスクイメージの問題で、BDMV フォルダの問題ではありません。number_of_angles の次のバイトは全体を 0 にしています。最終的な規格がこれを複数のフラグに分けているかどうかを書いた公開の資料がないためです。

上の各節に書いた検査のほかに、bdmvkit は次のものを断ります（`BdmvError` を出し、何も書きません）。

* ボタンが 255 個を超えるメニューのページ：ボタンはそれぞれ 1 つのボタンオーバーラップグループで、ページはその数を 8 ビットのフィールド `number_of_BOGs` に持ちます（US 8,849,094 B2、図 26）。
* フィールドの幅を超える数：65535 秒を超える静止時間、0 未満か 4294967295 を超えるループ回数、幅か高さが 65535 ピクセルを超える（または幅のない）フレーム、65535 を超える位置に置く字幕の画像、15 を超えるフレームレートの番号、0 未満のボタン番号のずらし。
* 色：`#RRGGBB` でない文字色や縁取りの色（`#RRGGBBAA` は受け付け、不透明度は使いません）、値が 4 つない色や 0〜255 の外の値を持つ色、色が 255 を超える画像。
* 無限大や数でないチャプターの時刻とループの位置。
* チャプターがタイトルの範囲（チャプター 1 から最後まで）にないプレイリストの項目。
* ASCII の 3 文字でない言語（ISO 639-2）。
* メニューのボタンにない既定のボタン。
* プログラムの `video` が "1080"、"720"、"2160" 以外のもの。タイトルの `video` が "1080"、"1080p"、"720" 以外のもの（2160 ラインのディスクでは "2160" 以外のもの）。
* 0 以下の転送レートと、毎秒 6,000,000 バイトを超える転送レート（2160 ラインのディスクでは 32 ビットを超えるもの）。
* 2160 ラインのディスクで、映像が HEVC でないクリップ、BT.709 の HDR10、SDR のメニューと HDR10 のメニューが共用するトランジション。ほかのディスクでの HDR10 と BT.2020。
* 映像の時刻が 33 ビット・90 kHz の時計を一周してしまうクリップ。
* ffmpeg がデコードできない静止メニューの画像（メニューをエンコードする前に 1 フレームだけデコードしてみます。ループさせると ffmpeg がいつまでもデコードを試み続けていました）。
* アングルが 255 を超えるタイトル（number_of_angles は 8 ビットのフィールドです。プレーヤーが守るもっと小さい上限を書いた公開の資料はありません）、映像の始まりと終わりがアングル 1 と違うアングル、タイトルの音声・字幕トラックがないアングルのクリップ、アングルのあるタイトルのポップアップメニュー。
* 音声トラックの数がタイトルと違うテール。
* クリップをそのまま使うタイトルに、それ自身のクリップ、アングル、ポップアップメニュー、次へを押すまで止める画像があるもの。映像のないピース、ボタンのあるピース、同じストリームが 2 度あるピース、種類に合わない PID やクリップにない PID のストリームのあるピース、トラックの数がタイトルと違うピース、時刻がクリップの範囲にないピース。
* そのまま使うクリップのうち、クリップ情報のパケット数と合わないもの、アラインドユニットの切れ目で終わらないもの（`cut_clip` で全体を切り出すとそろいます。0.13 より前の bdmvkit のディスクのクリップがこれに当たります）、途中で時刻が始まり直すもの、位置表が示すところにキーフレームがないもの、ディスクと種類（2160 ラインかどうか）が違うもの。
* 壊れたクリップ情報。スクランブルのかかったクリップ、同期の外れたクリップ、プログラムテーブルのないクリップからの切り出し。
* 途中で切れた字幕トラック、PGS でないもの、ずらすと時刻が 32 ビットを超えるもの。
* ディスクを書き出すフォルダにあるクリップのうち、読む前にこのディスクのほかのクリップが上書きすることになるもの。
* 映像の種類にないレートのメニュー、トランジション、タイトル。
* `disc.json` に書いた、`Program` にしかないもの（前述）。
* JSON の型が違う `disc.json` の値（オブジェクトのところにリスト、数のところに文字列、トラック番号のところに小数のある数、タイトル番号のところに `true` など）。

いくつかのタイトル、メニュー、つなぎの映像が使うクリップは、最後の 1 つ以外ではコピーするので、クリップを移す `write_program` でも移すのは 1 度です。空のタイトル ID もすべてのアクションで使えます（`chapter::2`）。

フォルダからディスクイメージを作るには [udfkit](https://github.com/kajisho5/udfkit)（UDF 2.50）を使ってください：`udfkit bluray out disc.iso --label MY_DISC`。

## テスト

```sh
python -m unittest discover -s tests -t .
```

テストでは、本物のクリップをエンコードしてディスクを書き出し、VLC・mpv・Kodi が Blu-ray の再生に使う **libbluray** で読み戻します。確かめている内容は次のとおりです。

* タイトルとその長さ
* チャプターの位置
* 映像・音声・字幕のストリームと言語（1 タイトルに 32 本の音声トラックも）
* 強制字幕のトラックを持つタイトルが、そのトラックを選び字幕オフの状態で始まること、強制字幕だけを求めると ffmpeg がそれだけを描くこと
* ディスクを入れたところから再生して、タイトルとチャプターを順にたどれること
* メニューのボタンをリモコンのキーで選んで決定し、タイトル・チャプター・プレイリスト・別のメニューへ移ること、シャッフルしたプレイリストが各項目を 1 回ずつ再生すること、ループ回数のあるメニューが自動で次へ進むこと
* 動画と BGM のメニューがループ位置から再生し直すこと、ループ回数のあるメニューがその回数だけ再生して自動で次へ進むこと
* 動画と BGM の静止メニューが 1 回だけ再生して止まり、そのボタンでタイトルへ移ること。`still` を使わないディスクのナビゲーションファイルが 0.8.0 の書いたものとバイト単位で同じであること
* 再生中のタイトルでポップアップメニューキーを押すとポップアップメニューが開き、そのボタンで別のタイトルやチャプターへ移ること
* アングルのあるタイトルのプレイアイテムにアングルブロックがあること、各アングルにアングル 1 と同じストリームのクリップ情報があること、libbluray がアングルの数を読み、各アングルのクリップを再生し、途中でアングルを変えるともう一方のクリップの同じ時刻から続けること、ffprobe がどのアングルのクリップも読み、ffmpeg の Blu-ray の読み込みが各アングルをデコードすること（`tests/test_angles.py`）
* どの長さのクリップも、元の中身を変えずにアラインドユニットの切れ目で終わること、libbluray がタイトルとテールを最後のパケットまで読むこと、テールを再生するところとしないところ（`tests/test_tail.py`）
* 1080p 59.94 のタイトルが、自分の転送レートとともにそう書かれ、順番に再生されること（`tests/test_1080p.py`）
* 2160 ラインのディスクのバージョンが 0300 で、HEVC、それぞれのフレームレート、ダイナミックレンジ、色空間を libbluray がそのとおりに読むこと（`tests/test_uhd_layout.py`。プレイリストのレンジには libbluray 1.5 以上が必要で、`BDMVKIT_LIBBLURAY=/path/to/libbluray.so` で選べます）。メニューが描かれ、そこからタイトルへ進んで戻れること（`tests/test_uhd_menu_plays.py`）
* どれも使わないディスクが、0.13.0 が書いたものとバイト単位で同じこと（`tests/test_uhd_old_bytes.py`）
* そのまま使ったクリップとそのクリップ情報が、ディスクの上でも同じバイトであること、libbluray が選んだストリームを示し、ピースを順に再生すること、メニューのボタンからその途中へ移れること（`tests/test_ready_clip.py`）
* オープン GOP の MPEG-2 のクリップと、字幕のある H.264 のクリップから切り出した部分の映像と音声が、元と同じであること（`tests/test_cut_clip.py`）。クリップから取り出してずらした字幕トラックが、入れたものと同じであること（`tests/test_pgs.py`）
* あらゆる種類のアクション・タイトル・プレイリスト・メニューが、どの命令になるか
* 正しくない入力が、何が悪いかを書いた `BdmvError` で止まること（`tests/test_errors.py`）

ファイルのうち内容が決まっているバイトも確かめています。

## Rust 実装

`rust/` には、bdmvkit を Rust で書いたもう一つの実装があります（標準ライブラリだけで、ほかのクレートは使いません）。bdmvkit 自身の Python のソースから移したもので、oncemore の Rust 移行計画のフェーズ 3 にあたります。すべてのコマンドと、それが呼ぶライブラリ関数のすべてのオプションを移してあり、バイト単位で確かめてあります。

移したもの：クリップの読み戻し（`bdmvkit.m2ts`。クリップ情報とチャプターマークのもとになるキーフレームと映像の範囲を読む `scan_m2ts`、プログラムマップテーブルのストリームを読む `stream_pids`、ストリームの種類を少しずつ読みながらその場で書き換えてセクションの CRC を作り直す `set_stream_types`）、プログラムからディスクのナビゲーションを書く部分（`bdmvkit.nav.write_program` と、それが使うもの：タイトル、プレイリスト、メニューとその検査の `bdmvkit.program`、EP マップを含むクリップ情報と、それを読み戻す `read_clpi` の `bdmvkit.clip`、クリップの一部を切り出す `bdmvkit.cut`、チャプターマーク、ストリーム表、アングルブロックを含むプレイリストの `bdmvkit.playlist`、ナビゲーション命令と `index.bdmv`・`MovieObject.bdmv` の `bdmvkit.hdmv`、`bdmvkit.uops` と `bdmvkit.formats`）、PGS 字幕（`bdmvkit.pgs`。`timeline`、`indexed`、`palette`、`picture_palette`、`rle`、`write_sup`、`shift` と、トラックを読み戻す `forced_flags`、`decode`、`unrle`）、メニューの Interactive Graphics ストリーム（`bdmvkit.igs`。`quantize` と `auto_nav` を含む `ig_stream`）、セッションを集めたディスクのビットレート計画（`bdmvkit.plan`、`plan` コマンド）、エンコードとディスクの組み立て（`bdmvkit.encode` と `bdmvkit.disc`、`encode`・`build` コマンド。ffmpeg と ffprobe のコマンドラインも呼ぶ順番も同じで、メニューとポップアップメニューのクリップと BDMV フォルダーを作ります）。複数の音声トラック、LPCM やそのままコピーする音声、字幕ストリーム、平均ビットレートを使う `encode.encode_clip` と、強制字幕トラックと `move` を使う `Disc` も含みます。Python のコードが出す拒否とエラーもすべて同じです。

Rust のコマンド `bdmvkit` は、`encode`、`build`、`plan`、`contract [--json]`、`--version` を Python のコマンドと同じように受け付けます。移した部分には専用のコマンドがあり、`tests/parity_cli.py` が bdmvkit 自身の関数を呼んで同じものを Python で用意しています：`scan CLIP.m2ts [--video-pid N]`、`pids CLIP.m2ts`、`retype CLIP.m2ts PID TYPE [PID TYPE ...] [--chunk BYTES]`、`program SPEC.json OUT [--move]`（JSON で書いたプログラム。クリップは `OUT/BDMV` にコピーするか移します）、`sup SPEC.json OUT`（RGBA のフレームかインデックスの画像のキューから字幕トラックを作る）、`readsup FILE.sup`（トラックを読み戻す）、`ig SPEC.json OUT`（RGBA の画像からメニューのボタンを作る）、`readclpi FILE.clpi`、`cutclip CLIP.m2ts FILE.clpi FIRST END OUT.m2ts`、`shiftsup FILE.sup BY OUT.sup`、`encodeclip SPEC.json`（すべてのオプションを使える `encode.encode_clip`）、`disc DISC.json OUT [--move] [--fast]`（`build` と同じ。`--move` でクリップを移します）。`tests/test_rust_parity.py` は両方を同じ入力で 1622 通りのコマンドラインについて動かし（1 バイトずつ組み立てたクリップと、その壊れたもの、bdmvkit が ffmpeg でエンコードしたクリップ：1080p と 1080i、AC-3・LPCM・DTS、32 本の音声トラック、字幕、メニューとポップアップメニュー。プログラムは、タイトル、チャプター、順番どおり・ランダム・シャッフルのプレイリスト、静止したメニューと動くメニュー、ポップアップメニュー、つなぎの映像、アングルのあるタイトル、終わりに続くクリップ、59.94 の 1080p と自分の転送レートのタイトル、2160 ラインのディスク、アラインドユニット 1 つぶんまでのあらゆる長さのクリップ、検査が出す拒否のすべて。クリップをそのまま使うタイトル、クリップの一部の切り出し、途中で切れたり 1 バイトずつ変わったりしたクリップ情報、時刻をずらした字幕トラック。字幕は、間の詰まったキュー、強制表示、空のもの、途中で切れたもの、色の多いもの、色の書き方が正しくないもの。あらゆる種類のセグメントで切れたり壊れたりしたトラックと、ffmpeg がクリップから取り出したトラック。矢印の行き先のあるボタンとないボタン、色の多いボタンのメニューと、その拒否。ffmpeg が描いた画像。テキストと JSON のチャプターリストを、`plan` が読むあらゆる形と誤りについて、オプションとともに。`encode` と `build` は、呼ばれるたびに引数をファイルに書き残す ffmpeg と ffprobe のラッパーを通して動かし、そのファイルもほかのファイルと同じように比べます：音声のあるソースとないソースをすべてのフレームレートで、複数の音声トラック、LPCM、そのままコピーする音声、字幕ストリーム、平均ビットレート（平均ビットレートの x264 は毎回同じ出力にならないので、そこではクリップを引数で比べます）、タイトル、プレイリスト、静止したメニュー・動くメニュー・音楽つきのメニュー、ポップアップメニュー、強制字幕、アングル、移したクリップのディスク、ディスクの記述の JSON の型の誤りのすべてを、その拒否と ffmpeg のエラーとともに）、書いたり書き換えたりしたすべてのファイル、標準出力、エラーメッセージが同じバイトになることを確かめます。

```sh
cargo build --release --manifest-path rust/Cargo.toml   # rust/target/release/bdmvkit
cargo test --manifest-path rust/Cargo.toml
python rust/tools/bench.py --minutes 3                  # 1 本のクリップで Python と Rust の時間を測る
```

`rust/tools/bench.py` で測った値（5 回の中央値。Linux x86_64、4 CPU、Intel Xeon @ 2.10GHz、Python 3.13）：

| コマンド | 入力 | Python | Rust |
|---|---|---|---|
| `scan` | 20 Mbit/s で 3 分の 1080p クリップ（456 MiB） | 0.45 秒 | 0.12 秒 |
| `retype` | 同じクリップのコピーを書き換える | 0.72 秒 | 0.16 秒 |
| `program` | その 1 タイトル。1 分ごとにチャプター | 0.40 秒 | 0.11 秒 |
| `sup` | HD のテキストフレームのキュー 120 個（ffmpeg の drawtext） | 11.84 秒 | 0.95 秒 |
| `ig` | 400 x 100 のボタン 8 個。3 つの状態とも色が多い | 1.35 秒 | 0.11 秒 |
| `plan` | BD-25 に 1000 個のセッション。下限を下回る | 0.11 秒 | 0.01 秒 |
| `encode` | 30 秒の 1080p のソース。`--fast` | 5.58 秒 | 5.42 秒 |
| `build` | 3 分のクリップを 1 タイトルに、4 個のボタンのメニュー。`--fast` | 1.89 秒 | 1.53 秒 |

Python のコードは PES パケットの始まりのパケットしか見ないので、クリップではどちらも時間の多くはファイルの読み込みにかかっています。画像では Python のコードは 1 画素ずつ処理します。計画では Python の時間はほとんどが起動にかかります。`encode` と `build` の時間はほとんどが ffmpeg のもので、どちらも同じです。

PyPI で公開しているのも oncemore が使っているのも、引き続き Python のパッケージです。Rust のクレートは公開していません。

## 支援する

bdmvkit は無料で、これからも無料です。役に立ったら [GitHub Sponsors](https://github.com/sponsors/kajisho5)（このリポジトリ上部の **Sponsor** ボタン）から開発を支援できます。不具合の報告も同じくらい助かります：[Issues](https://github.com/kajisho5/bdmvkit/issues)。

ロゴ・色・文章の決まりは [docs/DESIGN.md](docs/DESIGN.md)（英語）にあります。

## ライセンス

GNU Lesser General Public License バージョン 3 以降（[COPYING.LESSER](COPYING.LESSER) と [COPYING](COPYING) を参照）。bdmvkit はどのライセンスのプログラムからも使えますが、bdmvkit 自体を変更した部分は LGPL のままです。
