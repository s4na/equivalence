# 整数を1つ受け取る関数を比較する

[English](functions.md) · **日本語** · [目次](README.ja.md)

`equiv compare-functions` は、整数を1つ受け取る Go と Ruby の関数を比較します。
対象ファイルを取り込んだり、コンパイルしたり、実行したりせずにソースを読みます。
HTTP の処理には[エンドポイントの比較](compare.ja.md)を使います。

## 答えが変わる境界を見つける

[CLI](development.ja.md) をインストールして、次の関数で試してください。

```sh
work=$(mktemp -d)
cat > "$work/calc.go" <<'GO'
package main
func increment(x int) int { return x + 1 }
func ready(x int) bool { return x >= 8 }
GO
cat > "$work/calc.rb" <<'RUBY'
def increment(value)
  value + 1
end
def ready(value)
  value > 8
end
RUBY

equiv compare-functions --left "$work/calc.go" --right "$work/calc.rb" \
  --function increment --input-bits 32
```

`{"equivalent": 1}` と表示され、終了コードは **0** になります。
符号付き32ビットの入力に 1 を足しても、Go の演算に使う64ビットの範囲に収まります。
次は両方の関数を、符号付き64ビットの入力全域で調べます。

```sh
equiv compare-functions --left "$work/calc.go" --right "$work/calc.rb" \
  --json "$work/results.json"
```

`{"different": 2}` と表示され、終了コードは **1** になります。
非公開で保管したレポートの `witness.argument` に関数ごとの反例が出ます。
`8` では条件を満たすかどうかが違います。`9223372036854775807` に 1 を足すと、
Go では符号付き64ビットの最小値に戻り、Ruby では次の正の整数になります。

名前を複数指定するには `--function` を繰り返します。省略すると、どちらか一方にでも
定義された名前をすべて比較します。往復変換では、元の実装と変換後、変換後と復元後を
それぞれ比較してください。元の実装と復元後も直接比較します。この2つが一致しても、
途中の実装だけ結果が異なる場合があります。レポートの出力先は毎回新しくしてください。

## Python から使う

上の2ファイルがあるディレクトリで実行します。

```python
from equivalence import compare_functions

report = compare_functions("calc.go", "calc.rb", ["ready"], input_bits=32)
assert report["functions"][0]["witness"] == {"argument": 8}
```

## 確認できる範囲

- 単独で解釈できる正しい UTF-8 のソースを使います。Go は `package main` で
  `int` を1つ受け取り `int` か `bool` を返す関数、Ruby は位置引数が1つの
  トップレベルのメソッドが対象です。Ruby では `def adjust(x) = -x` のように
  1行で定義できます。名前は英小文字で始め、半角英数字と
  アンダースコアだけを使います。
- 式を1つ書くか、`if` と `else` の各分岐に結果を1つずつ書きます。Go では明示的に
  `return` を使います。10進整数、真偽値、括弧、`+`、`-`、`*`、比較、真偽値の
  `!`、`&&`、`||` に対応します。演算子は標準の動作を前提とします。呼び出し、代入、
  除算、剰余、Ruby で真偽値以外の値を条件にする書き方は対象外です。
- 入力は既定で64ビットです。`--input-bits 32` で変わるのは入力範囲だけです。
  Go の `int` は条件式を含めて各演算でオーバーフローする場合があります。
  Ruby の整数は64ビットを超えても値を保持します。整数と真偽値は区別します。
- 通常のファイルを使い、1ファイル 1 MiB、宣言は1〜64個、関数ごとの構文ノードは
  512個、10進整数は31桁までです。Go の型が決まる前の定数式は、途中の値の
  絶対値が127ビットに収まるものを扱います。
- 関数の欠落、未対応の構文、重複定義、証明できない場合は `unknown`、終了コードは
  **2** です。他の関数で差が出ればそちらが優先されます。ファイル全体の読み取りで
  エラーがあると、どの関数も比較できないことがあります。
