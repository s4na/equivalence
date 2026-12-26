"""Run against the active Compose project using a disposable database."""

import argparse
import hashlib
import json
import os
import secrets
import shlex
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.flows import compare_case, flows
from equivalence.runtime import observation_key

HERE = Path(__file__).resolve().parent
COMPOSE = ["docker", "compose"]
MYSQL = [*COMPOSE, "exec", "-T", "mysql"]
GET = {"method": "GET", "path": "/counts/7"}
POST = {"method": "POST", "path": "/counts/7"}
PUT = {"method": "PUT", "path": "/counts/7"}

# Labels describe observable differences, independently of either capture.
# A queued job keeps its SQL inside jobs. A standalone batch also exposes
# those statements and transaction boundaries in mysql and order.
REQUEST = ("http", "mysql", "order", "state")
SCENARIOS = {
    "read": (REQUEST, {"OFFSET_COUNT": ("http",), "EXTRA_LOCK": ("mysql", "order")}),
    "source": ((*REQUEST, "sources"), {"WRONG_SOURCE": ("sources",)}),
    "save": (REQUEST, {"ROLLBACK": ("mysql", "order", "state")}),
    "queue": (
        (*REQUEST, "jobs"),
        {
            "ROLLBACK": ("jobs", "state"),
            "SKIP_CHECK": ("jobs",),
            "SINGLETON_IN": (),
            "EARLY_ENQUEUE": ("jobs",),
            "DOUBLE_ENQUEUE": ("jobs",),
        },
    ),
    "batch": (
        ("jobs", "mysql", "order", "state"),
        {
            "ROLLBACK": ("jobs", "mysql", "order", "state"),
            "SKIP_CHECK": ("jobs", "mysql"),
            "EARLY_ENQUEUE": ("jobs",),
            "DOUBLE_ENQUEUE": ("jobs", "mysql"),
            "SINGLETON_IN": (),
        },
    ),
}


def build(directory, *, host_drivers):
    if host_drivers:
        subprocess.run(
            ["go", "build", "-C", HERE, "-o", directory / "counts", "."],
            env={**os.environ, "CGO_ENABLED": "0"},
            check=True,
        )
        return
    subprocess.run(
        [
            "docker",
            "build",
            "--quiet",
            "-f",
            "-",
            "--build-context",
            "trace=src/equivalence/native/mysql",
            "--output",
            f"type=local,dest={directory}",
            HERE,
        ],
        input="""FROM golang:1.26-alpine AS build
WORKDIR /repo/tests/probes
COPY --from=trace . /repo/src/equivalence/native/mysql
COPY go.mod go.sum main.go ./
RUN CGO_ENABLED=0 go build -o /counts .
FROM scratch
COPY --from=build /counts /
""",
        text=True,
        check=True,
    )


def admin(sql):
    command = 'MYSQL_PWD=$(cat "$MYSQL_ROOT_PASSWORD_FILE") exec mysql -uroot'
    subprocess.run([*MYSQL, "sh", "-ec", command], input=sql, text=True, check=True)


