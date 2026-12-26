# Rails の応答だけでは分からない処理を調べる

[English](rails.md) · **日本語** · [目次](README.ja.md) · [概要](../README.ja.md)

## 検証する機能を探す

Equivalence をインストールし、リポジトリのルートから実行します。出力先には新しいファイル名を指定してください。

```sh
equiv rails-surface --root tests/apps/rails --json reports/surface.json
```

このコマンドは手元のファイルを読み、配置と Ruby の構文から機能の候補を探します。
ERB ビューに埋め込まれた Ruby も調べます。アプリの起動やテンプレートの実行はありません。
Ruby ファイルを解析できなかった場合、手元の Ruby と Prism で無名ブロック引数（`&`）の位置を確認できます。
Ruby を利用できない場合も含め、読み取れなかったファイルは `gaps` に残ります。
`surfaces` の各グループには、確認項目の `review` と、ファイル名、行番号、検出した特徴を示す
`evidence` があります。例えばジョブを投入する呼び出しが見つかったら、コミット時と
ロールバック時の両方を試します。同名の別のメソッドを検出することもあります。
手がかりが見つからなかった機能の確認項目は `unobserved` に残ります。
アプリ内に呼び出しが見当たらなくても、gem や初期化処理で機能が有効になっていることがあります。

終了コード 0 は、定めた範囲の調査が完了したことを示します。`gaps` がある場合、
`truncated` が真の場合、ファイルが0件の場合は 2 です。動的な呼び出しや読み飛ばしたファイルを確認してください。
上限は4,096ファイル、1ファイルあたり4 MiB、合計32 MiB、各グループの例は40件です。
調査が完了しても、検出できない処理は残ります。アプリで使う機能は
[Rails 8.0 のガイド](https://guides.rubyonrails.org/v8.0/)と[最新版の目次](https://guides.rubyonrails.org/)でも確認できます。

## 動的に決まる呼び出し先を調べる

[follow の例](follow.ja.md)を実行した後、同じソースと新しい出力先を指定します。

```sh
equiv rails-surface --root tests/apps/rails --dispatch reports/trial/report.json --json reports/dispatch.json
```

この小さな例では動的な呼び出しは0件です。[結合テスト](../tests/integration/test_dispatch.py)では、
入力によって2つのメソッドを呼び分ける箇所と、実行しない箇所を追加しています。
`report.json`、`rails.json`、または Rails の[実行記録](record.ja.md)を指定できます。
`dynamic_sites` と `dispatch.targets` を照らし合わせ、呼び出しを受けた側、メソッドや定数、観測回数を確認します。
複数のメソッドを呼び分けても、呼び出す箇所は1件と数えます。継承したメソッドでは、定義元のモジュール名を
括弧内に表示することがあります。匿名モジュールや個別のオブジェクトに定義したメソッドなど、
定義元を名前で区別できない場合は未判定です。Go 側と名前をそろえる必要はありません。

Ruby の TracePoint と Prism で、Ruby ファイル内の `public_send`、引数の式が単純な `send` と `__send__`、
`method_missing`、`define_method` と `define_singleton_method` で定義したメソッド、
`const_get`、`constantize`、`safe_constantize` などを調べます。
場所を一意に特定でき、呼び出しの種類とファイルのハッシュ値が一致した場合に限り、観測済みとします。
相対パスで読み込まれた場合は、Ruby の実行フレームに残る絶対パスで照合します。パスを確認できなければ未判定にします。
読み込みから計測終了までソースを変更しないでください。未実行の箇所、同じ行の複数候補、古い記録、
実行時に評価するコードは未判定のまま残ります（終了コード 2）。Ruby で `public_send` や `const_get` を
上書きすると転送先が変わり得るため、未判定にします。別のスレッドやファイバーで動的な呼び出しを
検知した場合も未判定です。計測を終える前にすべての処理の完了を待ってください。結果が示すのは試した入力での呼び出し先です。

## 1回の処理を観測する

信頼でき、検証後に破棄できるテストアプリに架空のデータを用意します。
データベース、キュー、ストレージ、通信先を隔離してください。
レポートにはパス、メソッド名、SQL、ジョブの引数、機密情報が含まれることがあるため、公開しないでください。

[`equiv follow`](follow.ja.md) は GET ごとに Rails 側の処理を自動で記録します。
実行の詳細にある `callbacks.events` で、対象、コールバックの種類、呼び出し順
（`before`、`around`、`after`、`halt`）を確認します。`after_sql` は各コールバックの
時点ですでに記録した SQL の件数です。キューの受け付けを記録するドライバーでは
`after_jobs` にその時点で受け付けたジョブの件数も入ります。
`around` は呼び出した時点を示します。処理によって何が変わったかは別に確認します。
関連に追加、削除したときは関連名が `association` に入り、`chain` は `add` または `remove` になります。
トランザクションに直接登録したブロックの対象は `ActiveRecord::Transaction` です。
コミットやロールバックの時点を調べます。入れ子の場合は外側のコミットも確認してください。
観測中に呼び出された処理だけが記録に残ります。

`notifications.events` には [Active Support の通知](https://guides.rubyonrails.org/active_support_instrumentation.html)を、
固定のラベルと一部の項目のハッシュ値で記録します。メッセージ本文はハッシュの対象外なので、
値が一致しても本文が同じとは限りません。`complete` と `gaps` を確認してください。
通知がない場合、失敗した場合、未対応の通知や別スレッドの通知があった場合は、判定が `unknown` になり得ます。
`external_effect` は、メール配信やジョブ投入などの操作をアプリが通知したことを示します。
実際の結果は送信先で確認してください。`flows` はほかの層で見つけた差を残します。

Action Mailer の配信は、[同じケースで受信結果を記録](record.ja.md#同じケースで配信を確認する)できます。

## ドライバーに Rails の記録を追加する

[記録用ドライバー](record.ja.md)では、アプリの起動後に [SQL の計測コード](../src/equivalence/native/mysql/active_record.rb)と
[Rails の計測コード](../src/equivalence/native/rails_trace.rb)を読み込みます。
同期的に実行するリクエストかワーカーの処理を1回分ずつ囲みます。
ブロックはキューの受け付けを記録するための SQL トレースを受け取り、通常の応答をハッシュで返します。

```ruby
def observed_reply
  (reply, rails), sql, enqueues = Equivalence::SQLTrace.capture(enqueues: true) do |sql_trace|
    Equivalence::RailsTrace.capture(sql_trace) { yield sql_trace }
  end
  reply.merge(rails:, sql:, enqueues:)
end
```

記録結果の `rails` には、リクエストは `request`、ジョブは 0 から始まる番号をキーにして格納します。
ドライバーでこの記録を追加するかどうかは任意です。応答に必要な項目や投入時点の記録は
[ジョブの手順書](jobs.ja.md)を参照してください。

## Sidekiq と Solid Queue を試す

投入元が1つで、ほかのワーカーがジョブを取得しない専用のテストプロセスを使います。
[QueueTrace](../src/equivalence/native/queue_trace.rb) は Active Job のアダプターを通る処理を一時的に記録します。
上のブロック内で、トランザクション全体を
`result, jobs = Equivalence::QueueTrace.capture(sql_trace) { ... }`
で囲み、応答に `jobs` を含めます。キューの受け付け時点は自動で記録します。
各ジョブにはキューが割り当てた ID、クラス名、キュー名、シリアライズした引数、
UTC の実行予定時刻（指定なしなら null）が入ります。`jobs` が `nil` なら記録は不完全です。
一括投入と Sidekiq の直接呼び出しは、この Active Job の個別計測の対象外です。

[QueueWorker](../src/equivalence/native/queue_worker.rb) は実際のキューからジョブを取得します。
Rails のテスト環境で、実行時刻が来たジョブを実行可能な状態にしてから、
記録したジョブを `Equivalence::QueueWorker.perform(job)` に渡します。
次に実行できるジョブが指定したものと一致するか確認してから処理します。
Solid Queue のジョブ取得処理か、Sidekiq 8 の内部 API を使うため、更新時に再検証してください。

## 検証手順

Ruby 4.0 と[開発環境](development.ja.md)を使います。キューのテストでは、検証専用の空の Redis を用意し、
`REDIS_URL` に `redis://127.0.0.1:PORT/0` の形式で接続先を設定してください。
実行予定時刻の確認は Redis 内の予約済みジョブ全体が対象です。

```sh
(
  export BUNDLE_GEMFILE=gemfiles/queues.gemfile BUNDLE_FROZEN=true
  bundle install
  bundle exec ruby tests/queues/components.rb
  bundle exec ruby tests/queues/check.rb
)
```

[キューのテスト](../tests/queues/check.rb)では、Redis とメモリ上の SQLite を使い、
投入の中止、ロールバック、予約実行、再試行を検証します。
[各機能のテスト](../tests/queues/components.rb)では、テスト用のメール配信、受信メールの処理、
ディスクへのファイル保存、読み取り、削除、テスト用のメッセージ配信、
Action View を通したリッチテキストの描画を確認します。ブラウザーでの動作、実際のネットワーク配信、
本番の実行スケジュールや別プロセスの処理は個別の観測が必要です。
