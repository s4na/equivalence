"""Compare independent deliveries from Rails and Go, including shared defects."""

import json
import shlex
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(root, binary, index, left, right, silent):
    value = "notice-123"
    expected = [
        {"channel": "http", "path": "/notice", "body": value},
        {
            "channel": "smtp",
            "from": "sender@example.invalid",
            "to": ["reader@example.invalid"],
            "subject": "Update",
            "body": value,
        },
    ]
    case = root / f"case-{index}.json"
    out = root / f"out-{index}.json"
    case.write_text(
        json.dumps(
            {
                "input": {"value": value, "silent": silent},
                "expected": [] if silent else expected,
            }
        )
    )
    proc = subprocess.run(
        [
            "equiv",
            "deliveries",
            "--spec",
            case,
            "--left",
            shlex.join(["bundle", "exec", "ruby", str(HERE / "driver.rb"), left]),
            "--right",
            shlex.join([str(binary), right]),
            "--json",
            out,
        ],
        timeout=40,
        check=False,
    )
    data = out.read_text()
    if value in data or "@example.invalid" in data:
        raise AssertionError("Leaked addresses or content")
    return proc.returncode, json.loads(data)


def main():
    cases = [
        ("", "", False, "match"),
        ("", "", True, "match"),
        ("address", "", False, "different"),
        ("drop", "drop", False, "different"),
        ("", "duplicate", False, "different"),
        ("", "changed", False, "different"),
        ("", "path", False, "different"),
        ("", "unconnected", True, "unknown"),
        ("", "late", False, "unknown"),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        binary = root / "client"
        subprocess.run(["go", "build", "-o", binary, HERE / "driver.go"], check=True)
        for i, (left, right, silent, expected) in enumerate(cases):
            code, report = run(root, binary, i, left, right, silent)
            if report["result"] != expected or code != (
                "match",
                "different",
                "unknown",
            ).index(expected):
                raise AssertionError((i, report))
            if expected != "unknown" and any(
                report[side]["gaps"] for side in ("left", "right")
            ):
                raise AssertionError((i, report))
            if right == "late" and "late delivery" not in report["right"]["gaps"]:
                raise AssertionError("Late delivery went unnoticed")
    print(f"{len(cases)} real HTTP and SMTP scenarios passed")


if __name__ == "__main__":
    main()