@contextmanager
def database(directory, host_port):
    name = "probe" + secrets.token_hex(10)
    password = secrets.token_hex(20)
    secret = directory / name
    secret.write_text(password)
    driver = partial(app, directory, name, host_port)
    # Non-root containers mount this file, not its private parent.
    secret.chmod(0o444 if host_port is None else 0o600)
    with ExitStack() as cleanup:
        admin(f"CREATE DATABASE {name};")
        cleanup.callback(admin, f"DROP DATABASE {name};")
        admin(f"USE {name};\n" + (HERE / "schema.sql").read_text())
        admin(f"CREATE USER '{name}'@'%' IDENTIFIED BY '{password}';")
        cleanup.callback(admin, f"DROP USER '{name}'@'%';")
        admin(
            f"GRANT SELECT ON {name}.* TO '{name}'@'%';"
            f"GRANT UPDATE(active) ON {name}.visits TO '{name}'@'%';"
            f"GRANT UPDATE(active, confirmed) ON {name}.deliveries TO '{name}'@'%';"
            f"GRANT UPDATE(visible) ON {name}.flags TO '{name}'@'%';"
            f"GRANT UPDATE(total) ON {name}.counters TO '{name}'@'%';"
        )

        # Keep the client password out of argv and the host environment.
        credentials = f"[client]\nuser={name}\npassword={password}\n"
        if host_port is not None:
            config = directory / f"{name}.cnf"
            config.write_text(credentials)
            config.chmod(0o600)
            cli = [
                "mysql",
                f"--defaults-file={config}",
                "--host=127.0.0.1",
                f"--port={host_port}",
            ]
        else:
            config = f"/tmp/{name}.cnf"
            command = [*MYSQL, "sh", "-eC", "-c", 'umask 077; cat > "$1"', "sh", config]
            subprocess.run(command, input=credentials, text=True, check=True)
            cleanup.callback(subprocess.run, [*MYSQL, "rm", "-f", config], check=True)
            cli = [*MYSQL, "mysql", f"--defaults-extra-file={config}"]
        yield driver, [*cli, "-BNr", name]


def app(directory, name, host_port, service, flag=None):
    if host_port is not None:
        cmd = [
            "env",
            "DB_HOST=127.0.0.1",
            f"DB_PORT={host_port}",
            f"DB_NAME={name}",
            f"DB_USER={name}",
            f"DB_PASSWORD_FILE={directory / name}",
        ]
        if flag:
            cmd.append(f"{flag}=1")
        if service == "rails":
            cmd += [
                f"BUNDLE_GEMFILE={HERE.parents[1] / 'demo/rails/Gemfile'}",
                "RAILS_ENV=production",
                "bundle",
                "exec",
                "ruby",
                str(HERE / "probe.rb"),
            ]
        else:
            cmd.append(str(directory / "counts"))
        return shlex.join(cmd)

    cmd = [*COMPOSE, "run", "--rm", "--no-deps", "-T"]
    cmd += ["-e", f"DB_NAME={name}", "-e", f"DB_USER={name}"]
    cmd += [
        "-e",
        "DB_PASSWORD_FILE=/tmp/password",
        "-v",
        f"{directory}/{name}:/tmp/password:ro",
    ]
    if flag:
        cmd += ["-e", f"{flag}=1"]
    if service == "rails":
        native = HERE.parents[1] / "src/equivalence/native"
        cmd += ["-v", f"{native}:/src/equivalence/native:ro"]
        cmd += ["-v", f"{HERE}/probe.rb:/tmp/probe.rb:ro"]
        return shlex.join([*cmd, service, "bundle", "exec", "ruby", "/tmp/probe.rb"])
    cmd += ["-v", f"{directory}/counts:/tmp/counts:ro"]
    return shlex.join([*cmd, "--entrypoint", "/tmp/counts", service])


def expect(actual, expected):
    if observation_key(actual) != observation_key(expected):
        raise AssertionError(f"expected {expected!r}, got {actual!r}")


def verify(left, right, *differences):
    result = compare_case(left, right)
    required = {"http", "mysql", "state", "order"}
    required.update({"sources", "jobs"} & left.keys())
    expected = {
        layer: "different" if layer in differences else "match" for layer in required
    }
    expect(result["result"], "different" if differences else "match")
    expect({layer: row["result"] for layer, row in result["layers"].items()}, expected)


def score(directory, left, right, labels, *, exit_code=1):
    directory.mkdir()
    for key, data in (("rails", left), ("go", right), ("labels", labels)):
        (directory / f"{key}.json").write_text(json.dumps(data))
    report = directory / "report.json"
    run = subprocess.run(
        [
            "equiv",
            "flows",
            "--left",
            directory / "rails.json",
            "--right",
            directory / "go.json",
            "--expected",
            directory / "labels.json",
            "--json",
            report,
        ],
        check=False,
    )
    expect(run.returncode, exit_code)
    result = json.loads(report.read_text())
    if exit_code == 1:
        expect(result["accuracy"]["mistakes"], [])
    return result


