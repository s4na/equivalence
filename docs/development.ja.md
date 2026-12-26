# 開発環境とテスト

[English](development.md) · **日本語** · [目次](README.ja.md) · [概要](../README.ja.md)

変更に関係するテストをローカルで実行し、関連するコミットはまとめてプッシュしてください。
[CI](../.github/workflows/ci.yml) はレビュー可能な PR の最新版を検証します。
変更が日英の README、`docs/` 内の Markdown、`AGENTS.md`、`PLAN.md` に限られる場合は、[README の検査](../.github/workflows/readmes.yml)だけを実行します。
コードの変更を含む場合は、README の検査とほかの検証を並列で実行します。
マージ後の再実行はありません。全項目を手動で検証するには **Actions → CI → Run workflow** を選びます。

```sh
python -m pip install -e '.[visual]' ruff==0.17.8
bundle install
go install github.com/rhysd/actionlint/cmd/actionlint@v1.7.12
make lint
make test
make mutations
bundle exec make integration
```

CI の主要なジョブでは Python 3.11、Go 1.26、Ruby 4.0 を使います。actionlint を実行できるように、Go が実行ファイルをインストールするディレクトリを `PATH` に追加してください。

結合テストでは、Rack と Go の ServeMux をそれぞれプロセス内で実行します。ポートを開いてリクエストを待ち受けることはありません。期待したレスポンスと自動生成した境界値のケースを確認し、一時コピーで価格、上限値、エラー時のステータスと本文を変更します。差が出る入力例はすべて、Rails と Go の実際のリクエスト処理でも差を再現できる必要があります。Ruby で実行時にメソッドを上書きした場合と、Go で未対応の副作用がある場合も検証します。

[動的な呼び出しのテスト](../tests/integration/test_dispatch.py)では、観測後にソースを変更します。
CI の別ジョブで [HTTP と SMTP の実配信](delivery.ja.md)、[MySQL と合わせた記録](../tests/probes/receipts.py)、
[強制終了からの再開](batches.ja.md)も確認します。

`make mutations` は、まず変更前のコピーで[ルート、ソースの検出精度、Rails、バッチ、並行ジョブ、外部サービス、算術のテスト](../tests/mutations)を実行します。
続いて式を1か所ずつ変更し、それぞれの変更をテストのアサーションで検出できるか確認します。
変更箇所が見つからない場合や、テストの異常終了、スキップ、タイムアウトが起きた場合も CI は失敗します。
対象は一覧に登録した変更です。CI ではテスト一式を名前順に並べて交互に振り分け、
`python scripts/check_mutations.py --shard 1` と `python scripts/check_mutations.py --shard 2`
を並列に実行します。手元で `make mutations` を実行すると両方を検証できます。

## Ruby と Rails の互換性

