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
    if "sources" in left:
        required.add("sources")
    expected = {
        layer: "different" if layer in differences else "match" for layer in required
    }
    expect(result["result"], "different" if differences else "match")
    expect({layer: row["result"] for layer, row in result["layers"].items()}, expected)


def check(directory, base, variant):
    name, cli = base
    changed, changed_cli = variant
    subprocess.run(
        changed_cli,
        input="UPDATE visits SET active=1 WHERE id=2;",
        check=True,
        text=True,
    )

    def record(service, method, flag=None, *, vary=False):
        cases = directory / "cases.json"
        cases.write_text(json.dumps({"count": method}))
        out = directory / (secrets.token_hex(8) + ".json")
        cmd = [
            "equiv",
            "record",
            "--requests",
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
        subprocess.run(cmd, check=True)
        return json.loads(out.read_text())["count"]

    def write(service, flag=None):
        saved = record(service, PUT, flag)
        subprocess.run(
            cli, input="UPDATE visits SET active=0 WHERE id=2;", check=True, text=True
        )
        return saved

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


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        build(tmp)
        with database(Path(tmp)) as base, database(Path(tmp)) as variant:
            check(Path(tmp), base, variant)
    print("Independent Rails and Go probes passed.")
