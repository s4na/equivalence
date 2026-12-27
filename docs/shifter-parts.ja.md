# 変換した部品を個別に比較する

[English](shifter-parts.md) · **日本語** · [目次](README.ja.md)

部分変換では、経路の処理が未実装でも、変換済みのライブラリを単独で使える場合があります。
`equiv traces` で部品ごとに実行記録を比較できます。コマンドは保存済みの記録を読み、
部品を実行することはありません。サーバー全体を変換した場合は
[経路と処理の照合](shifter.ja.md)も行ってください。

## 記録する内容を決める

1. 元の実装と変換先の実装を、管理下にある別々のテスト環境で呼び出します。
   合成した入力、DB の初期状態、テスト用の代替処理を揃え、両側で同じケース名を使います。
2. `actions` に入力、返り値、例外を分けて記録します。値がないと確認できた場合は
   JSON の `null` を使い、未記録の項目は省きます。表示用の JSON で書式を問わない場合は、
   パースした値を比較します。副作用の順序が重要な部品ではフックの呼び出しを順番に記録し、
   呼び出しがないことを確認できた場合は `[]` にします。
3. 書き込みでは、コミット後の行を一定の順序で `sqlite` にも記録します。
   処理が成功して件数が合っていても、保存した値が違う場合があります。
   必要なケースと必須項目の一覧は実行記録とは別に用意し、3つのファイルを非公開で保管してください。

## 保存した値の違いを検出する

[CLI](development.ja.md) をインストールしてください。この例では表示用の JSON を返す処理と
更新処理の記録を合成しました。更新件数は同じですが、変換先は `2` のところに `3` を保存しています。

```sh
cases=$(mktemp -d)
cat > "$cases/original.json" <<'JSON'
{
  "render": {"actions": {"input": 0, "result": [], "exception": null}},
  "update": {
    "actions": {"input": 2, "result": 1, "exception": null, "hooks": ["check", "save"]},
    "sqlite": [[1, 2]]
  }
}
JSON
cat > "$cases/translated.json" <<'JSON'
{
  "render": {"actions": {"input": 0, "result": [], "exception": null}},
  "update": {
    "actions": {"input": 2, "result": 1, "exception": null, "hooks": ["check", "save"]},
    "sqlite": [[1, 3]]
  }
}
JSON
cat > "$cases/required.json" <<'JSON'
{
  "render": ["/actions/input", "/actions/result", "/actions/exception"],
  "update": ["/actions/input", "/actions/result", "/actions/exception", "/actions/hooks", "sqlite"]
}
JSON
equiv traces --left "$cases/original.json" --right "$cases/translated.json" \
  --requirements "$cases/required.json"
```

終了コードは **1** です。`actions` は2件とも一致し、`sqlite` は1件の差を報告します。
`translated.json` の `[[1, 3]]` を `[[1, 2]]` に修正して最後のコマンドを再実行すると
終了コードは **0** になります。次はすべてのケースでフックの記録を必須にします。

```sh
equiv traces --left "$cases/original.json" --right "$cases/translated.json" \
  --requirements "$cases/required.json" --require-field /actions/hooks
```

終了コードは **2** です。表示用の処理では両方ともフックを記録していないため、
`actions` の1件が `unknown` になります。両方の記録から更新ケースを丸ごと削除しても、
そのケースの必須項目は `unknown` として残ります。
JSON ポインターと判定の優先順位は[項目を必須にする方法](runtime.ja.md#項目を指定して記録漏れを検出する)を参照してください。

記録の一致を確認できる範囲は指定したケースに限られます。認可、HTTP の処理先、
トランザクションの範囲、他の部品との連携は別途確認してください。
