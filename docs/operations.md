# 運用

日次の取り込みは、非公開の開発リポジトリの GitHub Actions が、国内に置いた self-hosted runner（ラベル `seido`）で動かしています。自治体のサイトには、海外の IP から繋がらないものがあるためです。巡回と取り出しは自宅 PC の runner 1 台で動くので、同時には動かず、後ろに並びます。Mac でも取り出しを回せますが、2026-12-07 から止めています（下の「Mac の取り出しを止めている」）。

## ワークフロー

| ワークフロー | 起動 | すること |
|---|---|---|
| `update.yml` | 毎日 03:23 JST（`scripts/kick.sh update`）。GitHub の定期実行は予備 | 取込中の取得元を巡回し、変化があれば取得元ごとにコミットする。48 の取得元を並べて取る（同じホストへは 1 秒以上あけて 1 本ずつ）。制度の情報の取り出しはしない |
| `fill.yml` | 1 日 5 回（`scripts/kick.sh fill` と GitHub の定期実行）。1 回は最長 150 分なので、深夜の回は 00 時台に起動し、03:23 の巡回と重ねない。01:00〜03:29 に始まった回（遅れて始まった定期実行）は何もしない | 巡回で新しく取ったページや本文が変わったページから、制度の情報を取り出す。待ちが尽きたら、取り出し済みで金額の抜けたページに聞き直す（#228）。GPU が空いているときだけ進める。巡回はしない |
| `fill-mac.yml` | 1 日 2 回（21:47・03:47 JST、Mac 自身の `scripts/kick.sh fill-mac`）。GitHub の定期実行は使わない | fill と同じ取り出しを Mac で回す。待ちの取得元を後ろから回し、前から回す自宅 PC と重ならないようにする。**2026-12-07 から止めている** |
| `mirror.yml` | `main` が更新されたとき | 公開用のリポジトリへ `main` を同期する |
| `ci.yml` | PR | lint、テスト、対応表の検証、生成物（`COVERAGE.md`・`index.csv`）が最新かの確認 |

self-hosted runner を使えるのは、`schedule` と `workflow_dispatch` で起動するワークフローだけです（`tests/test_workflows.py` が確かめます）。

## 決まった時刻に起動する

GitHub の定期実行（`schedule`）は、数時間遅れたり飛ばされたりします。2026-11-26 と 11-27 の巡回は、03:00 の予定が 10 時過ぎに始まりました。そこで、runner とは別の端末から `scripts/kick.sh` で `workflow_dispatch` を起動します。

- `kick.sh update`: 12 時間以内に巡回が始まっていなければ起動する
- `kick.sh fill`: fill か update が待ち・実行中なら何もしない。GPU が空いているかは fill 自身が見る
- `kick.sh fill-mac`: Mac 自身から呼び、`mac_runner.sh` でコンテナに runner を立ててから起動する。21〜5 時台でなければ、または fill-mac が待ち・実行中なら何もしない。眠っていた Mac が朝に目覚めて launchd の起動がずれ込んでも、Mac を使う時間に取り出しを回さないため

`fill-mac.yml` は GitHub の定期実行を使いません。2026-11-29 は 21:47 の回が起動されず、03:47 の回は 05:57 に始まって 08:09 まで Mac を使いました。

GitHub の定期実行は、起動されなかった日の予備として残しています。`update.yml` は、予備の実行が始まったときに 12 時間以内の巡回（update ジョブが実際に動いたもの。予備の実行が見送った回や取り消した回は数えない）があれば何もしません（`scripts/ran_recently.py`）。12 時間は、予備の定期実行の遅れ（実測で 7 時間前後）より長く、1 日より十分短い長さです。

macOS の launchd で起動する例です（`gh` が認証済みであること）。

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>seido.update-kick</string>
  <key>ProgramArguments</key>
  <array><string>/path/to/kick.sh</string><string>update</string></array>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>3</integer><key>Minute</key><integer>23</integer></dict>
  <key>StandardOutPath</key><string>/path/to/seido-kick.log</string>
  <key>StandardErrorPath</key><string>/path/to/seido-kick.log</string>
