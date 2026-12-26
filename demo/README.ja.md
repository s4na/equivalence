# Rails と Go のストアを試す

[English](README.md) · **日本語** · [プロジェクト概要](../README.ja.md) · [目次](../docs/README.ja.md)

このフォルダの一つ上（リポジトリのルート）で次のコマンドを実行し、両アプリと MySQL、Redis、OpenSearch を起動します。

```sh
docker compose up --build --wait
```

1. [ストア](http://127.0.0.1:8080/)を開き、**A5**、**Grid**、**In stock** を選びます。3つの条件をすべて満たすのは Grid Notebook だけです。
2. Grid Notebook をカートに入れ、クーポン `SAVE10` を適用します。
3. **Inspect** を選び、Rails と Go のレスポンスを見比べます。

終わったら `docker compose stop` で停止します。カートの中身は残ります。

## もっと詳しく比べるには

お店を動かしたまま、[Python の準備](../docs/compare.ja.md#サンプルコードを比較する)を済ませて次のコマンドを実行します。
テストでは商品の価格を一時的に変えます。ほかの人が使っていない、初期状態のお店で試してください。

```sh
python demo/check_flow.py --out reports/flows --mutations
equiv flows --left reports/flows/rails.json --right reports/flows/go.json
```

`reports/flows/index.html` を開くと、入力を一つ変えたときにどの答えが変わるかを確認できます。
[詳しい手順](../docs/store.ja.md#リクエストの処理を比較する)では、同じ金額が画面に出ても、片方だけ価格を保存できていない場合を調べます。
