# 生成されたルートと処理の照合

[English](shifter.md) · **日本語** · [目次](README.ja.md)

Shifter で全経路を変換したサーバーに対して `equiv inspect-shifter` を使うと、
各ルートに割り当てた処理を確認できます。サーバーの起動、DB への接続、リクエストの送信は行いません。

## 1つのルートで試す

Linux または macOS で [Equivalence CLI](development.ja.md) をインストールします。
`SHIFTER` に、アプリの外にある信頼できるローカルの Shifter 実行ファイルの絶対パスを設定してください。
生成時と同じバージョンを使います。`app` の出力には、逆方向の検査で全ファイルを再生成して確認できるものが必要です。
この実行ファイルを起動するため、検査対象とは別に入手してください。

```sh
work=$(mktemp -d)
mkdir "$work/source"
cat > "$work/source/main.go" <<'GO'
package main

import "net/http"

func main() { http.HandleFunc("GET /ready", ready) }

func ready(w http.ResponseWriter, r *http.Request) {
    w.WriteHeader(204)
}
GO
"$SHIFTER" app to-rails "$work/source" "$work/api"
equiv inspect-shifter --shifter "$SHIFTER" --root "$work/api" --json "$work/report.json"
```

`candidates 1` と表示されます。レポートでは `GET /ready` の処理先が `endpoint0`、
種類が `empty` になります。レポートにはルートのパターンが含まれるので、非公開で保管してください。
入力ディレクトリの外にある新しいファイルを出力先に指定します。

## 2つの変換計画を比較する

同じシェルで、Rails に変換したサーバーから Go のサーバーを生成します。

```sh
"$SHIFTER" app to-go "$work/api" "$work/restored"
equiv inspect-shifter --shifter "$SHIFTER" --root "$work/api" \
  --against "$work/restored" --json "$work/pair.json"
```

`candidates 1` と表示され、`differences` は空になります。
次は元の応答を変更してサーバーを生成し直します。

```sh
mkdir "$work/changed"
sed 's/204/202/' "$work/source/main.go" > "$work/changed/main.go"
"$SHIFTER" app to-rails "$work/changed" "$work/revised"
equiv inspect-shifter --shifter "$SHIFTER" --root "$work/api" \
  --against "$work/revised" --json "$work/diff.json"
```

`plan_difference 1` と表示され、終了コードは 1 になります。
`differences` に `response` があることを確認します。生成後のサーバーを直接編集すると
`unknown` になります。実行ファイル、一時ディレクトリ、レポートは両方の入力の外に置いてください。

## 元ソースから生成物を再現する

`--source` は全経路を変換した `app` と、全体を変換してから編集していない
`project` に使えます。`--against` とは併用できません。ここまでの例のファイルを使います。

```sh
"$SHIFTER" project to-rails "$work/source" "$work/project"
equiv inspect-shifter --shifter "$SHIFTER" --root "$work/project" \
  --source "$work/source" --json "$work/project.json"
equiv inspect-shifter --shifter "$SHIFTER" --root "$work/restored" \
  --source "$work/source" --json "$work/roundtrip.json"
```

両方のコマンドで `candidates 1` と表示され、レポートに
`"reproduced_from_source": true` が出ます。Equivalence は元ソースを非公開の
一時ディレクトリにコピーして Shifter で再生成します。往復の場合は両方向の変換を行います。
ライブラリを含む生成ファイルすべての名前と内容を確認し、経路の宣言も別途照合します。
異なるソースから同じファイルが生成される場合もあります。

元ソースと生成物は別々のディレクトリに置き、検査中は変更しないでください。
Go は対象の HTTP パッケージを指定します。経路の宣言はそのディレクトリ直下のファイルで
調べます。ビルド条件で登録を除外していると `unknown` になることがあります。
Rails はアプリのルートを指定し、`--ruby` に Shifter と互換性のある信頼できる
Ruby 実行ファイルの絶対パスを渡してください。Shifter がソース解析に使います。
どちらの実行ファイルもすべての入力ディレクトリの外に置いてください。

元のソースが Rails で、出力に `"production": true` がある場合に限り、
再生成時に Shifter に `--production` を渡します。ルーターとアプリの計画で指定が一致する必要があります。
プロジェクトでは `application` 内の指定を使います。`native` で生成した Go の場合は
`shifted/routes.json` だけに指定があります。指定がなければ従来どおり既定の設定を使います。
値が不正な場合や指定が食い違う場合、元のソースが Go なのに本番向けの指定がある場合は
`unknown` になり、終了コードは 2 です。

