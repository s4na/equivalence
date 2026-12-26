# MySQL、Redis、OpenSearch の処理を比較する

[English](record.md) · **日本語** · [目次](README.ja.md) · [概要](../README.ja.md)

- [MySQL の処理を記録する](#mysql-の処理を記録する)
- [手元のテスト用アプリを接続する](#手元のテスト用アプリを接続する)
- [SQL を計測せずに応答と保存結果を比較する](#sql-を計測せずに応答と保存結果を比較する)
- [項目ごとの値の範囲からリクエストを生成する](#項目ごとの値の範囲からリクエストを生成する)
- [検証専用の MySQL の複製でデータの影響を調べる](#検証専用の-mysql-の複製でデータの影響を調べる)
- [Redis と OpenSearch の通信を記録する](#redis-と-opensearch-の通信を記録する)
- [サービス間の処理順と計測漏れを確認する](#サービス間の処理順と計測漏れを確認する)
- [既知の差で検出精度を測る](#既知の差で検出精度を測る)

## MySQL の処理を記録する

成功レスポンスが返っても、更新がロールバックされている場合があります。`equiv record` は**リクエストごとに** MySQL へ別の接続を開き、処理の前後でどの行が変わったかを調べます。ロックやトランザクションの開始・終了を含め、SQL の実行順も記録します。両アプリの記録は `equiv flows` でオフライン比較できます。

パッケージをインストールし、[デモの手順](../demo/README.ja.md)で Compose を起動してから[検証スクリプト](../tests/probes/check.py)を実行してください。スクリプトが一時的なデータベースとユーザーを作成します。ストアとは別のルート、テーブル、処理を持つ小さなアプリで、ロールバック、余分なロック、条件順の入れ替えを検証します。1行だけ変更すると、同じ値を返していた2つの集計を区別できることも確認します。
Rails と Go の片方ずつに変更を加え、子ジョブや単独のバッチを含む33ケース、計146項目を採点します。別の試行では記録を意図的に欠落させます。

```sh
python tests/probes/check.py
```

### 手元のテスト用アプリを接続する

1. 同じテストデータを複製し、アプリごとに独立した環境を用意します。MySQL 8 の InnoDB を使い、各テーブルに主キーを設定してください。テーブル名と列名には英数字とアンダースコアを使い、各テーブルは1万行以内に収めます。比較用の接続には全テーブルの SELECT 権限が必要です。検証中は外部からの書き込みやスキーマ変更を避け、非同期処理は `--worker` で追うか、完了を待ってから結果を出力します。
2. 信頼できるテスト用のプログラムを用意します。標準入力から JSON を1行ずつ読み、リクエストを実行するたびに結果を JSON で1行出力してフラッシュします。結果には `status` と `body` を持つ `http` と、`{"sql":"…","args":[]}` を実行順に並べた `sql` 配列を含めます。記録できなかった箇所は層名をキーにして `issues` に書きます。[Rails の例](../tests/probes/probe.rb)では `Equivalence::SQLTrace.capture`、[Go の例](../tests/probes/main.go)では `sqltrace.Wrap` と `Capture` を使います。専用プロセスで同期的に実行し、Go では取得したコンテキストをすべての DB 呼び出しに渡してください。
3. `cases.json` に `{"counts":{"method":"GET","path":"/counts/7"}}` のようにケース名と入力を書きます。以下は手元のプログラムと MySQL クライアントに合わせて書き換える例です。コマンドはシェルを介さず実行します。認証情報は引数に含めず、記録は非公開にしてください。出力先には毎回新しいファイルを指定します。

```sh
equiv record --requests cases.json --driver './test-driver' \
  --database 'mysql -BNr sample' \
  --variant './test-driver --fixture changed' 'mysql -BNr changed' \
  --out reports/left.json
```

もう一方のアプリでも別のデータベースに同じ初期データと変更を用意し、`reports/right.json` に記録します。

```sh
equiv flows --left reports/left.json --right reports/right.json \
  --html reports/comparison.html
```

読み取り専用の GET では、**1セルの値か1行の有無だけ**を変えた複製を `--variant` で複数指定できます。
アプリと読み取り用の接続は同じ複製に向けてください。書き込みを伴う場合はこのオプションを省きます。
各条件で GET を2回実行し、結果が安定しているか確認します。`sources` には各試行で観測したすべての層が残ります。
ドライバーが `params`、`redis`、`search`、`assembly`、`links` を返せば、これらも比較します。
HTTP の変化は `paths`、層ごとの変化は `influence` で確認できます。

[SQL の解析処理](../src/equivalence/sql.py)は、テーブルの別名や安全に並べ替えられる `AND` 条件を正規化します。
並べ替えで列の位置を表す整数とバインドした定数を区別し、UPDATE の修飾子と更新対象も残します。
[ストアの比較処理](../demo/store_sql.py)が読み取りをまとめても、`order` にはトランザクション中やロック後の読み取りが個別に残ります。
データの取得方法が違うと、応答と保存結果が同じでも SQL に差が出る場合があります。

リクエスト、MySQL の比較方法、初期データを揃えてください。一部の検証ができなくても、ほかの層や試行で確認した差は残ります。
たとえば追加の試行条件が揃わず `sources` が未判定でも、通常の応答が 200 と 404 に分かれれば `different` です。
差が見つからず観測に漏れがある場合は `unknown` です。入力の不備や記録の失敗時は終了コード 2 を返します。
キャッシュの値、ジョブの引数、検索結果、DB の記録を含むファイルは非公開にしてください。

### 同じケースで配信を確認する

両側の `record --requests` または `record --batches` に `--deliveries expected.json` を加えます。
`--variant` と `--explore` は外してください。全ケースの名前に[期待する配信の一覧](delivery.ja.md)を対応させます。
例えば `{"counts":[]}` は、counts で何も届かないことを確かめます。出力先は毎回変えてください。

ケースごとに新しいプロセスと隔離した受信先を用意します。[ドライバーの手順](delivery.ja.md#ドライバーをつなぐ)に従い、
最初のドライバーが計測前に2種類の確認用データを1回ずつ送ります。
子ジョブを含む**すべての応答**で、送信の完了を待ってから最上位の `delivery` に完了報告を入れます。
キューに入れたジョブは同じ受信先を使うワーカーで最後まで処理してください。最後の応答で観測を締め切ります。
受信結果にはハッシュ値と件数が残ります。記録全体を非公開で保管してください。

`flows` に `--require-layer delivery` を加えます。どちらのコマンドも配信の違反が確定したら 1、
確定した差がなく証拠が不足したら 2 を返します。SMTP の受信結果が期待どおりで、
ケース内の Action Mailer の処理件数と配信件数が受信件数に合う場合に限り、その通知を確認済みと扱えます。
ほかの副作用、失敗、配信の無効化は引き続き確認が必要です。
[一連の検証例](../tests/probes/receipts.py)では、同じ HTTP 応答でメールが届く場合、欠ける場合、完了後に届く場合を試しています。

### SQL を計測せずに応答と保存結果を比較する

SQLite などでアプリとは別の接続から行を読み取れる場合は、`http+state` を使えます。
リクエストの前とトランザクションの終了後に、対象テーブルの全行を同じキーで読み取ります。
空のテーブルも `{}` として含めてください。[SQLite のテスト](../tests/integration/test_snapshot_cli.py)では、
応答が同じでも片側だけが更新を取り消したことを検出します。

```python
from equivalence.snapshots import evidence

scope = {"bins": ["units"]}
before = {"bins": {"a": {"units": 4}}}
after = {"bins": {"a": {"units": 3}}}
cases = {
    "reserve": {
        **evidence(scope, before, after),
        "request": {"method": "POST", "path": "/reserve", "body": {"units": 1}},
        "selection": "full-body-v1",
        "http": {"status": 204, "body": None},
    }
}
```

各アプリの `cases` を JSON に保存し、
`equiv flows --left reports/left.json --right reports/right.json` で比較します。
リクエスト、初期データ、テーブル、列を揃えてください。応答の一部やヘッダーを選ぶ場合は、
比較する範囲と版を示す共通の名前を `selection` に指定します。任意の `http.headers` には、
文字列または順序を保った文字列の配列を渡します。ヘッダー名の大文字と小文字は区別しません。
比較範囲や初期データのハッシュが異なると `unknown` になります。観測漏れは層ごとに `issues` に記録します。
全行の取得と比較範囲の統一は計測側で行います。保存結果が同じでも、途中の書き込みの有無は分かりません。
SQL、実行順序、キャッシュ、ジョブは別途計測してください。

### 項目ごとの値の範囲からリクエストを生成する

次の例を `domains.json` に保存します。出力先には新しいファイルを指定してください。

```json
{
  "request": {"method": "GET", "path": "/counts/{group}"},
  "path": {"group": {"type": "integer", "min": 1, "max": 9, "value": 7}},
  "query": {"active": {"type": "integer", "min": 0, "max": 1, "value": 1}},
  "max_cases": 16
}
```

```sh
equiv generate --spec domains.json --out cases.json
```

両アプリで同じ入力を使います。基準のリクエスト、1項目だけ変えたケース、2項目を同時に変えたケースの順に、指定した上限まで生成します。
整数の境界値とその前後、不正値、項目の省略、同じクエリキーを2回指定して値の順序を入れ替えるケース、JSON の null を含みます。
`path`、`query`、1階層の `body` に、`integer`、`boolean`、`string`、`enum`（文字列の配列 `values` が必要）を指定できます。
JSON の本文は文字列として `data` に入ります。最大32項目まで指定できます。
生成件数は既定で256件、最大4,096件です。基準と1項目ずつの変更がすべて収まる件数を指定します。組み合わせを網羅するものではありません。

```sh
equiv flows --left reports/left.json --right reports/right.json \
  --baseline "0000 baseline" --html reports/inputs.html
```

HTML と JSON のレポートで、基準のケースから変わった箇所をアプリごとに確認できます。SQL の引数やレスポンスの項目も対象です。
各リクエストの前に初期データを揃え、キャッシュを初期化してください。観測された変化だけで因果関係を断定することはできません。

### 検証専用の MySQL の複製でデータの影響を調べる

読み取り専用の GET では、`--explore` で検証用の変更を自動生成できます。元のデータベースと名前が異なる、破棄できる複製を用意します。
スキーマとデータを揃え、トリガーや並行書き込みのない環境を使ってください。
アプリの接続は読み取り専用にします。記録用の接続には、**複製の対象列に限って** UPDATE 権限を付与します。
`counts.json` には、件数が変わると応答も変わるはずのリクエストだけを指定します。

```sh
equiv record --requests counts.json --driver ./test-driver \
  --database "mysql -BNr sample" \
  --explore "./test-driver --fixture trial" "mysql -BNr trial" \
  --column visits.active --max-trials 8 --require-source /body/count \
  --out reports/sources.json
```

テーブル、列、主キー、行の情報と、変更前の実行結果を照合します。
キーに含まれない整数型か文字列型の列を指定します。指定した列を順に試し、1回につき1セルだけ変えます。試行ごとに値を戻し、元のデータと照合します。
既定で16回、最大128回試します。途中で中断した場合は複製を破棄してください。
確認できるのは試した値の影響に限られます。`--require-source` には HTTP の JSON Pointer を複数指定できます。
一度も変わらなかった項目があれば、参照元は未判定になります。

### Redis と OpenSearch の通信を記録する

ドライバーとワーカーに渡される `EQUIV_REDIS_URL` と `EQUIV_SEARCH_URL` にアプリから接続してください。
記録中だけローカルで通信を中継します。次の例のポートは、同じホストで動く検証専用サービスの接続先です。
[カタログのドライバー](../tests/services/wire_driver.py)に接続例があります。

```sh
equiv record --requests search.json --driver ./test-driver \
  --database "mysql -BNr sample" --redis-port 16379 --search-port 19200 \
  --out reports/services.json
```

環境ごとにサービスを分け、基準、追加の試行の順に別々のポートを指定します。
[中継処理](../src/equivalence/services.py)は、対応する Redis コマンド、引数、有効期限、応答と、OpenSearch の JSON リクエストと結果を記録します。
検索結果の最上位の `took` は比較から除きます。認証のないローカルのサービスを使い、通信は直列に実行します。
JSON は圧縮せず、リクエストの長さを明示します。フレームや本文の上限は 4 MiB です。
未対応の通信、同じサービスへの並行呼び出し、指定したサービスの呼び出しを一度も観測できなかったケースは未判定になります。
繰り返し実行する際はサービスの状態も揃えてください。

### サービス間の処理順と計測漏れを確認する

MySQL のコミット前にキャッシュを削除すると、別のリクエストが古い値をキャッシュに書き戻すことがあります。
コミット後に削除した場合と区別するには、サービスのポートを1つ以上指定し、`--timeline` を付けます。
ドライバー、ワーカー、中継処理は同じループバックアドレスで通信できる環境で動かし、DB の呼び出しは直列に実行します。

```sh
equiv record --requests writes.json --driver ./test-driver \
  --database "mysql -BNr sample" --redis-port 16379 --timeline \
  --out reports/write-left.json
```

付属の Rails・Go の SQL 計測処理は、SQL を実行するたびに `EQUIV_SQL_EVENTS` の接続先へ順番を通知します。
[独自ドライバー](../tests/services/update_driver.py)を使う場合も、各 SQL の実行後にこのアドレスへ新しい TCP 接続を開きます。
`SQL 0\n`、`SQL 1\n` の順で送り、その都度 `OK\n` を受け取ってから次の処理へ進みます。
リクエストごと、ジョブごとに0から数えます。`timeline` では SQL、Redis、検索の呼び出し順を確認できます。
ワーカーの実行順は `jobs` に残ります。通知の欠落や処理の重なりを検出した場合、順序は未判定です。
並行する DB 処理や通知されなかった処理の順番は復元できません。

もう一方のアプリにも同じ入力と独立したデータを用意して記録します。
両方のアプリで同じ計測を省いてしまった場合も分かるように、比較に必要な層を指定します。

```sh
equiv flows --left reports/write-left.json --right reports/write-right.json \
  --require-layer redis --require-layer timeline \
  --html reports/writes.html --json reports/writes.json
```

ケースごとに必要な層が違う場合は、`{"write":["redis","timeline"],"listing":["search"]}` のように書いたファイルを
`--requirements file.json` で指定します。必要なケースや記録が欠けていれば `unknown` です。
レポートには、必須にしていない層も含めて両側で記録されなかった層が表示されます。確認できた差は優先して報告します。

確認の優先度を決めるときは `impact` を参照してください。
`behavior` は応答、保存結果、外部への呼び出し、処理順、ジョブ、データを変えた試行に差がある場合です。
`implementation` は観測した結果が一致し、入力の加工、応答の組み立て、参照元の記録や SELECT 文だけが異なる場合です。
絞り込み条件の変更が不具合につながる場合もあるため、別の入力やデータでも確認してください。
どちらも判定は `different` で、終了コードは 1 です。

### 既知の差で検出精度を測る

比較結果とは独立に、ケースごとの正解を用意します。キャッシュの削除順だけを意図的に変えた例では、
次の内容を `labels.json` に保存します。

```json
{"write":{"http":"match","state":"match","timeline":"different"}}
```

```sh
equiv flows --left reports/write-left.json --right reports/write-right.json \
  --expected labels.json --json reports/scores.json
```

各ケースに少なくとも1つ正解を指定します。正解を付けた層は比較時に必須になります。
ケースと層の組み合わせを1件と数え、全体と層ごとに適合率、再現率、誤検出率、未判定率を分子・分母とともに表示します。
誤検出率は FP / (FP + TN) で計算します。
検出すべき差を判定できなかった場合も再現率は下がります。分母が0のとき、値は null です。
計測漏れや判定の誤りは `accuracy.mistakes` で確認できます。差を検出した場合や、正解と異なる確定判定を返した場合の終了コードは 1 です。
未判定だけが残る場合は 2 です。