</dict>
</plist>
```

端末が眠っていた時刻の起動は、launchd が目覚めたときに行います。

## 巡回の runner に要るもの

- 画面: Imperva（Incapsula）の関門は画面ありの Chromium でないと通らない（#238）。`update.yml` は `xvfb-run` で Xvfb の仮想の画面を用意して使う（runner に `xvfb` パッケージが要る）。WSLg の画面（`DISPLAY=:0`）ではウィンドウが自宅 PC のデスクトップに出るので使わない。Cookie をもらったらブラウザを閉じる
- Chromium: `update.yml` が `uv run playwright install chromium` で入れる（約 700MB、`~/.cache/ms-playwright`）

## Mac の取り出しを止めている

2026-12-07 から、Mac の launchd から `kick.sh fill-mac` を外しています。Ollama と Docker を同時に動かすと Mac のメモリが足りず、スワップが続いて Mac を普段使いできなかったためです。取り出しは自宅 PC の fill だけで回します。PC の GPU は Kaggle を優先するので、取り出しはそのぶん遅れます。

`fill-mac.yml` と `scripts/mac_runner.sh` は残しています。戻すときは、launchd に `kick.sh fill-mac` を登録し直します。

## GPU

制度の情報の取り出しには、runner 機の GPU でローカル LLM を動かします。GPU はほかのジョブ（Kaggle）と共有していて、そちらを優先します。

- update は GPU を使わない。取り出しは fill に任せる（2026-11-28 の巡回は、新しい取得元の初回の取り出しに時間を使い、約 4,000 件のうち 464 件しか回れなかった）
- Mac の取り出し（fill-mac）は Mac の GPU を使う。Ollama は Homebrew で入れ、モデル（`qwen3:8b-q4_K_M`）を先に pull しておく
- Mac の runner はコンテナの中で動く。コンテナには Mac のファイルも gh の認証も渡さず、runner の登録は 1 ジョブ限り（JIT）。Ollama だけは GPU を使うため `mac_runner.sh` が Mac の 127.0.0.1:11435 で起動する。runner のコンテナは関所のコンテナ（`scripts/mac-runner/gate/`）とネットワークを共有し、LAN・Mac・リンクローカルへは繋がらない。Ollama へは関所の中継が `/api/chat` と `/api/version` だけを通す。Docker が止まっていれば起動し、終わったら止める
- Mac に置くもの: Docker、Ollama、`kick.sh` と `mac_runner.sh` と `mac-runner/` を同じディレクトリに置き、launchd から `kick.sh fill-mac` を呼ぶ
- fill はロックを待たない。取れたら 10 分ごとに手放し、その間にほかのジョブが取っていればそこでやめる

## main のコードの確かめ

update・fill・mirror は、動かす前に「データ（`raw/`・`seido/`）以外のファイルが、直近にマージした PR のどれかと同じ」ことを確かめ、違えば止まります。ジョブは main に push できるトークンを持つので、ジョブの中でコードを取られて書き換えたコードを積まれても、自宅 PC で動かしたり公開用のリポジトリへ送ったりしないためです（#204）。検査はジョブのトークンでは書き換えられないワークフローのファイルに直接書いてあります。形式の版のタグも、main にあるコミットのものだけを送ります。

## push がぶつかったとき

巡回と取り出しは自宅 PC と Mac から別々に main へ push するので、同じページを両方が書き換えることがあります。push の前に `seido sync` で main に載せ直し、ぶつかったデータ（`seido/`・`raw/`）は機械で解きます。コードや対応表がぶつかったときは解かずに失敗します。

- fill（`--prefer upstream`）: 先に push された方を残す。同じ本文からの取り出しなので、どちらでもよい
- update（`--prefer mine`）: 巡回の方を残す。新しい本文の観測が正で、取り出しはあとの fill がやり直す
- fill は 5 分ごとに取り込んで push し（`--sync-every 300`）、ほかの機械が先に取り出した取得元を飛ばす。2026-11-29 には、自宅 PC の fill が Mac と同じページを取り出して push でぶつかり、1,376 ページの取り出しを捨てていた（#142）

push が 3 回とも失敗したときや、ジョブが上限時間で止まったときは、main に入っていないコミットを `rescue/<ワークフロー>-<run_id>` のブランチに退避し、Issue で知らせます（`scripts/rescue_commits.py`）。そのブランチを取り出して `seido sync` を流せば main に載ります。

## 失敗したとき

- 取得元ごとに独立して取り込みます。1 つの取得元が失敗しても、ほかの取得元のコミットは積みます。失敗した取得元は、その回は 1 件も書き換えません。
- 制度ページが前回より大きく減ったとき（0 件になった、または 6 件以上あったものが半分未満になった）も失敗として扱い、書き換えません。サイトの作り替えで一覧が空になると、その取得元の制度がまとめて削除されて見えるためです。ページ数が同じでも、本文がほとんど無くなって（保守中の案内に変わったなど）制度ファイルが同じ基準で減るときも止めます。意図した減少なら `seido update <source_id> --allow-drop <source_id>`（update.yml では `allow_drop` の入力）で書き込みます。
- 制度ページそのものを登録した行（`html-page`・`pdf`）のページが 404・410 を返したときは、見つからなかった日を `raw/<source_id>/gone.json` に残し、失敗として知らせます。見つからなかった日が 3 日になったら（暦の日数ではなく、巡回して 404・410 を見た日を数えます）制度が終わったとみなし、その制度のファイルを削除するコミットを作ります。そのあとは失敗として知らせません。ページが戻れば取り込み直し、`gone.json` を消します。URL が変わっただけなら、その前に `registry/sources.csv` の `url` を直します。一覧ページ（`html`）の 404 は URL の変更とみなし、削除しません
- 失敗した取得元があると、ジョブは exit 2 で失敗になり、ラベル「巡回の失敗」の Issue に取得元と理由が載ります（`scripts/report_failures.py`）。開いた Issue があればコメントを足し、無ければ立てます。直したら Issue を閉じてください。
- サイトの作り替えで一覧の URL が変わったときは、`registry/sources.csv` の `url` を直します。