このオプションは元の Rails ソースから変換するときだけ使います。部分変換では `--partial` の前に指定します。
逆方向の検査や、往復変換で Rails に戻すときは指定しません。`inspect-shifter --source` で
元の経路を別途調べる際は、`Rails.env.production?`、`Rails.env.development?`、
`Rails.env.test?` をそのまま条件にした `if` と `unless` で本番環境の分岐を選びます。
後置条件と `else` にも対応します。それ以外の条件や `elsif` があると未判定になる場合があります。
実行元の環境によって分岐は変わりません。アプリは起動しません。

アプリ全体の検査では、別途スキーマ、SQL のルート、経路表を指定した場合、
未対応の経路や部品がある場合、ファイルの編集や追加を行った場合は、検証できないことがあります。
部品単体を変換できても、処理全体の挙動は分かりません。

部分変換の場合は[部品を個別に比較します](shifter-parts.ja.md)。

## 部分移植したプロジェクトのファイルを照合する

上の例か、`shifter project --partial` で生成した直後の出力を使います。
元のソースと生成したプロジェクトは別のディレクトリに置きます。
上と同じく、信頼できる実行ファイルを指定してください。

```sh
equiv reproduce-shifter-project --shifter "$SHIFTER" --root "$work/project" \
  --source "$work/source" --json "$work/files.json"
```

非公開のコピーに対して `project --partial` を実行し、ライブラリも含めてディレクトリの構成と
各ファイルの内容を比較します。一致すると `reproduced` とファイル数が表示され、終了コードは 0 です。
変更、欠落、追加があれば `unknown 0` と表示され、終了コードは 2 です。
確認できるのは生成物の一致までです。未移植の経路では 501 が返る場合があります。
アクセス権や経路の割り当ては比較せず、アプリも起動しません。

Rails の入力か Go のスキーマがある場合、信頼できる Ruby の絶対パスを `--ruby` に指定します。
Shifter は列名の検査に Active Record を使います。Go でパッケージを分けた場合、
`go.mod` を残し、モジュールのルートを `--source` に指定してください。`--go-package`、`--sql-root`、
`--schema` にはそこからの相対パスを渡します。`..` は使えません。
名前付きの経路表を使った場合は同じ `--table NAME` を指定します。下記の上限も適用されます。

## 登録した全経路に処理が割り当てられているか調べる

先ほどの例に `--require-endpoints` を付けて実行します。

```sh
equiv reproduce-shifter-project --shifter "$SHIFTER" --root "$work/project" \
  --source "$work/source" --require-endpoints --json "$work/coverage.json"
```

`reproduced`、ファイル数、`endpoints 1/1` が表示され、終了コードは 0 です。
全ファイルの再生成を確認してから、`shifter-project.json` にある登録と生成した経路表を
順番に照合します。JSON の `coverage` には件数だけを記録します。
登録した経路、生成できた処理、手作業が必要な経路、アプリの要確認箇所を数えます。

手作業が必要な経路やアプリの要確認箇所があると、全ファイルが一致しても
`unknown` となり、終了コードは 2 です。例えば `unknown 11 endpoints 1/2` は
11 ファイルが一致し、2 経路のうち 1 件で処理を生成できたという意味です。

`parts.flows.report.flows` がある場合は、手作業が必要な経路の内訳を出力と
`coverage` に追加します。例えば `unknown 12 endpoints 1/3 flow_routes 1 remaining 1` は、
処理全体を生成できた経路が 1 件、処理順の計画がある経路が 1 件、
計画を確認できない経路が 1 件という意味です。処理全体を生成できなかった 2 件には手作業が必要なので、
`manual` は 2 のままです。`remaining` が 0 でも、計画だけの経路があれば
`unknown` となり、終了コードは 2 です。

Go の `binding` と Rails の各アクションの `bindings` にある組を、
手作業が必要な経路の登録と照合します。元の HTTP メソッド、パス、処理先がすべて一致し、
対応が一意な経路を数えます。1 つのアクションが複数の経路に対応する場合もあります。
経路パターンや割り当ての重複、未登録の経路や処理全体を生成済みの経路への割り当ては、
`flow_routes` に含めず `unknown` とします。計画の中身や必要なフックの実装は確認しません。