CI では[保守対象の Ruby](https://www.ruby-lang.org/en/downloads/branches/) 3.3、3.4、4.0、4.1 のそれぞれで、
[セキュリティ修正を受けられる Rails](https://rubyonrails.org/maintenance) の
[8.0.5.2](../gemfiles/rails_8_0.gemfile) と [8.1.4.1](../gemfiles/rails_8_1.gemfile) を検証します。
Python パッケージをインストールしたら、使う Ruby を `PATH` で選び、Bundler 4.0.20 でリポジトリのルートから実行してください。

```sh
make ruby-compat
```

Prism でオフラインの構文解析を確認し、テスト用にバージョンを固定した2組の gem をインストールします。
それぞれで Rails にリクエストを送り、メモリ上の SQLite を使って、パスとクエリの優先順位、値の変換、SQL に渡す値、
保存と取り消し、処理を途中で止めた場合の応答、JSON の内容を確認します。
Rails 8.1 の環境から 8.0 のアプリを起動し、リクエストの実行とルートの確認ができることも検証します。
Rails 8.0 は JSON の生成時に `json` 3 系で廃止されたオプションを使うため、8.0 のテスト環境だけ 2 系に固定しています。
MySQL、Redis、OpenSearch は別の[ストアデモ](../demo/README.ja.md)で Ruby 4.0 と Rails 8.1 を使って検証します。

各組み合わせでコールバックの実行と Active Support の通知も確認します。
[キューと各機能のテスト](rails.ja.md)は Ruby 4.0 と Rails 8.1 の組み合わせで別途実行します。
[MySQL の検証](../tests/probes/check.py)の `recovery` では、分割件数の違い、最後の端数の取りこぼし、
二重処理、コミット後のコールバックを飛ばす更新を含めて[バッチの再開](batches.ja.md)を確かめます。

## 証明

[lean-toolchain](../lean-toolchain) に指定した Lean 4.22.0 を `PATH` に追加すると、
`make lean` で [実装が生成する式](../scripts/check_lean.py) を CI と同じ方法で検証できます。
CLI の利用に Lean は不要です。検証範囲は次のとおりです。

- 四則演算の任意の整数結果を 8・16・32・64 ビットの[符号付き整数に変換する規則](../proofs/SignedWrap.lean)
- 任意の整数の加減乗算と6種類の比較、論理積と論理和
- Ruby と Go の[整数の除算と剰余](../proofs/Division.lean)。Ruby は負の無限大の方向に、Go はゼロの方向に商を丸めます。
  CI では、任意の整数を 1、−1、3、−3 で割る場合に実装が生成する式に、一般の除数についての証明を適用します。
- 加減乗算の[結果が取り得る範囲](../proofs/Bounds.lean)。CI では各ビット幅で、符号付き整数の範囲に収まる場合と範囲を超える場合の式を検証します。
- [複数の観測結果をまとめて競合を判定する条件](../proofs/JointOutcome.lean)。すべての直列順序で少なくとも1項目が異なる場合に限り、競合と判定します。
  CI では、ジョブが2件と3件のときに、実装がすべての順序を2回ずつ生成することも検証します。
- 任意の正解付きデータに対する[集計規則](../proofs/Scoring.lean)。各項目が6つの分類のいずれか1つに入り、各指標の分母が対象件数と一致し、判定を未判定に変えても再現率が上がらないことを検証します。
- [バッチの再開](../proofs/Recovery.lean)。コミットしたキーの記録が正しければ、中断までと再開後を合わせて対象の各キーが1回だけ現れ、対象外のキーや再配信時の追加処理がないことを検証します。CI では Python の判定と136例で照合します。
- [実行時の証拠](../proofs/RuntimeEvidence.lean)。動的な呼び出し先の特定には観測が必要です。
  受信数が期待値を超えると、その後に受信を重ねても超過は消えません。
  停止時の状態を確認でき、全体で各キーを1回だけ処理したなら、書き込み中だったキーは再開後に1回処理されます。
  CI で Python の判定と Lean を180例で照合します。
- [キャッシュへの補充が遅れた場合](../proofs/CacheSchedule.lean)を、読み手1件、コミット1回、失効1回以上の条件で検証します。
  古い値が残るのは、初期状態が空で、コミット前に読み、最後の失効後に補充した場合に限ります。
  Z3 で初期状態2種類と再試行の有無を含む32通りを列挙し、最終状態の観測値3種類をそれぞれ Lean で照合します。
  独立したモデルは Quint 0.35.1 で `quint test proofs/CacheSchedules.qnt --backend=typescript` を実行して検証できます。

証明は観測結果が正しくそろっていることを前提にします。構文解析、ドライバーの動作、実際の実行順、アプリ全体の等価性は対象外です。

## 変更を公開するとき

README や手順書を変更したら、日英の両方を同じ PR で更新します。
`make lint-readmes BASE=origin/main` で、同時更新、言語切り替え、コマンド例、リポジトリ内のリンクを検査します。
手順や注意点が日英で一致するかはレビューで確認します。

公開する変更には、検証用に作成した架空の例だけを使ってください。公開時のルールは [AGENTS.md](../AGENTS.md) に記載しています。コードは [MIT ライセンス](../LICENSE) で配布しています。
