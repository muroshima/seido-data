# seido

[![ci](https://github.com/muroshima/seido-data/actions/workflows/ci.yml/badge.svg)](https://github.com/muroshima/seido-data/actions/workflows/ci.yml)
[![data: CC BY 4.0](https://img.shields.io/badge/data-CC%20BY%204.0-lightgrey.svg)](https://creativecommons.org/licenses/by/4.0/deed.ja)
[![code: MIT](https://img.shields.io/badge/code-MIT-blue.svg)](LICENSE)

日本の支援制度（給付・助成・補助金・減免・貸付・現物支給）を、git の履歴として残すデータです。1 コミットは「1 つの取得元を 1 日見に行って見つかった変化」で、コミット日は観測日です。

![取り込んでいる市区町村（赤）](registry/coverage-map.svg)

赤が取り込んでいる市区町村です。詳しくは [registry/COVERAGE.md](registry/COVERAGE.md)。

```sh
git clone --filter=blob:none https://github.com/muroshima/seido-data
cd seido-data
git log --format='%ad %s' --date=short -- seido/13/132098   # 町田市の制度に起きた変化
git log -p -- seido/13/132098/machida-shogai-teate/20211116-tokuji-67bb17b1.md   # 1 制度の差分
```

自治体の制度ページは上書きで更新され、古い版は残りません。去年の所得制限がいくらだったか、いつ対象年齢が変わったかは、多くの場合あとから確かめられません。ここでは取得元を毎日見に行き、変化があればコミットします。

English summary is [below](#english).

## 収録範囲

2026-12-02 時点。

| | |
|---|---|
| 制度 | 52,800 件（47 都道府県内の、都道府県 37 と市区町村 1,291） |
| 取得元 | 4,695 件が取込中（[registry/sources.csv](registry/sources.csv)）。1,741 市区町村のうち 1,324 に取込中・取込予定の取得元がある |
| 観測の開始 | 2026-11-13（東京都の子育て支援制度レジストリだけは、更新が止まった 2025-08-20 の 1 コミット） |
| 国の府省庁 | まだ無い。脱炭素の補助事業などを調べている |

52,800 件のうち 6,205 件は、東京都の「子育て支援制度レジストリ」（0〜6 歳、CC BY）です。このデータは 2025-08-20 で更新が止まっているので、履歴は増えません。毎日変化を追っているのは、残りの約 46,600 件（自治体の標準オープンデータと、市区町村のサイトの制度ページ）です。

どの団体がどの取得元で取れているかは [registry/COVERAGE.md](registry/COVERAGE.md)（都道府県ごとの表へのリンク付き）にあります。東京から始め、関東、関西と広げ、2026-11-28 に全地方の取得元を足しました。北海道・東北、中部、中国・四国、九州・沖縄の取得元は足したばかりで、制度は巡回が回るにつれて増えます。

## 使い方

### 一覧から探す

`seido/<都道府県コード2桁>/index.csv` は、その都道府県の制度 1 件 1 行の一覧です（例: 東京都は [seido/13/index.csv](seido/13/index.csv)）。列は [docs/schema.md](docs/schema.md#indexcsv) にあります。2026-11-28 までは全国で 1 つの `seido/index.csv` でした。

```sh
curl -sL https://raw.githubusercontent.com/muroshima/seido-data/main/seido/13/index.csv -o index.csv
```

```python
import pandas as pd

df = pd.read_csv("index.csv", dtype={"lg_code": str})
df[(df.lg_name == "八王子市") & (df.support == "金銭")][["title", "url"]]
```

### 変化を追う

```sh
# この 1 週間に変わった制度（取得元ごと）
git log --since=2026-11-14 --format='%ad %s' --date=short -- seido

# 特定の取得元のコミットだけ
git log --format='%ad %s' --date=short --grep='^Source: hachioji-shogai-teate$'

# ある日の時点の 1 制度
git show "$(git rev-list -1 --before=2026-11-19T00:00:00+09:00 main)":seido/13/132098/machida-shogai-teate/20211116-tokuji-67bb17b1.md
```

一覧は 2026-11-21 から置いています（2026-11-28 までは `seido/index.csv`）。それより前の時点の一覧は、その時点の `seido/` を読んで作ってください（`git checkout <コミット> && uv run seido index`）。

`--filter=blob:none` で clone すると、最初は履歴だけを取り、ファイルの中身は必要になったときに取ります。全部取ると約 130 MB です（2026-12-02）。

## ファイルの構成

```
seido/<都道府県コード2桁>/index.csv                      その都道府県の制度の一覧
seido/<都道府県コード2桁>/removed.csv                    削除した制度と理由
seido/observations.csv                                 取得元ごとの最後に見に行った日と結果
seido/<都道府県コード2桁>/<団体コード6桁>/<source_id>/<ID>.md   制度 1 件
seido/gov/<法人番号13桁>/<source_id>/<ID>.md                  国の機関の制度 1 件（一覧は seido/gov/index.csv）
raw/<source_id>/<団体コード6桁>/<ID>.json                     取得元のレコード
registry/                                              団体と取得元の対応表
```

- `seido/` は読むためのファイルです。YAML frontmatter（制度名・団体・出典・ライセンスなど）と、概要・対象者・支援内容・利用方法・問い合わせなどの節からなります。
- `raw/` は取得元のレコードを加工せずに置いたものです。`seido/` は `raw/` から作り直せます。
- `<ID>` は取得元の ID 列があればそれ、無ければ制度ページの URL か制度名から作ります。
- 項目ごとの定義は [docs/schema.md](docs/schema.md) にあります。

## コミット

```
machida-shogai-teate: 10件更新（2026-11-20 観測）

Source: machida-shogai-teate
Source-Url: https://www.city.machida.tokyo.jp/iryo/syougai_hukushi/teatenenkin/index.html
Observed: 2026-11-20
Builder-Version: 0.1.0
```

- コミット日（author と committer）は観測日の 00:00 JST です。施行日ではありません。
- trailer は `git log --format='%(trailers:key=Source,valueonly)'` で取り出せます。
- 一覧（`seido/<都道府県>/index.csv`）は、制度ファイルと同じコミットで更新します。どのコミットを取り出しても、一覧と制度ファイルが一致します。
- 取得元から消えた制度は、そのコミットでファイルが削除されます。
- 制度の情報（対象者・支援内容など）は、巡回のあとに別のコミット（trailer が `Observed` ではなく `Extracted`）で埋めます。書式は [docs/schema.md](docs/schema.md#コミット) にあります。
- `main` は force-push しません。コミットの SHA は変わりません。

## 制限

- **履歴は観測を始めた日（2026-11-13）からです。** それより前の改正は分かりません。
- **制度の 87%（45,888 件）は本文を置いていません。** 転載を禁止しているか、利用規約を確かめていない取得元のページです。 制度名・URL・本文のハッシュと、ページから取り出した制度の情報（対象者・支援内容・期間・利用方法・問い合わせ）だけを、項目ごとに短く置いています。
- **その制度の情報は、ローカル LLM（Ollama の qwen3:8b）で取り出しています。** 誤りや取りこぼしがあります。項目が埋まっている割合は、対象者 86%、支援内容 85%、期間 71%、利用方法 75%、問い合わせ 82% です（2026-12-02、45,888 件）。ただし項目は短い要約で、元のページと照らすと金額や対象者の条件が違う・欠けることがあります。原文と 30 文字以上続けて一致した項目は、書き写しとみなして空にします。
- **ページの本文が変わると、同じ内容でも言い回しの違う項目が出ることがあります。** LLM で取り出し直すためです。本文が同じなら前回の項目を引き継ぐので、本文が変わらない限り揺れません。
- **取得に失敗した取得元は、その回は 1 件も書き換えません。** 失敗を全件廃止と取り違えないためです。制度ページや制度ファイルが前回より大きく減ったとき（0 件になった、6 件以上が半分未満になった）も、確かめるまで書き換えません。
- **`support`（金銭・現物）は取得元が区別しているときだけ入ります。** 46,595 件は空です。
- **同じページが複数の制度ファイルに出ることがあります。** 同じ自治体の別の一覧（子育てと福祉など）から同じページにリンクしているためです。取得元が違って `url` が同じ行は 3,648 行（1,682 URL、2026-12-05）あり、同じページです。1 制度 1 行にしたいときは、取得元をまたいで `url` が同じ行を 1 つにしてください。同じ取得元の中で `url` が同じ行（東京都の取得元など）は、1 つのページに載った別々の制度なので、まとめないでください。
- **ID 列の無い取得元は、制度名や URL から ID を作ります。** 名前や URL が変わると、削除と追加の 2 件に見えます。
- 内容の正確さは取得元に従います。申請の前には必ず `url` のページで確かめてください。

変更の記録は [CHANGELOG.md](CHANGELOG.md) にあります。取り出し方を直した日には、その取得元の多くのファイルが一度に変わります。

## 出典とライセンス

- 制度のデータ（`seido/`・`raw/`）の出典は、各ファイルの `attribution` にあります。再利用するときは、その出典も表示してください。
- 本文を置いているのは、CC BY・公共データ利用規約（PDL 1.0）・千代田区ホームページ利用規約の取得元だけです。
- このリポジトリが作ったデータ（`registry/`、`seido/` の構成、取り出した項目、`seido/*/index.csv`）: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.ja)
- コード（`builder/`・`tests/`）: [MIT](LICENSE)
- 無保証です。このデータを使って生じた損害について、作者は責任を負いません。

引用するときは [CITATION.cff](CITATION.cff) を使ってください（GitHub の「Cite this repository」からも取れます）。

### 掲載の停止・訂正

取得元のサイトを運営する団体などから、掲載をやめる・内容を直すよう求められたときは従います。[Issue](https://github.com/muroshima/seido-data/issues/new/choose) の「掲載の停止・訂正の依頼」から知らせてください。掲載をやめるときは、その取得元の取り込みを止め、ファイルを削除します。それより前のコミットの履歴には残ります。Issue は公開されるので、個人の情報に関わる依頼では、その情報を書かずにファイルのパスだけを書いてください。脆弱性の報告は [SECURITY.md](SECURITY.md) を見てください。

## 開発と貢献

取得元の追加の提案、取り出し方の誤りの報告は [Issue](https://github.com/muroshima/seido-data/issues) へどうぞ。手順は [CONTRIBUTING.md](CONTRIBUTING.md) にあります。

```sh
uv sync
uv run seido registry check                    # 対応表の検証
uv run seido update tokyo-ods-support-132101   # 1 つの取得元を取り込む
uv run seido index                             # 一覧を作り直す
uv run pytest
```

日次の取り込みは別の非公開リポジトリで動かし、`main` をこのリポジトリへ同期しています（自治体のサイトには海外の IP から繋がらないものがあるため、国内の自前の環境で巡回しています）。巡回と取り出しの動かし方は [docs/operations.md](docs/operations.md) にあります。

## English

**seido** records Japanese public support programs (benefits, subsidies, grants, fee reductions, loans, in-kind support) as git history. Each commit is the change observed in one source on one day, and the commit date is the observation date (00:00 JST).

- `seido/<prefecture code>/index.csv`: one row per program in that prefecture (path, municipality code and name, title, monetary/in-kind, source, URL, license, attribution). See [docs/schema.md](docs/schema.md).
- `seido/<pref>/<municipality>/<source>/<id>.md`: one program, YAML frontmatter plus sections in Japanese.
- `seido/gov/<corporate number>/<source>/<id>.md`: one program of a national agency. Its frontmatter and `seido/gov/index.csv` use `gov_code` / `gov_name` instead of `lg_code` / `lg_name`.
- Coverage (2026-12-02): 52,800 programs from 1,291 municipalities and 37 prefectural governments. Sources are registered for 1,324 of 1,741 municipalities; programs for newly added regions appear as the daily crawl reaches them. History starts on 2026-11-13.
- For 87% of programs (sources that forbid redistribution or whose terms are unchecked), only short facts extracted by a local LLM are kept, not the original text. The facts can be wrong or incomplete; check the `url` page.
- Data: CC BY 4.0 (also credit the original source in `attribution`). Code: MIT. No warranty.
- Takedown or correction requests from source owners are honored; open an issue with the "掲載の停止・訂正の依頼" template. Security reports: see [SECURITY.md](SECURITY.md).
