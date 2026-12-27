# 生成されたルートと処理の照合

[English](shifter.md) · **日本語** · [目次](README.ja.md)

`shifter app` で全経路を変換したサーバーに対して `equiv inspect-shifter` を使うと、
各ルートに割り当てた処理を確認できます。サーバーの起動、DB への接続、リクエストの送信は行いません。

## 1つのルートで試す

Linux または macOS で [Equivalence CLI](development.ja.md) をインストールします。
`SHIFTER` に、アプリの外にある信頼できるローカルの Shifter 実行ファイルの絶対パスを設定してください。
生成時と同じバージョンで、逆方向の `app` の検査で全ファイルを再生成して確認するものが必要です。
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

## 結果の読み方

Equivalence は非公開の一時ディレクトリに入力をコピーし、変換記録のハッシュ値を確認します。
コピーを対象に、出力先を指定せず逆方向の Shifter を実行します。
Shifter はファイルをメモリ上に再生成して内容を照合します。Equivalence は返された変換計画と、
変換記録、生成された経路表、[ルートの一覧](source.ja.md#ルートの候補を調べる)で検出した宣言を照合します。

- 終了コード **0** なら全経路で候補を1つずつ特定できました。処理番号は生成ごとに決まります。
  元のソースの同一性、実際のリクエストの処理先、挙動の一致までは確認できません。
- 終了コード **2** は証拠不足またはコマンドのエラーです。編集や欠落のある生成物、編集用の
  `project` 出力、未対応の宣言、重複したパターン、検証の失敗は `unknown` となり、候補は返しません。
  引数や出力のエラーではレポートを作れないことがあります。

検査中に変更のないディレクトリを使い、通常のファイルとディレクトリだけを入れてください。
シンボリックリンク、128件を超えるファイルとディレクトリ、5階層より深いディレクトリ、
4 MiB を超えるファイル、合計 32 MiB を超える入力、4,096件を超える経路は対象外です。
Shifter の制限時間は30秒です。一時ディレクトリは入力の外に置いてください。
実際の挙動には[実行結果の比較](runtime.ja.md)を使います。
