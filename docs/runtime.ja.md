# 実行時の追加検証

[English](runtime.md) · **日本語** · [目次](README.ja.md) · [概要](../README.ja.md)

[ローカルの HTTP サーバーで試す](#ローカルの-http-サーバーで試す) · [保存済みのトレースとスクリーンショットを比較する](#保存済みのトレースとスクリーンショットを比較する) · [終了コード](#終了コード)

## ローカルの HTTP サーバーで試す

```sh
equiv compare --left examples/ruby --right examples/go \
  --endpoint /step/:n --ports 8081 8082
```

GET ハンドラーでも状態が変わることがあります。自分が管理し、検証後に破棄できるテストサーバーだけを使ってください。IPv4 ループバックで起動済みのサーバーのポートを、左側、右側の順で指定します。サンプルコード自体はサーバーを起動しません。

CLI は各サーバーに対して、1ルートあたり最大32ケースを送信します。まず差が出る入力例を優先し、続いて入力を一つずつ変えて試します。リダイレクトには追従しません。ステータスコード、ヘッダーの一部（Content-Type、Location、Cache-Control）、本文のバイト列を比較します。必要な入力がない場合、通信に失敗した場合、本文が 2 MB を超える場合は未判定になります。レポートに保存するのは判定結果だけで、レスポンス本文は含まれません。

## 保存済みのトレースとスクリーンショットを比較する

```sh
equiv traces --left reports/left.json --right reports/right.json
python -m pip install '.[visual]'
equiv pixels --left reports/left.png --right reports/right.png
```

`equiv traces` には、同じケース名をキーとする2つの JSON オブジェクトを渡します。各ケースでは、次の例のようにレイヤー名と正規化した観測結果を対応付けます。

```json
{
  "case-1": {
    "http": {"status": 200},
    "mysql": ["read"],
    "sqlite": [{"count": 3}],
    "redis": [],
    "search": {"hits": 2},
    "dom": ["output"],
    "visual": "frame-A",
    "actions": ["submit"]
  }
}
```

`equiv traces` は、上の例にあるレイヤーを個別に比較します。片方の SQLite の件数だけを `4` に変えると、`http` は `match` のまま、`sqlite` は `different` になり、終了コードは 1 になります。配列の順序も比較し、`true`、`1`、`1.0` は区別します。

少なくとも片方で指定したレイヤーについて、どちらかの観測結果が欠けているか `null` の場合は、未判定（`unknown`）になります。空の配列は、計測した結果が0件だったことを示します。未対応のレイヤーがある場合は、ケースごとに1件の `unsupported` にまとめて `unknown` と判定します。未対応のレイヤー名や値はレポートに載せません。対応するレイヤーに差があれば、差分を優先します。

初期設定では、両方の入力から抜けているレイヤーは比較対象に入りません。記録漏れを検出するには、全ケースで必須のレイヤーを `--require-layer` で指定します。ケースごとに指定するには `--requirements` を使います。上の例を左右の入力ファイルに保存してください。設定ファイルには新しいパスを使います。全ケースで HTTP、最初のケースで SQLite を必須にしてみましょう。

```sh
printf '%s\n' '{"case-1":["sqlite"]}' > reports/requirements.json
equiv traces --left reports/left.json --right reports/right.json \
  --require-layer http --requirements reports/requirements.json
```

どちらのレイヤーも一致します。両方の入力から `sqlite` を削除すると、その判定は `unknown` になり、終了コードは 2 になります。`--require-layer` は複数回指定できます。設定ファイルにはケースを1件以上指定します。空でないケース名ごとに、対応するレイヤーまたは項目へのポインターを1つ以上列挙してください。設定ファイルだけにあるケースも判定対象です。そのケースでは、全ケース共通の指定を含めて、必須のレイヤーはすべて `unknown` になります。

### 項目を指定して記録漏れを検出する

レイヤーの指定だけでは、その値が `null` でなければ記録済みと見なします。
例えば、左右とも HTTP のステータスだけが一致していれば、両方で本文の記録を忘れていても気づけません。
全ケースで必須の項目ごとに `--require-field` を指定します。
特定のケースだけで必須にするには、`--requirements` の配列にポインターを加えます。
上の例を左右とも元に戻して試してください。

```sh
printf '%s\n' '{"case-1":["/sqlite/0/count"]}' > reports/fields.json
equiv traces --left reports/left.json --right reports/right.json \
  --require-field /http/status --require-field /http/body --requirements reports/fields.json
```

終了コードは **2** です。SQLite の先頭の件数は両方にありますが、`http.body` は両方にないので HTTP は `unknown` です。
両方の HTTP オブジェクトに `"body": null` を加えて再実行すると **0** になります。
項目に `null` を明示すれば記録済みです。レイヤー自体が欠けているか `null` なら `unknown` のままです。
項目が片方にしかない場合など、記録されたレイヤーに差があれば差分を優先します。

JSON ポインターはスラッシュ、レイヤー名、スラッシュの順で始めます。
配列の添字は 0 から数え、先頭に余分なゼロを付けません。
キーの `/` は `~1`、`~` は `~0` と書きます。項目を指定すると、そのレイヤーも必須になります。
レイヤー全体を比較し、レポートには項目名や値を載せません。

データの取得と正規化には、自分で用意した計測処理を使ってください。このコマンドはデータベースに接続したり、ブラウザーのイベントを収集したりしません。

`equiv pixels` は、同じ大きさの静止画をデコードして RGBA の値を比較し、異なるピクセル数を報告します。

## 終了コード

| コード | 意味 |
| --- | --- |
| 0 | 指定した全項目で判定に必要な情報がそろい、すべて一致した |
| 1 | 差分が1件以上ある。他の項目に未判定があってもこのコードを返す |
| 2 | 差分は見つからなかったが未判定の項目がある。または、引数や入力に誤りがある |
