# Equivalence

**English** · [日本語](README.ja.md)

If you rewrite an app from Rails to Go, will customers see the same prices?
Will their carts still be saved?

Equivalence compares two versions of a task. It can find an input that makes
the answers differ. If you record what the apps do, it can also show where
they read or save different data.

## Try it

From the project folder, run this example with Python 3.11 or later.
You don't need Rails, Go or a database.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
equiv compare --left examples/ruby --right examples/go \
  --endpoint 'GET /scale/:n' --endpoint 'GET /step/:n'
```

Two small puzzles show how it works.

| Example | What you’ll see | Why |
| --- | --- | --- |
| `/scale` | `equivalent` | “Add 2, then multiply by 3” gives the same answer as “multiply by 3, then add 6” for every number in the checked range. |
| `/step` | `different` | Try **5**. One version says yes and the other says no. The label `path2` points to the `5` in `/step/5`. |

The example exits with code **1** because it found the planned difference.
If the tool can't decide, it reports **`unknown`**. A match only covers what you checked.

## Explore

- [Try the store demo](demo/README.md) to compare two shopping carts.
- [Follow a request](docs/follow.md) to see how each app builds its answer.
- [Check what was saved](docs/record.md) even when the answers look the same.
- [Browse all guides](docs/README.md) for setup, commands and tests.

Keep reports from your own apps private. They can contain input values and code.

[MIT license](LICENSE)
