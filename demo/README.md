# Run the Rails and Go store demo

**English** · [日本語](README.ja.md) · [Project overview](../README.md) · [Guides](../docs/README.md)

From the repository root, start both apps with MySQL, Redis and OpenSearch.

```sh
docker compose up --build --wait
```

Open [the store](http://127.0.0.1:8080/) and select **A5**, **Grid** and
**In stock**. Only Grid Notebook matches all three conditions. Add it to
the cart and apply `SAVE10`. Choose **Inspect** to compare both responses.

Stop the store with `docker compose stop` when you finish. Your cart is saved.

## Look inside a request

With the store running, [set up Python](../docs/compare.md#try-the-synthetic-examples)
and run the commands below. This test briefly changes a price. Use a fresh
demo with no other visitors.

```sh
python demo/check_flow.py --out reports/flows --mutations
equiv flows --left reports/flows/rails.json --right reports/flows/go.json
```

Open `reports/flows/index.html` to see what changes when you change one input.
The [full guide](../docs/store.md#compare-request-flows) shows how to spot
a missing price update even when both stores show the same amount.