def check_generated(directory, batch):
    spec, cases = directory / "inputs.json", directory / "generated.json"
    active = {"type": "integer", "min": 0, "max": 1, "value": 1}
    group = {"type": "integer", "min": 1, "max": 9, "value": 7}
    spec.write_text(
        json.dumps(
            {
                "request": {"method": "GET", "path": "/counts/{group}"},
                "path": {"group": group},
                "query": {"active": active},
                "max_cases": 16,
            }
        )
    )
    subprocess.run(["equiv", "generate", "--spec", spec, "--out", cases], check=True)
    # Only repeated filters select a different value in the faulty driver.
    labels = {
        name: {
            "http": "match",
            "mysql": "different" if "&" in request["path"] else "match",
        }
        for name, request in json.loads(cases.read_text()).items()
    }
    left, right = batch("rails", cases), batch("go", cases)
    report = directory / "variations.json"
    subprocess.run(
        [
            "equiv",
            "flows",
            "--left",
            left,
            "--right",
            right,
            "--baseline",
            "0000 baseline",
            "--json",
            report,
            "--html",
            directory / "variations.html",
        ],
        check=True,
    )
    observations = json.loads(report.read_text())["observations"]
    expect(len(observations), 16)
    changed = next(r for r in observations if " + " in r["case"])
    expect(changed["variation"]["left"], changed["variation"]["right"])
    expect("/http/body/count" in changed["variation"]["left"]["paths"], True)
    expect("/mysql/statements/0" in changed["variation"]["left"]["paths"], True)

    # This fixture has one active and one inactive visit. Choosing the first
    # repeated value changes the SQL, but the counts in the response agree.
    candidate = batch("go", cases, "FIRST_ACTIVE")
    wrong = json.loads(candidate.read_text())
    records = json.loads(left.read_text())
    by_path = {r["request"]["path"]: r for r in records.values()}
    for value in ("0", "10", "invalid"):
        row = by_path[f"/counts/{value}?active=1"]
        expect(row["http"], {"status": 422, "body": {"error": "group"}})
        expect(row["mysql"]["statements"], [])
    by_query = {
        path.partition("?")[2]: r
        for path, r in by_path.items()
        if path.partition("?")[0] == "/counts/7"
    }
    for query in ("active=-1", "active=2", "active=invalid"):
        expect(by_query[query]["http"], {"status": 422, "body": {"error": "active"}})
        expect(by_query[query]["mysql"]["statements"], [])
    for query in ("", "active=1", "active=0", "active=0&active=1", "active=1&active=0"):
        row = by_query[query]
        expect(row["http"], {"status": 200, "body": {"count": 1}})
        expect(len(row["mysql"]["statements"]), 2)
    expect(by_query[""]["mysql"], by_query["active=1"]["mysql"])
    expect(by_query["active=0&active=1"]["mysql"], by_query["active=1"]["mysql"])
    expect(by_query["active=1&active=0"]["mysql"], by_query["active=0"]["mysql"])
    for name, row in records.items():
        if labels[name]["mysql"] == "different":
            verify(row, wrong[name], "mysql")
        else:
            verify(row, wrong[name])
    result = score(directory / "generated", records, wrong, labels)
    overall = result["accuracy"]["overall"]
    expect(overall["tp"], 2)
    expect(overall["tn"], 30)
    expect(overall["unknown_rate"]["denominator"], 32)


