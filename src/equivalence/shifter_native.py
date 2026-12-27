"""Check native Go and Rails output without compiling or executing either app."""

import subprocess

from .inventory_patterns import route_pattern
from .model import Unsupported, require
from .observation_json import read_json
from .shifter_gaps import audit
from .shifter_options import router_options
from .shifter_snapshot import snapshots
from .shifter_source import reproduced_files

_SCOPE = (
    "Generated files and registration count only. Source completeness, dispatch "
    "and runtime behavior are unverified."
)


def _registrations(app):
    manifest = read_json((app / "shifter-native.json").read_bytes())
    require(
        isinstance(manifest, dict)
        and set(manifest) == {"format", "target", "routes"}
        and manifest["format"] == "shifter-native-v1"
        and manifest["target"] in ("to-go", "to-rails")
        and type(manifest["routes"]) is int
        and 0 < manifest["routes"] <= 4096,
        "unsupported native manifest",
    )
    target = manifest["target"]
    table = "shifted/routes.json" if target == "to-go" else "routes.json"
    router = read_json((app / table).read_bytes())
    require(
        isinstance(router, dict)
        and router.get("format") == "shifter-routes-v1"
        and router.get("issues") == []
        and isinstance(router.get("routes"), list)
        and len(router["routes"]) == manifest["routes"],
        "inconsistent native route table",
    )
    seen = set()
    for route in router["routes"]:
        require(
            isinstance(route, dict)
            and all(
                isinstance(route.get(k), str) and route[k].strip()
                for k in ("method", "path", "target")
            ),
            "invalid native registration",
        )
        method, path = route["method"], route["path"]
        require(
            method in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"},
            "unsupported native route method",
        )
        route_pattern(method, path, "ruby")
        require((method, path) not in seen, "repeated native registration")
        seen.add((method, path))
    return target, len(seen), router_options(router, rails=target == "to-go")


def reproduce_native(
    root,
    executable,
    *,
    source,
    ruby=None,
    audit_gaps=False,
    evidence=None,
    test_plan=None,
):
    """Return no route identifiers, generated code or tool output."""
    report = {"version": 1, "scope": _SCOPE, "result": "unknown"}
    try:
        require(source is not None, "expected original source")
        with snapshots([root], executable, source=source, ruby=ruby) as inputs:
            app = inputs.apps[0]
            require(
                not (inputs.source / "shifter-native.json").exists()
                and not any(
                    (directory / name).exists()
                    for directory in (inputs.source, app)
                    for name in ("shifter.json", "shifter-project.json")
                ),
                "expected original source and one native output",
            )
            target, routes, options = _registrations(app)
            require(target != "to-go" or ruby is not None, "Rails source requires Ruby")
            files = reproduced_files(
                inputs, ["native", *options, target, inputs.source]
            )
            report.update(target=target, files=files, routes=routes)
            if audit_gaps or evidence is not None or test_plan is not None:
                reason = audit(
                    report, app, inputs.source, evidence, test_plan=test_plan
                )
                if reason:
                    return {**report, "reason": reason}
            return {**report, "result": "reproduced"}
    except Unsupported as exc:
        return {**report, "reason": str(exc)}
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return {**report, "reason": "failed to read or regenerate native output"}
