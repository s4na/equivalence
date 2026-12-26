"""Check that an identical HTTP response cannot hide a missing or late delivery."""

import json
import os
import shlex
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from check import database, expect

DRIVERS = Path(__file__).resolve().parents[1] / "delivery"
EXPECTED = [
    {"channel": "http", "path": "/notice", "body": "ready"},
    {
        "channel": "smtp",
        "from": "sender@example.invalid",
        "to": ["reader@example.invalid"],
        "subject": "Update",
        "body": "ready",
    },
]


def capture(root, name, driver, cli, code, source):
    path = root / f"{source}-{name}.json"
    proc = subprocess.run(
        [
            "equiv",
            "record",
            "--driver",
            shlex.join(driver),
            "--database",
            shlex.join(cli),
            "--" + source,
            root / f"{source}.json",
            "--deliveries",
            root / "expected.json",
            "--out",
            path,
        ],
        check=False,
        timeout=40,
    )
    expect(proc.returncode, code)
    contents = path.read_text()
    if "@example.invalid" in contents or '"token"' in contents:
        raise AssertionError("Receipt leaked envelope addresses or a session token")
    return path


def main(root):
    (root / "requests.json").write_text(
        json.dumps({"notice": {"method": "POST", "path": "/publish", "value": "ready"}})
    )
    (root / "expected.json").write_text(json.dumps({"notice": EXPECTED}))
    (root / "batches.json").write_text(
        json.dumps({"notice": {"kind": "publish", "args": {"value": "ready"}}})
    )
    port = int(os.environ["DB_PORT"])
    binary = str(root / "client")
    subprocess.run(["go", "build", "-o", binary, DRIVERS / "driver.go"], check=True)
    rails = ["bundle", "exec", "ruby", str(DRIVERS / "driver.rb"), "record"]
    with database(root, port) as (_, a), database(root, port) as (_, b):
        check_cases(root, rails, binary, a, b, "requests")
        check_cases(root, rails, binary, a, b, "batches")
    print(
        "Verified receiver evidence for requests and batches on separate MySQL fixtures"
    )


def check_cases(root, rails, binary, a, b, source):
    left = capture(root, "rails", rails, a, 0, source)
    # The receiver closes only the verified mail gap. Keep raw notifications.
    raw = json.loads(left.read_text())["notice"]
    operation = "request" if source == "requests" else "0"
    expect(raw["rails"][operation]["notifications"]["gaps"], ["external_effect"])
    for mode, code in [("normal", 0), ("drop", 1), ("late", 2)]:
        right = capture(root, mode, [binary, "record", mode], b, code, source)
        out = root / f"comparison-{source}-{mode}.json"
        proc = subprocess.run(
            [
                "equiv",
                "flows",
                "--left",
                left,
                "--right",
                right,
                "--require-layer",
                "delivery",
                "--json",
                out,
            ],
            check=False,
            timeout=30,
        )
        expect(proc.returncode, code)
        row = json.loads(out.read_text())["observations"][0]
        result = ("match", "different", "unknown")[code]
        expect(row["result"], result)
        layer = "http" if source == "requests" else "jobs"
        expect(row["layers"][layer]["result"], "match")
        expect(row["layers"]["delivery"]["result"], result)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        main(Path(tmp))