def check_casts(record, cli):
    for raw, stored in ((None, 2), ("", None), ("off", 0), ("on", 1)):
        path = "/visibility" + ("" if raw is None else "?visible=" + raw)
        rows = []
        for service in ("rails", "go"):
            row = record(service, {"method": "PUT", "path": path})
            subprocess.run(
                cli,
                input="UPDATE flags SET visible=2 WHERE id=1;",
                text=True,
                check=True,
            )
            rows.append(row)
            expect(row["http"]["body"], {"saved": raw is not None})
            if raw is None:
                expect(row["state"], {})
                expect(row["mysql"]["statements"], [])
                continue
            expect(row["state"]["flags"]["[1]"]["after"]["visible"], stored)
            expected = {
                "statement": 0,
                "driver": ["nil" if stored is None else f"n:{stored}"],
            }
            if service == "rails":
                expected["before"] = ["s:" + hashlib.sha256(raw.encode()).hexdigest()]
            expect(row["bindings"]["request"], [expected])
        verify(*rows)


def check_contracts(left, right, record, write):
    # Author these expectations from the seed data and request contract.
    # A pair of applications making the same mistake is a poor oracle.
    before = {"id": 2, "group_id": 7, "active": 0}
    state = {"visits": {"[2]": {"before": before, "after": {**before, "active": 1}}}}
    save = {"request": PUT, "status": 200, "body": {"saved": True}, "state": state}
    reject = {
        "request": {"method": "POST", "path": "/counts/0"},
        "status": 422,
        "body": {"error": "group"},
        "state": {},
        "jobs": [],
        "no_writes": True,
    }
    root = {"kind": "activate", "args": {"group": 7}}
    work = {
        "state": state,
        "jobs": [
            {**root, "parent": None},
            {"kind": "count-active", "args": {"group": 7}, "parent": 0},
        ],
        "publish_after_commit": "activate",
    }
    contracts = {
        "save": save,
        "wrong-value": save,
        "reject": reject,
        "unexpected-job": reject,
        "queue": {**work, "request": POST, "status": 202, "body": {"queued": True}},
        "batch": {**work, "batch": root},
    }
    pairs = []
    for service, baseline in (("rails", left), ("go", right)):
        cases = {key: baseline[key] for key in ("save", "queue", "batch")}
        cases["wrong-value"] = write(service, "WRONG_VALUE")
        cases["reject"] = record(service, reject["request"])
        cases["unexpected-job"] = record(
            service, reject["request"], "ENQUEUE_ON_REJECTION"
        )
        expect(cases["wrong-value"]["http"], cases["save"]["http"])
        expect(cases["wrong-value"]["state"]["visits"]["[1]"]["after"]["active"], 0)
        expect(cases["unexpected-job"]["http"], cases["reject"]["http"])
        expect(cases["unexpected-job"]["state"], {})
        (job,) = cases["unexpected-job"]["jobs"]["events"]
        expect(job["kind"], "count-active")
        pairs.append(cases)

    report = flows(*pairs, contracts=contracts)
    expect(report["counts"], {"match": len(contracts)})
    for row in report["observations"]:
        faulty = row["case"] in ("wrong-value", "unexpected-job")
        for side in ("left", "right"):
            expect(row["contract"][side]["result"], "violation" if faulty else "match")


