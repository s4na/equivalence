# Compare two stationery stores

**English** · [日本語](store.ja.md) · [Guides](README.md) · [Overview](../README.md)

The storefront sends each API request to both Rails and Go. **Inspect** shows
the two HTTP statuses and JSON bodies, with the search cache headers alongside.
A match covers that response. It says nothing about unobserved side effects.

[Start the demo](#start-the-demo) · [API reference](#call-the-apis) · [Compare HTTP](#repeat-the-comparison) · [Trace requests](#compare-request-flows) · [Check known differences](#check-known-differences)

## Start the demo

Run from the repository root with Docker Compose support for `--wait` and
`build.additional_contexts`.
The first run builds both applications and downloads the service images.

```sh
docker compose up --build --wait
```

Open [the store](http://127.0.0.1:8080/). Try these steps on a fresh project.

1. Search for `notebook` and choose **Price ↑**. The three prices should be
   ¥630, ¥980 and ¥1,250. Pick **A5** and **Grid**. Two products match.
   Enable **In stock** and only Grid Notebook remains. Field Notebook has
   A5 paper and grid paper in stock, but no stock of the A5 grid variant.
2. Choose **Clear all**, open **Field Notebook** and mark it as a favorite.
   Switch from **Standard** to **Gold**. The same search results should no
   longer show your favorite. The two members have separate carts too.
3. Switch back to **Standard** and add four Field Notebooks. The ¥5,000
   subtotal qualifies for free shipping. With ¥500 tax, the total is ¥5,500.
4. Apply **SAVE10**. The discounted subtotal drops to ¥4,500. Shipping now
   costs ¥500 and tax drops to ¥450. Open **Inspect** to compare the ¥5,450
   totals and the individual amounts.

Each amount is in whole yen. Gold members receive 5% off first. SAVE10
deducts 10% of the remaining subtotal, capped at ¥500. Each discount and
the 10% tax round down. An empty cart costs nothing. The demo ends at a
quote. It does not place orders or reserve stock.

Stop the services with `docker compose stop`. MySQL keeps favorites, carts
and prices. This version uses new catalog volumes. If you ran the earlier
demo with a shared index, its previous MySQL volumes remain untouched.
If the port or subnet is in use, set `STORE_PORT` or `STORE_SUBNET` to an
available port or subnet before starting. Keep the same settings for checks
and subsequent Compose commands. To use new fixtures without discarding
saved data, stop the old project, choose an unused subnet and start a fresh
project with `docker compose -p fresh-store up --build --wait`. Use the same
`-p fresh-store` flag when stopping it.

## How the data flows

[Setup](../demo/setup/seed.py) generates local database passwords and installs
[one fixture](../demo/setup/schema.sql) in separate MySQL databases. The fixture
contains nine products with twelve variants. There is an independent
OpenSearch index, indexing process and Redis database per app.

1. On a cache miss, OpenSearch matches all size, ruling and stock filters
   against **one variant**. It ranks products before pagination. ID breaks
   price ties. Each API caches the ordered IDs and total for 60 seconds.
2. On both hits and misses, [Rails](../demo/rails/app) preloads associations and
   counts reviews in groups. [Go](../demo/go) joins products, brands and variants
   with pre-aggregated counts. Both rebuild the page in search order and
   load favorites for the caller. Cards show all variants. An explicit
   engraving setting overrides the brand default, even when false.
3. A price edit locks the catalog state and commits the price and revision
   together. Sending the same price again leaves the revision unchanged.
   Details and quotes read the committed price immediately.
4. Each [worker](../demo/go/cmd/indexer) polls for pending revisions and publishes
   a consistent MySQL snapshot. Rapid edits can share a single bulk write.
   External document versions protect against late retries. The worker
   advances `published` only after OpenSearch refreshes the index. That
   switches the Redis cache key for every search. Old keys expire naturally.

While `published` trails `revision`, a page can show new prices in the old
order. Wait for equality before comparing the final order. Both workers use
the same implementation. The demo tests how the two APIs drive it.

Only the web server publishes a port, bound to loopback. OpenSearch security
is disabled for this local demo. The member header selects a fixture without
authentication. Keep the stack private and use only synthetic data.

## Call the APIs

Prefix the following paths with `/rails` or `/go`. The two product endpoints
accept guests. For member requests, send `X-Member-Id: 1` for Standard or
`X-Member-Id: 2` for Gold.

| Method and path | Behavior |
| --- | --- |
| `GET /products?q=notebook&category=paper&page=1&per_page=3` | Match words in a product name, filter by category and paginate. |
| `GET /products/1` | Show stock, reviews, related product IDs and favorite status. |
| `PUT /favorites/1`, `DELETE /favorites/1` | Add or remove a favorite. |
| `GET /cart` | Read the selected member's items and subtotal. |
| `PUT /cart/items/1` | Set an absolute quantity with `Content-Type: application/json` and `{"quantity":4}`. |
| `DELETE /cart/items/1` | Remove the item. |
| `GET /quote`, `GET /quote?coupon=SAVE10` | Price the current cart with or without a coupon. |
| `GET /prices` | Read the saved and published catalog revisions as editor 5. |
| `PUT /prices/1` | Set a price in whole yen (1–100,000) as editor 5 with JSON `{"price":600}`. |

Use `sort=id`, `sort=price_asc` or `sort=price_desc`. Combine any of
`size=A5` or `B5`, `ruling=grid` or `plain`, and `in_stock=1`.
A cart line uses the total stock of a product. It does not select a variant.
Editing one API directly can leave the two stores in different states.

## Repeat the comparison

With the services running, use Python 3.11+ and the [local CLI](compare.md#try-the-synthetic-examples).
Run from the repository root with the same Compose project selected.
The checks discover its loopback port using `docker compose port web 80`.
Choose a new output directory for each run.

```sh
python demo/check.py --out reports/store
equiv traces --left reports/store/rails.json --right reports/store/go.json
```

[The check](../demo/check.py) uses members 3 and 4 so it can reset its own test
state without touching the browser accounts. It checks 77 HTTP responses
per app, including invalid quantities, insufficient stock and the shipping
threshold. The first search can hit or miss. CI runs the sequence twice,
requiring `--initial-cache MISS` and then `--initial-cache HIT`. It compares
Rails with Go on both runs and each app with itself across runs.

These traces contain HTTP status and decoded JSON only. The script checks
cache headers separately. It runs a store-specific scenario and does not
extend static analysis or automatic dependency tracing to these apps.

## Compare request flows

Install the Python package from the repository root (`python -m pip install .`).
Use an isolated Compose project with identical starting data, the original
prices and no concurrent clients. Use the same Compose environment, including
`COMPOSE_PROJECT_NAME`, for startup and checks. Choose a new output directory.

```sh
python demo/check_flow.py --out reports/flows --mutations
```

The full report has **51 cases**. For the first 50, [the driver](../demo/check_flow.py)
sends one request per app through the Rails router and Go HTTP mux. It uses test
members 3 and 4, edits and restores one price as member 5, then checks the
stored price and published revisions. Revision numbers advance. Each run
uses separate processes in the containers and a fresh Redis key prefix.
The web servers have no trace endpoint.

The last case tests which fields depend on reviews. Each app receives
`GET /products/4` twice before and twice after the driver inserts one
synthetic review. The driver removes the added row afterward. Expand
`sources` to see which response paths changed, including `/body/review_count`.

For a read-only comparison, supply one or more GET paths instead. The same
request twice exercises a cache miss followed by a hit. Use only synthetic
inputs. The command defaults to member 3.

```sh
python demo/check_flow.py --member 4 --out reports/one \
  --get '/products?q=notebook&size=A5&ruling=grid&in_stock=1' \
  --get '/products?q=notebook&size=A5&ruling=grid&in_stock=1'
```

Open `index.html` in the output directory. In the full run, **Vary one input**
compares eight cold searches against the same baseline. For example, changing
`page` changes the OpenSearch offset, the ranked IDs passed to MySQL and the
returned cards. Expanding a case shows the original request, values and
changed paths. A repeated value can hide an input's influence on other data.

| Layer | What the adapters compare |
| --- | --- |
| `params` | Parsed path, member, query and body fields reached before the response |
| `redis` | Cache outcome, published revision and expiration on writes |
| `search` | Sent DSL, ordered product IDs and total on a miss |
| `mysql` | Bound row selections, related-item limit, write values and price locks |
| `assembly` | Membership tier, IDs used, cards, cart rows, stock, discounted amount and previous price when applicable |
| `links` | Selected sources for fields and operations, plus observed changes for each input trial |
| `http` | Status and decoded JSON, including list order |
| `state` | Committed row changes between independent MySQL snapshots before and after each request |
| `order` | Transaction starts, locks, reads within transactions or after locks, writes, commits and rollbacks in execution order |
| `sources` | Response paths and values affected by the extra review, in the final case only |

The [Rails](../demo/rails/trace.rb) and [Go](../demo/go/trace.go) drivers use shared
[SQL probes](../src/equivalence/native/mysql). For other apps, use
[`equiv record`](record.md#record-mysql-effects) to capture normalized SQL
and `equiv flows` to compare it without store-specific tables or routes.

The demo [SQL adapter](../demo/store_sql.py) groups equivalent preloads and joins by
the rows they select and collapses repeated identical reads in `mysql`.
The independent `order` layer keeps rereads after a lock. Unrecognized
SQL makes the layer `unknown`. The [store adapter](../demo/store_flow.py) ignores
the order of conjunctive OpenSearch filters but preserves nested boundaries
and sort order. It records cache hits and explicit source labels, including
whether the engraving setting came from the product or its brand.

`state` shows the net change. For prices, the driver waits for the worker
to publish the revision before reading the final snapshot. The worker's
own calls are outside `order`. A source trial measures only the data varied
in that trial. Untested dependencies can remain hidden.

### Recheck saved observations

```sh
equiv flows --left reports/flows/rails.json --right reports/flows/go.json \
  --json reports/recheck.json --html reports/recheck.html
```

This command runs offline. Keep the request, profile, initial database
fingerprint and layer data together for each case. A missing case, mismatched
request or different initial data yields `unknown`. Incomplete observations
appear in `issues`, keyed by layer. The exit code is 1 for an observed
difference, 2 for unknown without a known difference or invalid input,
and 0 for matching observations. Differences
use JSON pointers within the layer. Keep the files private, especially
the `*.raw.json` captures containing SQL and arguments.

With `--mutations`, [six more cases](../demo/flow_mutations.rb) exercise the
adapters in a separate Rails process. The four changes affect input
normalization, a search operator, the related-product limit and the
engraving source. Each must be detected despite matching HTTP results.
The other two cases reorder nested search filters or SQL `AND` predicates.
Both must still match. Inspect `mutations/index.html` for those cases.

### Detect differences behind the same HTTP response

Run [this check](../demo/check_evidence.py) separately on the same isolated project.
It clears member 3's favorite for product 2 and removes its test review.

```sh
python demo/check_evidence.py
```

The [Rails variations](../demo/evidence_mutations.rb) leave the initial HTTP responses
unchanged. Look for four differences.

- `order` shows a `FOR UPDATE` lock before a price is rejected with 422.
- `order` also catches reuse of the old price after locking the row, even
  when the client submits the current price and no row changes.
- `state` shows a missing favorite after a rollback despite a 200 response.
- `sources` detects a card counting variants instead of reviews. Both counts
  start at one. Adding a review exposes the mistake even with identical `links`.

## Check known differences

On an isolated project with the original prices, run the following without
other clients. This check temporarily edits the price of Field Notebook
and restores it on completion. Revision numbers continue to increase.

```sh
python demo/check_updates.py
```

The [test driver](../demo/check_updates.py) runs [one variation at a time](../demo/mutations.rb)
inside a separate Ruby process. It dispatches requests through Rails and
compares them with the running Go API using the same layer comparator as
`equiv traces`. The running web applications keep their original code.

| Scenario | Expected observation |
| --- | --- |
| Unmodified request or fetching cards individually | Same HTTP status and JSON |
| Reorder by ID, ignore stock, or lose a false override | Different JSON in each case |
| Roll back a successful price edit | Matching HTTP, different prices read directly from MySQL |

The check then repeats an edit, tests a price tie, makes consecutive edits
and waits for the published revisions. The first ranked search after
publication must miss Redis. The next one must hit with the same ranking.
These checks cover the specified requests and saved prices only.
