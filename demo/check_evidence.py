"""Exercise equal-HTTP regressions on the isolated Compose stores."""

import json
from pathlib import Path

from check import Store, expect, store_port
from check_flow import both_stores, request, review_trial, trace_store
from check_updates import prices
from store_flow import normalize

from equivalence.flows import compare_case

MUTATIONS = [
    "bundle",
    "exec",
    "ruby",
    "-e",
    Path(__file__).with_name("evidence_mutations.rb").read_text(),
]


def compare_effects(spec, status, state, *flags):
    def record(service):
        command = [*MUTATIONS, *flags] if service == "rails" else None
        with trace_store(service, command) as capture:
            return capture(spec).record(normalize)

    rails, go = both_stores(record)
    row = compare_case(rails, go)
    expect(row["result"], "different", spec["path"])
    expect(rails["http"]["status"], status, spec["path"])
    for key, expected in (("http", "match"), ("order", "different"), ("state", state)):
        expect(row["layers"][key]["result"], expected, key)
    return rails, go


def rejected_price():
    spec = request("/prices/1", 5, "PUT", '{"price":0}')
    rails, go = compare_effects(spec, 422, "match")
    events = rails["order"]["events"]
    expect(
        [event["kind"] for event in events], ["begin", "lock", "commit"], "early lock"
    )
    expect(events[1]["mode"], "update", "exclusive read")
    expect(go["order"]["events"], [], "no lock on rejected price")
    expect(rails["state"], {}, "rejected price writes")
    print("Invalid price returned 422 on both sides, only Rails took the lock")


def stale_price():
    # Use a no-op update so the second read is the only difference.
    left, right = prices()
    expect(left, right, "starting prices")
    spec = request("/prices/1", 5, "PUT", json.dumps({"price": left}))
    rails, go = compare_effects(spec, 200, "match", "stale")
    expect(rails["state"], {}, "same price writes")
    expect(rails["mysql"], go["mysql"], "same rows")
    expect(
        [step["kind"] for step in rails["order"]["events"]],
        ["begin", "lock", "commit"],
        "missing read after lock",
    )
    expect(
        [step["kind"] for step in go["order"]["events"]],
        ["begin", "lock", "read", "commit"],
        "fresh read after lock",
    )
    print("Only Go reread the price after acquiring the lock")


def lost_favorite():
    port = store_port()
    stores = [Store(app, port) for app in ("rails", "go")]
    path = "/favorites/2"

    def clear_favorite():
        for store in stores:
            store.call(path, member=3, method="DELETE")

    clear_favorite()
    try:
        # The PUT alone must expose the difference, before a subsequent GET.
        rails, go = compare_effects(request(path, 3, "PUT"), 200, "different")
        events = [event["kind"] for event in rails["order"]["events"]]
        expect(events, ["begin", "insert", "rollback"], "discarded write")
        expect(rails["state"], {}, "rolled back favorite")
        expect(
            go["state"]["favorites"]["[3,2]"],
            {"before": None, "after": {"member_id": 3, "product_id": 2}},
            "persisted favorite",
        )
    finally:
        clear_favorite()
    print("Favorite returned 200 on both sides, only Go persisted the row")


def review_count():
    def trial(service, command=None):
        with trace_store(service, command) as capture:
            return review_trial(service, capture)

    healthy, go = both_stores(trial)
    expect(compare_case(healthy, go)["result"], "match", "healthy source control")
    wrong = trial("rails", MUTATIONS)
    row = compare_case(wrong, go)
    expect(row["result"], "different", "wrong count source")
    for key, expected in (
        ("http", "match"),
        ("links", "match"),
        ("sources", "different"),
    ):
        expect(row["layers"][key]["result"], expected, key)
    for record, responds in ((go, True), (wrong, False)):
        (trial,) = record["sources"].values()
        expect(
            "/body/review_count" in trial["paths"], responds, "review_count dependency"
        )
    print("Identical product and source labels, only Go tracked the extra review")


if __name__ == "__main__":
    rejected_price()
    stale_price()
    lost_favorite()
    review_count()
