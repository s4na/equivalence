# ソースから予測した処理を実行記録と照合する

[English](reconcile.md) · **日本語** · [目次](README.ja.md) · [概要](../README.ja.md)

Rails と Go のソースディレクトリと、ケース名をキーにした2つの JSON ファイルを指定します。
各ケースには `mysql` または `http+state` の加工前の記録を使います。
手元の Go ツールチェーンで型を調べます。対象アプリの起動や通信は行いません。

```sh
equiv reconcile --rails rails --go go --endpoint 'GET /gauges/:id' \
  --left reports/rails.json --right reports/go.json --json reports/review.json
```

両アプリの実行結果の比較は `runtime` に出ます。各アプリの `coverage` には、処理の層、操作、対象ごとに、
ソースの位置とサービス内の呼び出し番号（0始まり）が出ます。同じテーブルの読み取りでも、
検索条件、渡した値、回数には差があり得ます。差の中身は `runtime` で確認してください。
Redis へのアクセスを必須にするには `--require redis` を指定します。

| 分類 | 読み方 |
| --- | --- |
| `both` | 観測した操作に対応する候補があります。複数の箇所が該当する場合もあります。 |
| `source_only` | 今回は観測されなかった候補です。分岐や遅延実行が考えられます。 |
| `runtime_only` | 実行記録にある操作に対応する候補が見つかりません。 |
| `unmeasured` | 候補に対応する層の記録が不足しています。 |

Rails のテーブル名は規約から推定します。異なる場合は `--table Gauge=readings` で指定します。
Go では `net/http` に直接書いたルート、型から解決できるローカル呼び出し、文字列で書いた `database/sql` の SQL、
応答への書き込みを確認できた JSON のマップリテラルを追います。アダプターを介した呼び出しは `runtime_only` に残る場合があります。
実行結果に差があれば終了コードは 1 です。差がなくても、説明できない観測、計測漏れ、ルートの曖昧さがあれば 2 です。
0 は比較したケースと観測した層での一致を示します。未実行の分岐や未計測のサービスは対象外です。

## 入力や保存値を一つずつ変える

隔離したテスト環境で、アプリごとに信頼できる `capture(request, fixture)` を用意して次の処理を実行します。
コールバックは**呼び出すたびに**初期データを復元し、実際に保存された値を読み直してからリクエストを処理し、
`(読み直した初期データ, 実行記録)` を返します。記録には `Sample.record()` を使えます。
[サービス結合テスト](../tests/services/test_catalog.py)に実装例があります。

```python
from equivalence.interventions import collect

spec = {
    "request": {"method": "GET", "path": "/gauges/{key}"},
    "path": {"key": {"type": "integer", "min": 1, "max": 2}},
}
initial = {
    "tables": {"gauges": {"1": {"score": 5}, "2": {"score": 9}}},
    "redis": {"latest": None},
    "search": {"first": {"rank": 1}},
}
changes = {
    "/tables/gauges/1/score": [8],
    "/redis/latest": ["warm"],
    "/search/first/rank": [3],
}
bundle = collect(spec, initial, changes, capture)
```

両側の結果を非公開の JSON ファイルに保存し、上のコマンドに `--trials` を付けて比較します。
基準ケースと一つの値だけを変えた各ケースを2回ずつ実行します。検証時に試験計画を再生成し、リクエスト、
初期状態、結果の再現性を確かめます。`trials` には両側で変わった箇所が層ごとに出ます。
`measured_edges` と `query_edges` は Rails の入力と、応答項目や SQL の変化した位置を照合した結果です。
その位置の候補だけでは、どの引数が原因かまでは特定できません。変化がなかったという結果も試した値に限ります。
観測できる範囲と記録の正確さはコールバックに依存します。