def check_mutations(primary, host_port):
    directory = primary.directory
    spec = {"kind": "activate", "args": {"group": 7}}
    cases = directory / "batches.json"
    cases.write_text(json.dumps({"activate": spec}))

    def capture(probe, service, scenario, flag=None):
        if scenario == "read":
            return probe.record(service, GET, flag)
        if scenario == "source":
            return probe.record(service, GET, flag, vary=True)
        if scenario == "save":
            return probe.write(service, flag)
        if scenario == "queue":
            return probe.write(service, flag, method=POST)
        expect(scenario, "batch")
        # Rails runs the child in a separate process. Go uses the root driver.
        path = probe.batch(
            service, cases, flag, standalone=True, worker=service == "rails"
        )
        probe.reset()
        row = json.loads(path.read_text())["activate"]
        expect(row["batch"], spec)
        expect("http" in row or "request" in row, False)
        return row

    labels = {}
    for name, (layers, edits) in SCENARIOS.items():
        labels[name] = dict.fromkeys(layers, "match")
        for flag, changed in edits.items():
            for service in ("rails", "go"):
                labels[f"{name}-{service}-{flag}"] = {
                    layer: "different" if layer in changed else "match"
                    for layer in layers
                }

    def samples(name):
        with ExitStack() as stack:
            # Keep the variant pair for source trials. Concurrent writers
            # must each own the database they snapshot, modify and reset.
            probe = primary
            if host_port is not None and name != "source":
                base = stack.enter_context(database(directory, host_port))
                probe = Recorder(directory, base)
            left = {name: capture(probe, "rails", name)}
            right = {name: capture(probe, "go", name)}
            for flag in SCENARIOS[name][1]:
                # Keep exactly one side unchanged for each isolated edit.
                a, b = f"{name}-rails-{flag}", f"{name}-go-{flag}"
                left[a], right[a] = capture(probe, "rails", name, flag), right[name]
                left[b], right[b] = left[name], capture(probe, "go", name, flag)
            return left, right

    left, right = {}, {}
    with ThreadPoolExecutor(max_workers=3 if host_port is not None else 1) as pool:
        for rails, go in pool.map(samples, SCENARIOS):
            left.update(rails)
            right.update(go)

    result = score(directory / "edits", left, right, labels)
    overall = result["accuracy"]["overall"]
    expect(overall["tp"], 42)
    expect(overall["tn"], 104)
    expect(overall["unknown_rate"]["denominator"], 146)
    rows = {row["case"]: row for row in result["observations"]}
    for case, expected in labels.items():
        expected_result = "different" if "different" in expected.values() else "match"
        expect(rows[case]["result"], expected_result)

    # Independently check representative ground truth, including child effects.
    read, saved, queued = left["read"], left["save"], left["queue"]
    expect(read["http"], {"status": 200, "body": {"count": 1}})
    expect(len(read["mysql"]["statements"]), 2)
    (trial,) = left["source"]["sources"].values()
    expect(trial["source"], "visits.active")
    expect(trial["paths"], ["/body/count"])
    expect(saved["http"], {"status": 200, "body": {"saved": True}})
    expect(saved["state"]["visits"]["[2]"]["after"]["active"], 1)
    expect(queued["http"]["status"], 202)
    expect(queued["jobs"]["foreground"], {})
    expect(queued["jobs"]["events"][0]["state"], saved["state"])
    baseline = left["batch"]
    expect({**baseline["jobs"], "enqueues": [0]}, queued["jobs"])
    expect(baseline["state"], queued["state"])
    root, child = baseline["jobs"]["events"]
    expect([root["parent"], child["parent"]], [None, 0])
    expect([root["kind"], child["kind"]], ["activate", "count-active"])
    expect(root["state"], baseline["state"])
    expect(child["state"], {})
    expect(child["result"], 2)
    for service, records in (("rails", left), ("go", right)):
        expect(records[f"read-{service}-OFFSET_COUNT"]["http"]["body"], {"count": 2})
        events = records[f"read-{service}-EXTRA_LOCK"]["order"]["events"]
        expect([e["kind"] for e in events], ["begin", "lock", "commit"])
        expect(records[f"save-{service}-ROLLBACK"]["state"], {})
        rollback = f"batch-{service}-ROLLBACK"
        expect(records[rollback]["state"], {})
        expect("/events/1/result" in rows[rollback]["layers"]["jobs"]["paths"], True)
        skip = rows[f"batch-{service}-SKIP_CHECK"]["layers"]
        expect("/events/1" in skip["jobs"]["paths"], True)
        expected = {"statement": 1, "driver": ["n:7"]}
        if service == "rails":
            expected["before"] = ["s:" + hashlib.sha256(b"7").hexdigest()]
        expect(records["save"]["bindings"]["request"], [expected])
        for scope in ("queue", "batch"):
            expect(records[scope]["bindings"]["jobs"]["0"], [expected])
            for flag, positions in (("EARLY_ENQUEUE", [2]), ("DOUBLE_ENQUEUE", [3, 3])):
                changed = records[f"{scope}-{service}-{flag}"]
                expect(changed["jobs"]["events"][0]["enqueues"], positions)
                expect(changed["state"], records[scope]["state"])
                expect(changed.get("http"), records[scope].get("http"))

    # An identical mistake on both sides passes comparison but fails the contract.
    for scope in ("queue", "batch"):
        pairs = [(scope, None)] + [
            (f"{scope}-{flag}", flag) for flag in SCENARIOS[scope][1]
        ]
        for key, flag in pairs:
            a = left[f"{scope}-rails-{flag}" if flag else scope]
            b = right[f"{scope}-go-{flag}" if flag else scope]
            report = flows({key: a}, {key: b}, publish_after_commit="activate")
            (row,) = report["observations"]
            expect(row["result"], "match")
            expected = "match" if flag in (None, "SINGLETON_IN") else "violation"
            suffix = {
                "ROLLBACK": ["rollback", "publish"],
                "EARLY_ENQUEUE": ["publish", "commit"],
                "DOUBLE_ENQUEUE": ["commit", "publish", "publish"],
                "SKIP_CHECK": ["commit"],
            }.get(flag, ["commit", "publish"])
            for side in ("left", "right"):
                contract = row["publication"][side]
                expect(contract["result"], expected)
                expect(contract["events"], ["begin", "write", *suffix])
                expect(contract["durable_change"], flag != "ROLLBACK")

    # A separate incomplete report must retain both labels in the denominator.
    missing = score(
        directory / "missing",
        {"queue": queued},
        {"queue": {k: v for k, v in right["queue"].items() if k != "jobs"}},
        {"queue": {"jobs": "match"}, "read-rails-OFFSET_COUNT": {"http": "different"}},
        exit_code=2,
    )
    gaps = missing["accuracy"]["overall"]
    expect(gaps["unknown_positive"], 1)
    expect(gaps["unknown_negative"], 1)
    expect(gaps["unknown_rate"]["value"], 1.0)
    expect(gaps["recall"]["value"], 0.0)
    expect(gaps["false_positive_rate"]["value"], None)
    check_contracts(left, right, primary.record, primary.write)