HTTP メソッドとパスのパターンが同じ経路が複数ある場合は、登録をすべて数えた上で
`unknown` を返します。終了コードは 2 です。パスの引数名だけが異なる経路は同じパターンとして扱います。
例えば `unknown 5 endpoints 3/3 manual 0 ambiguous_patterns 1 ambiguous_routes 2` は、
3 件すべてに処理を割り当てたものの、うち 2 件が同じパターンだったという意味です。
重複があるときだけ、出力と `coverage` に、重複したパターンの数（`ambiguous_patterns`）と
各パターンの最初の登録も含めた該当件数（`ambiguous_routes`）を追加します。

ファイルや経路表が一致しない場合や、計画のレポート形式に誤りがある場合は、
`unknown` となり、処理の件数は表示しません。個別のライブラリの要確認箇所は対象外です。
元の経路をすべて検出したか、期待した処理が呼ばれるかは分かりません。サーバーも起動しません。

## Rails と Go のサーバーを再生成して照合する

`native to-go` に対応し、合成例の `testdata/native` がある信頼できる Shifter を使います。
リポジトリのルートに移動し、同じ版の実行ファイルの絶対パスを `SHIFTER` に設定します。
`PATH` 上の信頼できる Ruby を使い、両方の実行ファイルと新しいレポートは入力の外に置きます。

```sh
out=$(mktemp -d)
source_dir="$PWD/testdata/native"
ruby_bin=$(ruby -rrbconfig -e 'print RbConfig.ruby')
"$SHIFTER" native to-go "$source_dir" "$out/app"
equiv reproduce-shifter-native --shifter "$SHIFTER" --ruby "$ruby_bin" \
  --source "$source_dir" --root "$out/app" --json "$out/report.json"
```

表示例は `reproduced 26 routes 5` で、終了コードは 0 です。全ファイルが一致し、登録は 5 件でした。
ファイル数は Shifter の版によって変わります。
`shifter-native.json` の登録件数と `shifted/routes.json` の経路数を照合します。
元ソースの非公開のコピーから再生成し、ディレクトリの構成と全ファイルの内容を比較します。
JSON レポートには経路を特定できる情報を含めず、件数を `files` と `routes` に記録します。
件数の不一致、ファイルの追加、変更、欠落、変換の失敗があると `unknown 0` が表示され、
終了コードは 2 です。その場合、レポートに件数は記録しません。

逆方向は Go の合成例 `testdata/native-go` を使います。Go の読み取りに Ruby の指定は不要です。

```sh
out=$(mktemp -d)
source_dir="$PWD/testdata/native-go"
"$SHIFTER" native to-rails "$source_dir" "$out/app"
equiv reproduce-shifter-native --shifter "$SHIFTER" \
  --source "$source_dir" --root "$out/app" --json "$out/report.json"
```

表示例は `reproduced 22 routes 3` で、終了コードは 0 です。Rails を生成した場合は
`routes.json` が出力先のルートにあり、レポートの `target` は `to-rails` になります。
両方向とも、比較するファイルを決めるのは信頼できる Shifter の再生成結果です。

下記の入力の上限が適用されます。生成したコードは非公開のまま保管してください。
サーバーのビルドや実行はしません。元の経路をすべて検出したか、どの処理が呼ばれるか、
処理の結果が一致するかは分かりません。

## サーバーと切り離してスキーマを検査する

`schema to-sqlite` に対応した信頼できる Shifter を使います。上と同じ絶対パスを `SHIFTER` に設定し、
Shifter のルートで実行します。元ソース、新しい出力先、実行ファイル、新しいレポートは別々の場所に置きます。

```sh
out=$(mktemp -d)
source_dir="$PWD/testdata/native-schema"
ruby_bin=$(ruby -rrbconfig -e 'print RbConfig.ruby')
"$SHIFTER" schema to-sqlite "$source_dir" "$out/db"
equiv reproduce-shifter-schema --shifter "$SHIFTER" --ruby "$ruby_bin" \
  --source "$source_dir" --root "$out/db" --json "$out/report.json"
```

