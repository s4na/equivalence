"""Run against the active Compose project using a disposable database."""

import json
import secrets
import shlex
import subprocess
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.flows import compare_case
from equivalence.runtime import observation_key

HERE = Path(__file__).resolve().parent
COMPOSE = ["docker", "compose"]
MYSQL = [*COMPOSE, "exec", "-T", "mysql"]
GET = {"method": "GET", "path": "/counts/7"}
POST = {"method": "POST", "path": "/counts/7"}
PUT = {"method": "PUT", "path": "/counts/7"}


def build(directory):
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
def database(directory):
    name = "probe" + secrets.token_hex(10)
    password = secrets.token_hex(20)
    secret = directory / name
    secret.write_text(password)
    secret.chmod(0o444)  # Non-root containers mount this file, not its private parent.
    with ExitStack() as cleanup:
        admin(f"CREATE DATABASE {name};")
        cleanup.callback(admin, f"DROP DATABASE {name};")
        admin(f"USE {name};\n" + (HERE / "schema.sql").read_text())
        admin(f"CREATE USER '{name}'@'%' IDENTIFIED BY '{password}';")
        cleanup.callback(admin, f"DROP USER '{name}'@'%';")
        admin(
            f"GRANT SELECT ON {name}.* TO '{name}'@'%';"
            f"GRANT UPDATE(active) ON {name}.visits TO '{name}'@'%';"
            f"GRANT UPDATE(total) ON {name}.counters TO '{name}'@'%';"
        )

        # Keep the client password out of argv and the host environment.
        config = f"/tmp/{name}.cnf"
        command = [*MYSQL, "sh", "-eC", "-c", 'umask 077; cat > "$1"', "sh", config]
        credentials = f"[client]\nuser={name}\npassword={password}\n"
        subprocess.run(command, input=credentials, text=True, check=True)
        cleanup.callback(subprocess.run, [*MYSQL, "rm", "-f", config], check=True)
        yield name, [*MYSQL, "mysql", f"--defaults-extra-file={config}", "-BNr", name]


def app(directory, name, service, flag=None):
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
    # Label the injected fault from the input alone, including the negatives.
    labels = {
        name: {
            "http": "match",
            "mysql": "different" if "&" in request["path"] else "match",
        }
        for name, request in json.loads(cases.read_text()).items()
    }
    for name, row in records.items():
        if labels[name]["mysql"] == "different":
            verify(row, wrong[name], "mysql")
        else:
            verify(row, wrong[name])
    expected = directory / "labels.json"
    expected.write_text(json.dumps(labels))
    scored = directory / "scored.json"
    run = subprocess.run(
        [
            "equiv",
            "flows",
            "--left",
            left,
            "--right",
            candidate,
            "--expected",
            expected,
            "--json",
            scored,
        ],
        check=False,
    )
    expect(run.returncode, 1)
    score = json.loads(scored.read_text())["accuracy"]
    expect(score["mistakes"], [])
    expect(score["overall"]["tp"], 2)
    expect(score["overall"]["tn"], 30)
    expect(score["overall"]["unknown_rate"]["denominator"], 32)


def check_standalone(directory, batch, reset, queued):
    spec = {"kind": "activate", "args": {"group": 7}}
    cases = directory / "batches.json"
    cases.write_text(json.dumps({"activate": spec}))

    def capture(service, flag=None):
        path = batch(service, cases, flag, standalone=True, worker=service == "rails")
        reset()
        row = json.loads(path.read_text())["activate"]
        expect(row["batch"], spec)
        expect("http" in row or "request" in row, False)
        return path, row

    # Rails runs the child in a separate process. Go uses the root driver.
    left, baseline = capture("rails")
    expect(baseline["jobs"], queued["jobs"])
    expect(baseline["state"], queued["state"])
    root, child = baseline["jobs"]["events"]
    expect([root["parent"], child["parent"]], [None, 0])
    expect([root["kind"], child["kind"]], ["activate", "count-active"])
    expect(root["state"], baseline["state"])
    expect(child["state"], {})
    expect(child["result"], 2)

    for flag in (None, "ROLLBACK", "SKIP_CHECK"):
        right, candidate = capture("go", flag)
        report = directory / f"batch-{flag}.json"
        run = subprocess.run(
            ["equiv", "flows", "--left", left, "--right", right, "--json", report],
            check=False,
        )
        expect(run.returncode, 1 if flag else 0)
        (row,) = json.loads(report.read_text())["observations"]
        expect(row["result"], "different" if flag else "match")
        layers = row["layers"]
        expect(layers["jobs"]["result"], "different" if flag else "match")
        if flag == "ROLLBACK":
            expect(candidate["state"], {})
            expect(layers["state"]["result"], "different")
            expect(layers["order"]["result"], "different")
            expect("/events/1/result" in layers["jobs"]["paths"], True)
        elif flag == "SKIP_CHECK":
            # Final rows agree, but the verification query never ran.
            expect(layers["state"]["result"], "match")
            expect(layers["mysql"]["result"], "different")
            expect(layers["jobs"]["paths"], ["/events/1"])