def check_races(directory, driver, cli):
    job = {"kind": "increment", "args": {"id": 2}}
    cases = directory / "races.json"
    cases.write_text(json.dumps({"inc": {"jobs": [job, job], "checkpoints": ["read"]}}))
    reset = shlex.join([*cli, "-e", "UPDATE counters SET total = 0 WHERE id = 2"])

    def capture(service, flag=None):
        path = directory / f"races-{service}-{flag}.json"
        run = subprocess.run(
            [
                "equiv",
                "races",
                "--cases",
                cases,
                "--driver",
                driver(service, flag),
                "--database",
                shlex.join(cli),
                "--reset",
                reset,
                "--out",
                path,
            ],
            check=False,
        )
        expect(run.returncode, 1 if flag else 0)
        row = json.loads(path.read_text())["inc"]
        expect(row["result"], "conflict" if flag else "consistent")
        for mode in ("serial", "parallel"):
            expect(bool(row[mode]), True)
            for trial in row[mode]:
                change = trial["state"]["counters"]["[2]"]
                expect(change["before"]["total"], 0)
                expect(
                    change["after"]["total"], 1 if mode == "parallel" and flag else 2
                )
        return path

    # Both jobs read before either writes. Only the non-atomic update loses a write.
    left = capture("rails")
    for flag in (None, "STALE_WRITE"):
        right = capture("go", flag)
        run = subprocess.run(
            ["equiv", "flows", "--left", left, "--right", right], check=False
        )
        expect(run.returncode, 1 if flag else 0)
    expect(
        subprocess.check_output(
            cli, input="SELECT total FROM counters WHERE id = 2;", text=True
        ).strip(),
        "0",
    )