`reproduced 1` が表示され、終了コードは 0 です。この例にはテーブル 2 個、ID を含む列 5 個、
索引 1 個、外部キー 1 個があります。出力先に置けるのは `schema.sql` だけです。
再生成したファイルの完全一致を確かめてから、Rails の宣言と SQL を別々に読み取ります。
元ソースも SQL も実行しません。JSON の `source` と `generated` はそれぞれの総数です。
`differences` には片側にしかない定義と、同じ名前で内容が違う定義の合計を種類別に記録します。
列を移動すると、後続の列も位置が変わることがあります。

- 毎回同じ定義が欠けても、差があれば `different 1` を返し、終了コードは 1 です。
  列の順番、型、NULL の可否、既定値、主キー、索引の列と一意性、外部キーの動作、FTS5 の設定を比較します。
- 再生成の失敗や未対応の宣言がある場合は `unknown` を返し、終了コードは 2 です。
  Rails 8.0 から 8.2 または版指定なしで、単純な名前と 10 進数を使う静的なスキーマが対象です。
  エスケープ、動的な式、一部の英語の複数形、任意の初期化処理には対応していません。
  語形変化の設定があれば元のファイルも渡してください。DB の内容や実行時の制約は検証しません。

## 実装漏れとテスト漏れを調べる

上のプロジェクトまたはサーバーを再生成するコマンドに `--audit-gaps` を追加します。
ファイルの一致を確かめた後、元ソースと生成コードから別々に経路を読み取ります。
サーバーは起動しません。JSON の経路番号は `routes.json` の先頭を 1 として数えます。

- `gaps.unimplemented` は手作業が必要な経路です。処理の計画だけがある経路も含めます。
  `ambiguous` には重複したパターンの経路番号、`component_issues` には各部の問題の合計を記録します。
- `source` と `generated` には、見つからない経路の番号を `absent` に記録し、
  余分な候補、解釈できない宣言、重複を数えます。言語が違う場合や一覧を作れない場合も合格しません。
  Go の名前付きテーブルは別の方法で一覧を作れないため、判定を保留します。
- Rails から Go への一括変換で片方でもスキーマがあれば、`schema` に上と同じ差分件数を記録します。
  対応するファイルがない場合や読み取れない場合は `unavailable` が付きます。
  差分や判定できない項目があれば、経路の結果を残したまま一括変換の判定を `unknown` とします。
- `untested` は 2xx の正常応答を確認できていない経路です。記録を渡さなければ全経路が残ります。
  `failed_cases` は検査に失敗した件数、`unassigned_cases` は経路を一つに絞れなかった件数です。

記録も確認するには、代わりに `--evidence cases.json` を指定します。入力やレポートとは別に、
手元に 4 MiB 以下の通常ファイルを用意します。JSON の最上位は `source`、`generated`、
`contracts` の 3 オブジェクトだけにします。共通のケース名をキーにして、最大 4,096 件まで、
`equiv flows` で使う変換前後の `http+state` の記録と[独立した期待値](jobs.ja.md)を書きます。
たとえば本文が空の読み取りなら、`contracts` に `{"read":{"status":204,"body":""}}` を指定できます。
ステータスと本文に加え、書き込みや、読み取りで行が変わった場合には、期待する差分を `state` に指定します。
両方の記録が互いに一致し、期待値にも合う必要があります。
想定どおりのリダイレクトやクライアントエラーは、検査に通っても正常応答の確認には数えません。

リクエストのパスにはエスケープ、単独の `.` や `..` の区間、クエリ文字列を含めず、ASCII で指定します。
両方のリクエストが同じメソッドで同じ一つの経路に対応するときだけ数えます。
漏れや不明点があれば `unknown`（終了コード 2）です。`reproduced`（終了コード 0）で確認できるのは、
ファイルと静的に読めた経路の候補、渡したケースの範囲です。記録の出所、すべての動的な経路、
実際の呼び出し先、未検査の分岐の動作までは確認できません。

### 両方の記録から消えたケースを見つける

実行結果を記録する前にテスト計画を別に用意し、プロジェクトかサーバーの再生成時に
`--test-plan plan.json` を指定します。`--evidence` がなくても漏れの検査が有効になります。
計画は元ソースと生成物の外に置きます。各ファイルは 4 MiB 以下の通常の JSON ファイルにします。
この場合は、計画に各ケースの期待値を直接書き、記録には `source` と `generated` だけを入れます。

計画には上記の期待値に加えて、照合するリクエスト全体を `request` に指定します。
同じ経路で、データの有無によって結果が変わる例です。

