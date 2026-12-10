# GoPro実機動画の互換性

QuickCut 1.4.0で、GoPro公式のH.264サンプル10本と、dkameraが公開する未編集のHEVC動画10本を検証しました。20本すべてで、ファイルを開き、プレビューを操作し、指定した区間を「共有用・最大720p」で書き出せました。

資料やスライドに使う場合は、QuickCutで元のMP4を開き、初期設定のまま「書き出す」を選ぶと、最大1080p・30fpsのH.264 MP4になります。小さくしたいときは「圧縮」で「共有用・最大720p」を選べます。

## HEVCの実機動画

映像トラックを実測した値です。番号は各レビューのダウンロードファイル名に対応します。

| 機種 | ファイル | 元の画素数 | 元のfps | ビット深度 | 共有用の出力 |
| --- | --- | ---: | ---: | ---: | ---: |
| HERO10 Black | video02.MP4 | 5120×3840 | 29.97 | 8 | 960×720 |
| HERO10 Black | video12.MP4 | 3840×2160 | 59.94 | 8 | 1280×720 |
| HERO11 Black | video03.MP4 | 5312×4648（8:7） | 29.97 | 8 | 822×720 |
| HERO11 Black | video06.MP4 | 5312×2988 | 59.94 | 10 | 1280×720 |
| HERO12 Black | video03.MP4 | 5312×2988 | 59.94 | 10 | 1280×720 |
| HERO12 Black | video04.MP4 | 3840×2160 | 119.88 | 8 | 1280×720 |
| HERO12 Black | video05.MP4 | 2704×1520 | 239.76 | 8 | 1280×720 |
| HERO12 Black | video11.MP4 | 3840×2160 | 59.94 | 8 | 1280×720 |
| HERO13 Black | video06.MP4 | 1280×720 | 400.00 | 8 | 1280×720 |
| HERO13 Black | video12.MP4 | 3840×2160 | 29.97 | 10 | 1280×720 |

元動画の配布ページ（各ページの「Unbearbeitete Beispielaufnahmen」）　[HERO10](https://www.dkamera.de/news/die-gopro-hero10-black-actionkamera-im-test-teil-3/) · [HERO11](https://www.dkamera.de/news/die-gopro-hero11-black-actionkamera-im-test-teil-3/) · [HERO12](https://www.dkamera.de/news/die-gopro-hero12-black-actionkamera-im-test-teil-3/) · [HERO13](https://www.dkamera.de/news/die-gopro-hero13-black-actionkamera-im-test-teil-3/)

## GoPro公式のH.264サンプル

| 機種・設定 | ファイル | 元の画素数 |
| --- | --- | --- |
| HERO5 Black、HERO5 Black＋Karma | hero5.mp4、karma.mp4 | 854×480 |
| HERO6 Black | hero6.mp4、hero6a.mp4、hero6+ble.mp4 | 848×480 |
| HERO7 Black、HERO8 Black | hero7.mp4、hero8.mp4 | 848×480 |
| Fusion | Fusion.mp4 | 736×720 |
| MAX | max-heromode.mp4、max-360mode.mp4 | 848×480、1408×704 |

Fusion・MAXは配布されたMP4の画面をそのまま編集しました。専用の .360 ファイルの展開、スティッチ、視点変更は検証対象外です。[GoPro公式のサンプル一覧](https://github.com/gopro/gpmf-parser/tree/40a3826be167b7683a1500d68ef8faad560e7148/samples)

## 検証方法と結果

1. Linux上のQuickCutの編集画面で各動画を開き、先頭画像、中間と末尾への移動、無音プレビューの再生と一時停止を確認しました。ffprobeがない場合の映像形式・解像度の読み取りも確認しました。
2. 中央付近を約3秒切り出し、共有用プリセットで書き出しました。20本とも映像はH.264 Main・8ビット・4:2:0・最大30fps、音声はAAC-LC・48kHz・ステレオでした。出力トラックは映像と音声の2本で、MP4の再生開始に必要な管理情報は映像データより前にありました。指定区間と実際の長さの差は最大0.037秒未満でした。
3. HERO11 Blackの5.3K・59.94fps・10ビットの素材1本は、初期設定で全編も変換しました。約10.21秒・155.1 MBが、1920×1080・30fpsの約10.20秒・11.9 MBになりました。容量はこの素材で約92.3%減りました（1 MB = 1,000,000バイト）。
4. 切り出し20本と全編1本の全21出力について、FFmpegとGStreamer（OpenH264・FAAD）の双方で、映像と音声を先頭から末尾までエラーなく復号できました。HDR・Logの色再現や個々のプレーヤー上での見え方は評価していません。

Windows・macOSでも、公式のHERO8とMAXの2本を使い、編集画面での読み込み、プレビュー、トリミング、H.264/AAC出力、出力の全編復号を確認しました。[Windows・macOSの実行結果](https://github.com/hirasunaryou/QuickCutForMovieFile/actions/runs/48454396749)

## 別の撮影ファイルで再確認する

デスクトップ画面のある環境で、依存パッケージをインストールした後、リポジトリのルートから次のように実行します。複数のMP4を並べて指定できます。検証用の出力は一時フォルダに保存し、終了時に削除します。

```shell
python tools/check_gopro_samples.py "sample.mp4" "sample2.mp4"
```