@dataclass
class Recorder:
    directory: Path
    base: tuple
    variant: tuple | None = None

    def batch(
        self,
        service,
        cases,
        flag=None,
        *,
        vary=False,
        explore=False,
        worker=False,
        standalone=False,
    ):
        driver, cli = self.base
        out = self.directory / (secrets.token_hex(8) + ".json")
        cmd = [
            "equiv",
            "record",
            "--batches" if standalone else "--requests",
            cases,
            "--out",
            out,
            "--driver",
            driver(service, flag),
            "--database",
            shlex.join(cli),
        ]
        if vary or explore:
            changed, changed_cli = self.variant
        if vary:
            cmd.extend(
                [
                    "--variant",
                    changed(service, flag),
                    shlex.join(changed_cli),
                ]
            )
        if worker:
            cmd.append("--worker")
        if explore:
            cmd.extend(
                [
                    "--explore",
                    changed(service, flag),
                    shlex.join(changed_cli),
                    "--column",
                    "visits.active",
                    "--max-trials",
                    "2",
                ]
            )
            if not flag:
                cmd.extend(["--require-source", "/body/count"])
        subprocess.run(cmd, check=True)
        return out

    def record(self, service, method, flag=None, **options):
        cases = self.directory / (secrets.token_hex(8) + ".json")
        cases.write_text(json.dumps({"count": method}))
        out = self.batch(
            service, cases, flag, worker=method["method"] == "POST", **options
        )
        return json.loads(out.read_text())["count"]

    def reset(self):
        _, cli = self.base
        subprocess.run(
            cli, input="UPDATE visits SET active=(id = 1);", check=True, text=True
        )

    def write(self, service, flag=None, method=PUT):
        saved = self.record(service, method, flag)
        self.reset()
        return saved


def check(directory, base, variant, shard, host_port):
    probe = Recorder(directory, base, variant)
    _, cli = base
    _, changed_cli = variant
    subprocess.run(
        changed_cli,
        input="UPDATE visits SET active=1 WHERE id=2;",
        check=True,
        text=True,
    )

    if shard in (None, "requests"):
        check_casts(probe.record, cli)
        check_generated(directory, probe.batch)
    if shard in (None, "mutations"):
        check_mutations(probe, host_port)
    if shard == "mutations":
        return

    # Start with an unchanged clone. The recorder selects and restores cells.
    subprocess.run(
        changed_cli,
        input="UPDATE visits SET active=0 WHERE id=2;",
        check=True,
        text=True,
    )
    measured = probe.record("rails", GET, explore=True)
    expect(len(measured["sources"]), 2)
    verify(measured, probe.record("go", GET, explore=True))
    verify(measured, probe.record("go", GET, "WRONG_SOURCE", explore=True), "sources")
    for db in (cli, changed_cli):
        expect(
            subprocess.check_output(
                db, input="SELECT active FROM visits ORDER BY id;", text=True
            ).split(),
            ["1", "0"],
        )