```json
{
  "present": {"request":{"method":"GET","path":"/bins/1"},"status":200,"body":{"size":1}},
  "missing": {"request":{"method":"GET","path":"/bins/2"},"status":404,"body":""}
}
```

`gaps.missing_cases` は計画にあって片方または両方の記録にないケース数です。
`unplanned_cases` はどちらかの記録にある計画外のケース数です。各項目で同じ名前を 1 回だけ数えます。
欠落したケースは失敗や経路が不明なケースにも含まれることがあります。
200 の検査が通っても、404 の記録が両方から消えれば 1 件、記録を渡さなければ 2 件の欠落になります。
いずれも判定は `unknown` で終了コードは 2 です。計画自体に書かなかった動作までは確認できません。

## HTTP と SQLite で確認できる内容

経路ごとに処理先と予定のステータスを表示し、SQLite を読み書きする場合は
`sqlite` に操作の種類を示します。SQL が明示されていれば、パスから渡す引数の数も分かります。
書き込みコマンドでは JSON 本文から渡す引数の数も表示します。
入力エラー、DB エラー、行が見つからない場合、更新件数がゼロの場合の応答も、
計画にあれば表示します。書き込みについては、無効時に 503 を返す既知の処理が
生成コードに必要です。運用時に書き込みを有効にしたかどうかは分かりません。

Rails でレコードを作成または更新するときに文字列の必須チェックがあると、
`sqlite.required_strings` に必須の列数を表示します。必須の値が空か空白だけの場合は、
`sqlite.validation_status` に示す **422** を返します。更新時は保存前に入力値と
既存の行を合わせて調べます。送信しなかった項目には既存の値を使います。
個々の行がチェックを通るかどうかは計画からは分かりません。

必須の列が変わると、列数が同じでも `--against` は `validation` と表示します。
列名は表示せず、指定順の違いは無視します。入力を許可する項目の変更は `filter` で示します。
必須の列の一覧が空の場合、列名が重複する場合、文字列の列に対応しない名前がある場合は
`unknown` になります。

Rails の経路の `digits` には、パスの 1 区間全体を占める変数を重複なしで指定します。
空の配列、固定の接頭辞を持つ変数、存在しない変数を指定すると `unknown` になります。
計画を比較したときの差は `route` に表示されます。Go のルート直下のワイルドカードに
`empty_tail: true` があると、生成した Rails の経路には `/(*rest)` と書かれる場合があります。
その場合は、既定値が空文字で、元の `/*rest` と結び付いていることを確認します。
実際にルートへのリクエストを処理できるかは分かりません。

Rails で親を ID で検索してから子の一覧を返す場合、親を確認する SELECT を
`sqlite.parent_lookup` に示します。`segment` はパス上の位置で、固定部分も含めて 1 から数えます。
一覧の検索には最初の引数（`binding` が 1）に親の ID を使います。
`path_bindings` は一覧の検索の引数だけを数えます。
親があって子がいない場合は空の一覧を返し、親がない場合は 404 を返します。
親テーブルを変更すると `parent_lookup`、404 の本文を変更すると `missing` と表示します。
テーブル名も本文も表示しません。親の検索の情報が不完全な場合は `unknown` になります。

Go では、一覧と単一行の検索が同じエラー処理を使う場合があります。
その処理に `missing_status` があっても、親の検索は行いません。
生成された一覧の処理は、検索結果が空なら空の一覧を返します。
レポートにはデータベースエラーのステータスを示します。
共通のエラー処理で行が見つからない場合の応答を変更すると、計画の差分に `missing` と表示します。

Go の検索でパスの値が符号付き 10 進整数かを確認する場合、`path_checks` に検査を実行順に表示します。
各 `go_int64` の検査には、パスの位置、不正な入力に返すステータス、整数を渡す SQL 引数の位置が含まれます。
位置は 1 から数え、パスでは固定部分も数えます。
たとえば `/items/:area/:id` で `"segment": 2` と `"bindings": [3]` があれば、エリアの整数を 3 番目の引数に使います。
同じ値を元の文字列でも使う場合、その引数は整数の使用箇所に含めません。
検査の漏れや重複がある場合や、検査した整数を使わない場合は `unknown` になります。

検査の順序、ステータス、エラーメッセージが変わると、`differences` に `path_checks` と表示します。
SQL 引数の順序が変わると `bindings` と表示します。いずれもメッセージの本文は表示しません。

