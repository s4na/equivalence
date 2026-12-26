# HTTP と SMTP の配信を確認する

[English](delivery.md) · **日本語** · [目次](README.ja.md) · [概要](../README.ja.md)

Webhook とメールが実際にテスト用の宛先へ届いたかを確認します。
Equivalence は片側ずつ `127.0.0.1` に専用の受信先を用意し、新しいプロセスでドライバーを起動します。
受信先からリクエストやメールを外部に転送することはありません。
信頼できるテストアプリと架空のデータを使い、ほかの通信先、プロキシ、リダイレクト、
独立して動き続ける処理、本番の認証情報を無効にしてください。
コマンドはアプリの動作を隔離しません。入力とレポートは非公開で保管します。

## 両方のクライアントを試す

[開発環境](development.ja.md)に Ruby 4.0 と Go 1.26 を用意します。
リポジトリのルートで次の JSON を `delivery.json` に保存してください。
出力先には新しいファイル名を使います。[Rails の例](../tests/delivery/driver.rb)は Action Mailer で SMTP を使い、
[Go の例](../tests/delivery/driver.go)は同じ2件を逆の順に送ります。

```json
{
  "input": {"value": "ready"},
  "expected": [
    {"channel": "http", "path": "/notice", "body": "ready"},
    {
      "channel": "smtp",
      "from": "sender@example.invalid",
      "to": ["reader@example.invalid"],
      "subject": "Update",
      "body": "ready"
    }
  ]
}
```

```sh
(
  export BUNDLE_GEMFILE=gemfiles/queues.gemfile BUNDLE_FROZEN=true
  bundle install
  mkdir -p reports
  go build -o reports/client tests/delivery/driver.go
  equiv deliveries --spec delivery.json \
    --left 'bundle exec ruby tests/delivery/driver.rb' \
    --right './reports/client' --json reports/delivery.json
)
```

結果は `match` です。二重送信を試すには右側のコマンドを `'./reports/client duplicate'` に変え、
別の出力先を指定します。結果は `different` になります。
[両側を実行するテスト](../tests/delivery/check.py)では、両方で同じメールが抜ける場合、
宛先の誤り、本文やパスの変更、送信なし、完了報告後の配信も確認しています。

## ドライバーをつなぐ

1. 標準入力から `input` の内容を JSON オブジェクトとして1件読み取ります。
   実際のクライアントの接続先を `EQUIV_HTTP_URL` と、
   `EQUIV_SMTP_HOST`、`EQUIV_SMTP_PORT` が示す平文の SMTP サーバーにします。
   両方の受信先への接続が必要です。
2. 検証対象の処理の前に、そのクライアントを使って接続を確認します。
   `/_equiv/` の後ろに `EQUIV_DELIVERY_TOKEN` の値を付け、本文が空の POST を送ります。
   メールの差出人と宛先はどちらも `probe@example.invalid` にし、同じトークンを件名に、`probe` を本文にして送ります。
   [Rails の計測](rails.ja.md)の外で、ケースごとに各1回だけ送り、両方が受理されるまで待ちます。
3. 処理を実行し、すべての送信が終わるまで待ちます。同じトークンを使った
   `{"delivery":{"token":"…","completed":true}}` を標準出力に1行書き、
   バッファを空にして正常終了します。すべてのクライアントの処理が終わってから完了を報告してください。
   返信の待ち時間は入力の `timeout` で1〜90秒に設定できます。既定は30秒です。
4. MySQL も使うリクエストやバッチは [record --deliveries](record.ja.md) を参照してください。
   ドライバーは処理の完了を報告します。配信の記録は受信側だけが提供します。

## 結果を読む

両側を、事前に用意した同じ期待リストと照合します。上限は256件で、配信がないことを確かめるには `[]` を指定します。
受け取った内容のハッシュと件数を照合し、順序の違いは無視します。
レポートには宛先、トークン、本文を載せません。候補が少ない値はハッシュから推測できることがあります。

- HTTP は POST のパス、クエリ、UTF-8 の本文をそのまま照合します。
  Content-Length を1つ指定してください。チャンク転送や圧縮などの符号化には未対応です。
  ヘッダーと本番のホスト名は比較に含みません。
- SMTP は配送時の差出人と宛先、デコードした件名、単一のプレーンテキスト本文を照合します。
  宛先は重複を含めて100件までです。改行を統一し、末尾の改行1つの有無は区別しません。
  配送には ASCII のメールアドレスを使ってください。TLS、認証、添付ファイル、
  マルチパートメール、そのほかのヘッダーは検証範囲外です。
- HTTP は本文、SMTP はメッセージ全体の上限が1 MiB です。SMTP は CRLF で改行し、QUIT で終了します。
  非対応のメッセージや転送の中断があれば、記録の欠落として扱います。

両側が期待どおりなら終了コードは 0 です。正常終了後に両側で同じ配信が欠けていた場合など、
差を確認できたら 1 です。余分な配信を確認した場合、ほかの記録が欠けていても差として残ります。
差が確定せず、接続確認が足りない、完了報告が正しくない、完了後に配信された、
ドライバーが失敗したといった場合は `unknown` で終了コードは 2 です。入力の誤りも 2 になります。
プロセスの終了後に観測を終えます。成功は指定した受信先での受理を示します。
本番の受信箱への到達や観測終了後の処理は確認できません。