def check_races(directory, name, cli):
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
                app(directory, name, service, flag),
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


def check(directory, base, variant):
    name, cli = base
    changed, changed_cli = variant
    subprocess.run(
        changed_cli,
        input="UPDATE visits SET active=1 WHERE id=2;",
        check=True,
        text=True,
    )

    def batch(
        service,
        cases,
        flag=None,
        *,
        vary=False,
        explore=False,
        worker=False,
        standalone=False,
    ):
        out = directory / (secrets.token_hex(8) + ".json")
        cmd = [
            "equiv",
            "record",
            "--batches" if standalone else "--requests",
            cases,
            "--out",
            out,
            "--driver",
            app(directory, name, service, flag),
            "--database",
            shlex.join(cli),
        ]
        if vary:
            cmd.extend(
                [
                    "--variant",
                    app(directory, changed, service, flag),
                    shlex.join(changed_cli),
                ]
            )
        if worker:
            cmd.append("--worker")
        if explore:
            cmd.extend(
                [
                    "--explore",
                    app(directory, changed, service, flag),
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

    def record(service, method, flag=None, **options):
        cases = directory / "cases.json"
        cases.write_text(json.dumps({"count": method}))
        out = batch(service, cases, flag, worker=method == POST, **options)
        return json.loads(out.read_text())["count"]

    def reset():
        subprocess.run(
            cli, input="UPDATE visits SET active=0 WHERE id=2;", check=True, text=True
        )

    def write(service, flag=None, method=PUT):
        saved = record(service, method, flag)
        reset()
        return saved

    check_generated(directory, batch)
    read = record("rails", GET)
    other = record("go", GET)
    expect(read["http"], {"status": 200, "body": {"count": 1}})
    sources = record("rails", GET, vary=True)
    same_sources = record("go", GET, vary=True)
    saved, same_saved = write("rails"), write("go")
    expect(len(read["mysql"]["statements"]), 2)
    (trial,) = sources["sources"].values()
    expect(trial["source"], "visits.active")
    expect(trial["paths"], ["/body/count"])
    expect(saved["http"], {"status": 200, "body": {"saved": True}})
    expect(saved["state"]["visits"]["[2]"]["after"]["active"], 1)
    verify(read, other)
    verify(sources, same_sources)
    verify(saved, same_saved)

    wrong = record("go", GET, "WRONG_SOURCE", vary=True)
    verify(sources, wrong, "sources")
    locked = record("go", GET, "EXTRA_LOCK")
    events = [e["kind"] for e in locked["order"]["events"]]
    expect(events, ["begin", "lock", "commit"])
    verify(read, locked, "mysql", "order")
    rolled_back = write("go", "ROLLBACK")
    expect(rolled_back["state"], {})
    verify(saved, rolled_back, "mysql", "order", "state")

    # The HTTP request only enqueues. A separate worker performs the write.
    queued = write("rails", method=POST)
    expect(queued["http"]["status"], 202)
    expect(queued["jobs"]["foreground"], {})
    expect(queued["jobs"]["events"][0]["state"], saved["state"])
    verify(queued, write("go", method=POST))
    verify(queued, write("go", "ROLLBACK", method=POST), "jobs", "state")
    check_standalone(directory, batch, reset, queued)

    # Start with an unchanged clone. The recorder selects and restores cells.
    subprocess.run(
        changed_cli,
        input="UPDATE visits SET active=0 WHERE id=2;",
        check=True,
        text=True,
    )
    measured = record("rails", GET, explore=True)
    expect(len(measured["sources"]), 2)
    verify(measured, record("go", GET, explore=True))
    verify(measured, record("go", GET, "WRONG_SOURCE", explore=True), "sources")
    for db in (cli, changed_cli):
        expect(
            subprocess.check_output(
                db, input="SELECT active FROM visits ORDER BY id;", text=True
            ).split(),
            ["1", "0"],
        )
    check_races(directory, name, cli)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        build(tmp)
        with database(Path(tmp)) as base, database(Path(tmp)) as variant:
            check(Path(tmp), base, variant)
    print("Independent Rails and Go probes passed.")
