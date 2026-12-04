# 貢献のしかた

## 報告と提案

[Issue](https://github.com/muroshima/seido-data/issues/new/choose) で受け付けます。種類ごとにテンプレートがあります。

- **取り出した内容の誤り**: 制度ファイルのパスと、どこが違うか（取得元のページの記載）を書いてください。LLM で取り出した項目の誤りは、取り出し方を直して作り直します。ファイルを手で直すことはしません。
- **取得元の追加**: 団体名、制度の一覧ページの URL、そのサイトの利用規約（著作権・リンクのページ）の URL を書いてください。[registry/README.md](registry/README.md) の列で整理して [registry/sources.csv](registry/sources.csv) に足します。
- **掲載の停止・訂正**: 取得元のサイトを運営する団体などからの依頼です。README の「掲載の停止・訂正」を見てください。
- **取得元の利用規約の誤り**: `registry/sources.csv` の `license` と `publish` が実際の規約と違うときに教えてください。

## Pull Request

コードと対応表の変更は PR でも受け付けます。ただし、このリポジトリは非公開の開発リポジトリから同期しているので、PR はこちらで開発リポジトリに取り込んでから反映し、PR は閉じます。`seido/` と `raw/` は取り込みが書き換えるので、手で直す PR は受け付けません。

このリポジトリでは GitHub Actions を動かしません。テストは開発リポジトリに取り込んだあとで動きます。

## 手元で動かす

```sh
uv sync
uv run ruff check . && uv run ruff format --check .
uv run seido registry check
uv run pytest
```

対応表を変えたら `uv run seido registry coverage` で `registry/COVERAGE.md` と `registry/coverage/` を、制度ファイルを変えたら `uv run seido index` で `seido/<都道府県>/index.csv` を作り直してください。CI がこの 2 つが最新かを確かめます。

## 取得元を 1 件足す（通しの手順）

自治体の制度の一覧ページを 1 件足すまでの流れです。対応表の列の意味は [registry/README.md](registry/README.md) にあります。

1. **候補を探す。** 団体の公式サイトから一覧ページの候補を拾います。URL がわかっているなら、`candidates.csv` に `registry/sources.csv` と同じ列で 1 行書いても構いません。
   ```sh
   uv run seido discover --pref 13 --out candidates.csv
   ```
2. **利用規約を確かめる。** サイトの著作権・リンクのページを読み、`license` に書きます。CC BY や公共データ利用規約なら `publish` を `本文` にできます。それ以外や確かめられないときは `license` を `不明`、`publish` を `事実` のままにします（本文は置かず、題名・URL・ハッシュと取り出した項目だけを公開します）。
3. **試し取りする。** 対応表は変えずに、取れるページ数と制度らしい題名の割合を見ます。`OK` か、題名を見て問題ない `CHECK` なら次へ進みます。
   ```sh
   uv run seido trial --add candidates.csv
   uv run seido trial --add candidates.csv --apply   # sources.csv に反映する
   ```
4. **対応表を検証する。**
   ```sh
   uv run seido registry check
   uv run seido registry coverage   # registry/COVERAGE.md と registry/coverage/ を作り直す
   ```
5. **取り込んで中身を見る。** `seido/` に出た制度ファイルの題名と本文を開いて確かめます。`--extract` を付けなければ LLM（制度の情報の取り出し）は動きません。手元では付けなくて構いません。取り出しは日次の処理が埋めます。
   ```sh
   uv run seido update <source_id>
   uv run seido index
   ```
6. **PR を出す。** `registry/` の変更だけを含めてください。`seido/` と `raw/` は日次の取り込みが書き換えるので、PR には入れません（手元で作ったものは `git checkout -- seido raw` と `git clean -fd seido raw` で戻せます）。

## コードの地図

| ファイル | 役割 |
|---|---|
| `builder/cli.py` | `seido` コマンド。`update` が取得元を並べて取り、急な減少や 404 を判定して書き出し、取得元ごとにコミットする |
| `builder/sources/` | 取得元の形式ごとの取り込み。`webindex.py` は Web の一覧ページ、`ods.py` は自治体標準オープンデータの CSV。どれも `fetch(row) -> Fetched` を持つ |
| `builder/webpage.py` | HTML の取得と、本文領域・題名・リンクの取り出し |
| `builder/http.py` | 取得の共通処理（同じホストへの間隔、再試行、宛先の制限、大きさの上限） |
| `builder/extract.py` | ローカル LLM（Ollama）で制度の情報を取り出す。原文の書き写しにならないよう確かめる |
| `builder/backlog.py` | `fill`。巡回はせず、取り出しの済んでいないページだけを LLM に回す |
| `builder/store.py` | `raw/` と `seido/` の書き出し、一覧（`index.csv`）と削除の記録（`removed.csv`） |
| `builder/model.py` | 制度ファイルの形（frontmatter と節）と、公開してよい範囲の検査 |
| `builder/registry.py` | 対応表（`registry/`）の読み込みと検証 |
| `builder/gitsync.py` | `sync`。ほかの機械の push とぶつかったデータを解いて載せ直す |
| `builder/trial.py`・`discover.py` | 取得元の候補探しと試し取り |
