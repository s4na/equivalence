"""Check native Go and Rails output without compiling or executing either app."""

import re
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
        and set(manifest) - {"all_functions"} == {"format", "target", "routes"}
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
    options = router_options(router, rails=target == "to-go")
    if "all_functions" in manifest:
        require(
            target == "to-rails" and manifest["all_functions"] is True,
            "invalid Go declaration option",
        )
        options.append("--all-functions")
    return target, len(seen), options


# Account for module syntax without interpreting dependencies. Exclude
# godebug in either form, as it can restore legacy ServeMux behavior.
_BLOCK_DIRECTIVES = {"require", "replace", "exclude", "retract", "tool", "ignore"}


def _check_module(source):
    """Require the ServeMux pattern semantics used by the native router."""
    manifest = source / "go.mod"
    invalid = "unsupported Go module directives"
    require(manifest.is_file() and manifest.stat().st_size <= 1024 * 1024, invalid)
    module = seen_version = in_block = False
    # No dependency resolution. Recognize enough structure to distinguish
    # a top-level go directive from comments or dependency block entries.
    for raw in manifest.read_bytes().decode("utf-8").split("\n"):
        line, comment, _ = raw.rstrip("\r").partition("//")
        require(not comment or not line or line.endswith((" ", "\t")), invalid)
        require(
            re.fullmatch(r"[\t -~]*", line)
            and not any(quote in line for quote in ('"', "`", "'"))
            and "/*" not in line,
            invalid,
        )
        fields = line.split()
        if not fields:
            continue
        directive, *values = fields
        if in_block and fields == [")"]:
            in_block = False
            continue
        if not in_block and values == ["("]:
            require(directive in _BLOCK_DIRECTIVES, invalid)
            in_block = True
            continue
        require("(" not in line and ")" not in line, invalid)
        if in_block:
            require(directive not in {"go", "module"}, invalid)
        elif directive == "module":
            require(not module and len(values) == 1, invalid)
            module = True
        elif directive == "go":
            require(not seen_version and len(values) == 1, invalid)
            match = re.fullmatch(
                r"1\.([1-9][0-9]*)(?:(?:\.|rc|beta)(?:0|[1-9][0-9]*))?", values[0]
            )
            require(match and int(match[1]) >= 22, "expected Go 1.22 or later")
            seen_version = True
        else:
            require(values and directive in _BLOCK_DIRECTIVES | {"toolchain"}, invalid)
    require(module and seen_version and not in_block, invalid)


def _entry(source, package):
    # Keep the original spelling until validation. Normalizing with Path
    # first would silently accept repeated slashes, "./" and empty paths.
    require(
        isinstance(package, str)
        and 0 < len(package) <= 1024
        and not package.startswith("-"),
        "invalid Go package path",
    )
    _check_module(source)
    if package == ".":
        return source
    entry = source
    for part in package.split("/"):
        require(
            re.fullmatch(r"[A-Za-z0-9_~-][A-Za-z0-9_.~-]*", part)
            and not part.endswith(".")
            and part != "vendor",
            "invalid Go package path",
        )
        entry = entry / part
        require(entry.is_dir(), "missing Go package")
        require(not (entry / "go.mod").exists(), "nested Go module")
        require(
            not any(
                (entry / name).exists()
                for name in (
                    "shifter.json",
                    "shifter-project.json",
                    "shifter-native.json",
                )
            ),
            "expected an original Go package",
        )
    return entry


def reproduce_native(
    root,
    executable,
    *,
    source,
    ruby=None,
    package=None,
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
            # Preserve the module for helper imports, but only inventory
            # routes registered by the selected package.
            entry = inputs.source
            if package is not None:
                require(target == "to-rails", "Go package requires Go input")
                entry = _entry(inputs.source, package)
                options.extend(["--package", package])
            files = reproduced_files(
                inputs, ["native", *options, target, inputs.source]
            )
            report.update(target=target, files=files, routes=routes)
            if audit_gaps or evidence is not None or test_plan is not None:
                reason = audit(report, app, entry, evidence, test_plan=test_plan)
                if reason:
                    return {**report, "reason": reason}
            return {**report, "result": "reproduced"}
    except Unsupported as exc:
        return {**report, "reason": str(exc)}
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return {**report, "reason": "failed to read or regenerate native output"}