def check_recovery(directory, left, right, *, crash=False):
    rails, left_cli = left
    go, right_cli = right
    spec = directory / "replay.json"
    spec.write_text(
        json.dumps(
            {
                "batch": {"kind": "activate-pending", "args": {"group": 7}},
                "table": "deliveries",
                "keys": [3, 5, 8, 9, 11, 16, 20],
                "set": {"active": 1},
                "stop_after": 2,
                "crash": crash,
            }
        )
    )
    flags = [None, "DROP_PARTIAL_PAGE", "REPROCESS_ACTIVE"]
    flags.append("NO_PENDING_WRITE" if crash else "BYPASS_CALLBACK")
    for flag in flags:
        out = directory / f"replay-{crash}-{flag}.json"
        for cli in (left_cli, right_cli):
            subprocess.run(
                cli,
                input="UPDATE deliveries SET active=0, confirmed=0;",
                check=True,
                text=True,
            )
        process = subprocess.run(
            [
                "equiv",
                "batch-replay",
                "--spec",
                spec,
                "--left",
                rails(
                    "rails",
                    flag if flag in ("REPROCESS_ACTIVE", "BYPASS_CALLBACK") else None,
                ),
                shlex.join(left_cli),
                "--right",
                go(
                    "go",
                    flag if flag in ("DROP_PARTIAL_PAGE", "NO_PENDING_WRITE") else None,
                ),
                shlex.join(right_cli),
                "--json",
                out,
            ],
            check=False,
        )
        result = json.loads(out.read_text())
        if flag == "NO_PENDING_WRITE":
            expect(result["result"], "unknown")
            expect(process.returncode, 2)
            expect(
                result["right"]["gap"],
                "interrupt: pending write not independently observed",
            )
            continue
        expect(result["result"], "different" if flag else "match")
        expect(process.returncode, int(bool(flag)))
        first = result["left"]["runs"]["interrupt"]
        if not crash:
            callbacks = first["rails"]["0"]["callbacks"]["events"]
            commits = [c for c in callbacks if c.get("method") == "confirm_activation"]
            expect(len(commits), 0 if flag == "BYPASS_CALLBACK" else 2)
        if flag == "BYPASS_CALLBACK":
            expect(any(path.endswith("/confirmed") for path in result["paths"]), True)
        for side in ("left", "right"):
            runs = result[side]["runs"]
            expect(runs["interrupt"]["ids"], [3, 5])
            if crash:
                cut = runs["interrupt"]["crash"]
                expect(cut["signal"], "SIGKILL")
                expect(cut["pending"], 8)
                expect(sorted(cut["writes"]), ["[8]"])
                expect(sorted(cut["visible"]), ["[3]", "[5]"])
                expect(sorted(runs["interrupt"]["state"]["deliveries"]), ["[3]", "[5]"])
                expect("[8]" in runs["resume"]["state"]["deliveries"], True)
            if side == "left" and flag == "REPROCESS_ACTIVE":
                # A duplicate delivery may leave the final rows unchanged.
                expect(runs["replay"]["ids"], [3, 5, 8, 9, 11, 16, 20])
                expect(runs["replay"]["state"], {})
                continue
            expect(runs["replay"]["ids"], [])
            pages = runs["resume"]["jobs"][0]["result"]["pages"]
            if side == "left":
                expect(pages, [[8, 9], [11, 16], [20]])
            else:
                expect(
                    pages,
                    [[8, 9, 11]]
                    if flag == "DROP_PARTIAL_PAGE"
                    else [[8, 9, 11], [16, 20]],
                )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--shard", choices=("requests", "mutations", "races", "recovery", "crash")
    )
    parser.add_argument(
        "--host-drivers",
        action="store_true",
        help="Run Go, the demo Rails bundle and mysql locally against Compose MySQL on 127.0.0.1:$DB_PORT (default 3306).",
    )
    args = parser.parse_args()
    if args.shard == "crash" and not args.host_drivers:
        parser.error(
            "--shard crash requires --host-drivers to target the actual worker process"
        )
    host_port = int(os.getenv("DB_PORT", "3306")) if args.host_drivers else None
    with TemporaryDirectory() as tmp:
        directory = Path(tmp)
        build(directory, host_drivers=args.host_drivers)
        with database(directory, host_port) as base:
            if args.shard != "races":
                with database(directory, host_port) as variant:
                    if args.shard not in ("recovery", "crash"):
                        check(directory, base, variant, args.shard, host_port)
                    if args.shard in (None, "recovery"):
                        check_recovery(directory, base, variant)
                    if args.host_drivers and args.shard in (None, "crash"):
                        check_recovery(directory, base, variant, crash=True)
            if args.shard in (None, "races"):
                check_races(directory, *base)
    print(f"Independent Rails and Go probes passed ({args.shard or 'all'}).")


if __name__ == "__main__":
    main()