`--against` は正規化した経路で対応を取り、元の言語、順序、パス変数名、
既定値、応答内容、列の型、レコードの入力フィルター、SQL の文字列、引数の順序、
JSON の入力規則、エラー時の分岐を比較します。変換後の言語、元の処理名、
ファイル名と行番号の違いは無視します。フィルターの宣言が行内で何バイト目から
始まるかも比較には影響しません。UPDATE の代入値を変更した場合も、
SQL の空白だけを変更した場合も `sqlite_sql` と表示します。
レポートには SQL、引数の値、本文を含めません。

`rails_redirect` では、経路の呼び出し先に記録された転送先も応答の一部として扱い、
パスと末尾の変数を比較します。`go_json_object` では、項目の順序、名前、固定値に加え、
UTC の現在時刻を入れる項目があれば、その位置も比較します。違いがあれば
`response` と表示し、転送先や項目の内容は表示しません。転送先の変数が経路にない場合や、
現在時刻を使う項目が複数ある場合は `unknown` になります。転送先へのアクセスや
実際の時刻の比較はしません。

`go_calculation` では、GET の処理がパスから符号付き 10 進整数を 1 つ読み取り、
計算した数値や真偽値を JSON で返します。`path_checks` の `bits` は入力として受け付ける
ビット幅（8、16、32、64）です。変換後の型は常に `go_int64` です。
入力の幅が狭くても、計算結果が 64 ビットの範囲を超えると 64 ビットで折り返します。

Equivalence はキーの昇順に並んだ最大 32 項目を検査します。各式は入力を使い、
63 トークン以内に収めます。符号付き 64 ビット整数、足し算、引き算、掛け算に対応し、
最後に 1 回だけ比較できます。計画が不正な場合は `unknown` になります。
`>=` を `>` に変えると `response`、入力のビット幅を変えると `path_checks` に差が出ます。
キーや式は表示しません。式を実行せずに計画を比べるので、式が異なっても計算結果が一致する場合があります。

実際の結果を調べるには、ケースごとに HTTP 応答と SQLite の確定後の行を記録します。
[保存済みのトレースの比較](runtime.ja.md#保存済みのトレースとスクリーンショットを比較する)で
`--require-layer http --require-layer sqlite` を指定すると、両側の記録漏れも分かります。
両方のアプリが同じ誤りを返す場合も検出するには、`http+state` の記録を `equiv flows` で比較し、
[ヘッダーや保存した行、複数のリクエストにまたがる ID の検査条件](jobs.ja.md#応答ヘッダーと複数のリクエストにまたがる-id-を検査する)を指定します。

## 結果の読み方

`app` の場合は、非公開の一時ディレクトリに入力をコピーし、変換記録のハッシュ値を確認します。
コピーを対象に、出力先を指定せず逆方向の Shifter を実行します。
Shifter はファイルをメモリ上に再生成して内容を照合します。
`app` と `project` のどちらも、Equivalence は変換計画、生成された経路表、[ルートの一覧](source.ja.md#ルートの候補を調べる)で検出した宣言を照合します。

- 終了コード **0** なら全経路で候補を1つずつ特定できました。処理番号は生成ごとに決まります。
  元のソースの同一性、実際のリクエストの処理先、挙動の一致までは確認できません。
- 終了コード **1** の `plan_difference` では、追加や削除も含めて変更のある経路数を表示します。
  実行時の結果は一致することもあります。
- 終了コード **2** は証拠不足またはコマンドのエラーです。編集や欠落のある生成物、
  元ソース未指定の `project` 出力、未対応の宣言、重複したパターン、いずれかの入力の検証失敗は `unknown` となり、候補は返しません。
  引数や出力のエラーではレポートを作れないことがあります。

検査中に変更のないディレクトリを使い、通常のファイルとディレクトリだけを入れてください。
各入力について、シンボリックリンク、128件を超えるファイルとディレクトリ、5階層より深いディレクトリ、
4 MiB を超えるファイル、合計 32 MiB を超える入力、4,096件を超える経路は対象外です。
SQL は1文あたり16,384文字まで、Shifter の制限時間は1回あたり30秒です。
元ソースは4,096件、16階層まで許容し、ファイルと合計サイズの制限は同じです。
一時ディレクトリはすべての入力の外に置いてください。
実際の挙動には[実行結果の比較](runtime.ja.md)を使います。
