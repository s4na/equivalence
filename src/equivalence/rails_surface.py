"""Inventory Rails features that need independent runtime evidence.

Signals are fixed framework vocabulary and path categories. Never include the
source or argument values in the report, even for dynamic configuration.
"""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import tree_sitter_ruby
from tree_sitter import Language, Parser

from .model import require
from .rails_signals import signals
from .syntax import field, walk

# Each observed family needs a specific check beyond source discovery.
_REVIEW = {
    "models": "Compare type casts, defaults, serialized attributes, dirty state and row reloads.",
    "schema": "Check migrations against the running schema, constraints and database defaults.",
    "validations": "Test omitted, blank and invalid input, saved rows and validation errors.",
    "callbacks": "Observe callback order, aborted actions and effects after commit or rollback.",
    "associations": "Check foreign keys, optional and missing parents, cascades and collection changes.",
    "queries": "Compare executed SQL, binds, loaded records, ordering and lazy queries.",
    "transactions": "Observe locks, nested transactions, commit visibility and rollback.",
    "databases": "Verify role, shard and replica selection with independent connections.",
    "encryption": "Check encrypted attributes through authorized reads and equality lookups.",
    "composite_keys": "Exercise multi-column lookups and the order of key components.",
    "controllers": "Compare accepted parameters, negotiation, status, redirects and headers.",
    "api": "Check the enabled middleware, accepted formats and response body.",
    "middleware": "Observe the actual Rack stack, changed requests and short-circuited responses.",
    "routes": "Check verbs, helpers, constraints, nested scopes and dispatch order.",
    "engines": "Verify isolated namespaces, mounted routes, plugin hooks and initializers.",
    "views": "Render layouts and partials with real assigns, escaping and content negotiation.",
    "helpers": "Compare generated links, formatting and escaped content.",
    "forms": "Submit rendered forms and check nested fields, HTTP method and validation messages.",
    "cache": "Compare cold, warm and expired entries, invalidation and conditional responses.",
    "i18n": "Repeat per locale and time zone, including fallback and date boundaries.",
    "jobs": "Observe enqueue, arguments, retries, callbacks, scheduling and child work.",
    "storage": "Check uploads, attachment changes, variants and cleanup with disposable storage.",
    "mailers": "Capture recipients, headers, attachments, delivery and delayed work in a test sink.",
    "mailboxes": "Replay incoming messages, dispatch, rejection and resulting work.",
    "rich_text": "Check rendered HTML, sanitization, embedded attachments and persisted content.",
    "cable": "Use test clients to check subscriptions, permissions and received broadcasts.",
    "assets": "Resolve built asset URLs, digests and missing files.",
    "javascript": "Exercise the page in a browser and record network requests and DOM changes.",
    "hotwire": "Observe Turbo frames and streams and Stimulus controller actions in a browser.",
    "configuration": "Check the effective environment, initialization order and defaults.",
    "autoload": "Verify constant resolution and eager loading under the selected environment.",
    "extensions": "Check core extensions, implicit conversions and mixed-in methods in Ruby.",
    "notifications": "Capture emitted events and subscriber effects within each operation.",
    "security": "Verify access controls, request forgery checks, sanitization and sensitive output.",
    "sessions": "Compare first and subsequent requests, signed cookies, session resets and flash.",
    "errors": "Exercise exception handling, logging, reporting and the response after an error.",
    "deployment": "Verify configured server processes, connection pools and concurrency.",
    "tasks": "Run commands in an isolated environment and check exit status and effects.",
    "generators": "Review generated code and templates separately from the loaded application.",
    "testing": "Check fixture assumptions and overrides against the effective test environment.",
    "dynamic": "Resolve the actual receiver, generated methods and dispatch target at runtime.",
}

_PATHS = {
    "models": "app/models/",
    "schema": "db/migrate/ db/schema.rb db/structure.sql",
    "controllers": "app/controllers/",
    "middleware": "app/middleware/ lib/middleware/ config.ru",
    "routes": "config/routes.rb config/routes/",
    "views": "app/views/",
    "helpers": "app/helpers/",
    "i18n": "config/locales/",
    "jobs": "app/jobs/ app/workers/ config/queue.yml config/recurring.yml config/sidekiq.yml",
    "storage": "config/storage.yml",
    "mailers": "app/mailers/ app/views/layouts/mailer.",
    "mailboxes": "app/mailboxes/",
    "cable": "app/channels/ config/cable.yml app/javascript/channels/",
    "assets": "app/assets/ lib/assets/ config/initializers/assets.rb",
    "javascript": "app/javascript/ config/importmap.rb package.json",
    "hotwire": "app/javascript/controllers/",
    "configuration": "config/application.rb config/environment.rb config/environments/ config/initializers/ config/database.yml",
    "autoload": "config/boot.rb",
    "deployment": "config/puma.rb config/deploy.yml Dockerfile Procfile",
    "tasks": "lib/tasks/ Rakefile bin/rails",
    "generators": "lib/generators/ lib/templates/",
    "testing": "test/ spec/",
}
_SKIP = {
    "tmp",
    "node_modules",
    "vendor",
    "log",
    "storage",
    "coverage",
    "build",
    "dist",
    "reports",
    "public",
    "credentials",
}
_FILE_LIMIT = 4096
_BYTE_LIMIT = 32 * 1024 * 1024
_HIT_LIMIT = 40


def _erb(data):
    # Preserve source lines. Parse the embedded fragments together so that a
    # block can open and close in different tags. Never evaluate templates.
    code = bytearray()
    pos = 0
    while (start := data.find(b"<%", pos)) >= 0:
        end = data.find(b"%>", start + 2)
        if end < 0:
            return None
        code.extend(b"\n" * data[pos:start].count(b"\n"))
        fragment = data[start + 2 : end]
        if fragment.startswith((b"%", b"#")):
            code.extend(b"\n" * fragment.count(b"\n"))
        else:
            code.extend(
                fragment.removeprefix(b"-").removeprefix(b"=").removesuffix(b"-") + b";"
            )
        pos = end + 2
    return bytes(code)


def _forwarding(sources):
    """Ask Prism once for valid anonymous block forwards in otherwise rejected files."""
    script = Path(__file__).resolve().parent / "native/forwarding.rb"
    try:
        with TemporaryDirectory() as cwd:
            result = subprocess.run(
                ["ruby", "--disable-gems", str(script)],
                env={"PATH": os.environ.get("PATH", os.defpath)},
                cwd=cwd,
                input=json.dumps([data.decode() for data in sources.values()]),
                capture_output=True,
                timeout=20,
                check=True,
                text=True,
            )
        return dict(
            zip(sources, map(json.loads, result.stdout.splitlines()), strict=True)
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


class _Report:
    def __init__(self):
        self.parser = Parser(Language(tree_sitter_ruby.language()))
        self.surfaces = {}
        self.pending = {}
        self.dynamic_sites = []
        self.gaps = []
        self.files = self.bytes = 0
        self.truncated = False

    def gap(self, file, reason, line=None):
        if len(self.gaps) >= 128:
            self.truncated = True
            return
        self.gaps.append(
            {"file": file, "reason": reason, **({"line": line} if line else {})}
        )

    def signal(self, group, file, label, line=1):
        surface = self.surfaces.setdefault(
            group, {"review": _REVIEW[group], "hits": 0, "evidence": []}
        )
        row = {"file": file, "line": line, "signal": label}
        if row in surface["evidence"]:
            return
        surface["hits"] += 1
        if len(surface["evidence"]) < _HIT_LIMIT:
            surface["evidence"].append(row)
        else:
            self.truncated = True

    def inspect(self, path, file):
        self.files += 1
        relative = re.sub(r"^(?:engines|plugins)/[^/]+/", "", file)
        if relative != file:
            self.signal("engines", file, "engine directory")
        for family, prefixes in _PATHS.items():
            if any(
                relative.startswith(prefix)
                if prefix.endswith(("/", "."))
                else relative == prefix
                for prefix in prefixes.split()
            ):
                self.signal(family, file, "file location")
        if ".turbo_stream." in file:
            self.signal("hotwire", file, "stream template")
        if relative.startswith(("test/", "spec/", "lib/templates/")):
            return
        if relative.startswith("app/views/") and file.endswith(
            (".haml", ".slim", ".builder")
        ):
            self.gap(file, "unparsed template language")
            return
        if not (
            file.endswith((".rb", ".jbuilder", ".rake", ".erb"))
            or relative in {"Rakefile", "config.ru"}
        ):
            return
        if file.endswith(".erb") and not relative.startswith("app/views/"):
            return
        with path.open("rb") as stream:
            data = stream.read(4 * 1024 * 1024 + 1)
        self.bytes += len(data)
        if len(data) > 4 * 1024 * 1024:
            self.gap(file, "oversized source")
            self.truncated = True
            return
        if self.bytes > _BYTE_LIMIT:
            self.gap(file, "source budget exceeded")
            return
        if file.endswith(".erb"):
            data = _erb(data)
            if data is None:
                self.gap(file, "unfinished template tag")
                return
        try:
            data.decode()
        except UnicodeDecodeError:
            self.gap(file, "unsupported encoding")
            return
        tree = self.parser.parse(data)
        if tree.root_node.has_error and b"&" in data and file.endswith(".rb"):
            self.pending[file] = data
            return
        self.inspect_tree(file, tree, data)

    def retry_forwarding(self):
        if not self.pending:
            return
        positions = _forwarding(self.pending)
        for file, data in self.pending.items():
            offsets = positions.get(file)
            if not offsets or any(data[i : i + 1] != b"&" for i in offsets):
                self.gap(file, "unparsed Ruby or template")
                continue
            # Supply an explicit block operand only for lexical feature lookup.
            # Keep line numbers and never compile or execute the transformed text.
            parts = []
            start = 0
            for offset in offsets:
                parts.append(data[start : offset + 1])
                start = offset + 1
            parts.append(data[start:])
            self.inspect_tree(file, self.parser.parse(b"nil".join(parts)), data)

    def inspect_tree(self, file, tree, source):
        if tree.root_node.has_error:
            self.gap(file, "unparsed Ruby or template")
            return
        digest = None
        for node in walk(tree.root_node):
            for group, label in signals(node):
                self.signal(group, file, label, node.start_point.row + 1)
                if group == "dynamic":
                    if len(self.dynamic_sites) >= 4096:
                        self.truncated = True
                        return
                    digest = digest or hashlib.sha256(source).hexdigest()
                    line = (field(node, "method") or node).start_point.row + 1
                    site = {
                        "file": file,
                        "line": line,
                        "signal": label,
                        "source_sha256": digest,
                    }
                    self.dynamic_sites.append(site)
                    self.gaps.append(
                        {**site, "reason": "resolve dynamic dispatch at runtime"}
                    )


def rails_surface(root):
    """Collect bounded review prompts. Even an empty result cannot certify coverage."""
    root = Path(root)
    require(root.is_dir() and not root.is_symlink(), "expected a Rails directory")
    report = _Report()

    def unreadable(_):
        report.gap(".", "unreadable directory")

    for base, dirs, files in os.walk(root, onerror=unreadable):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in _SKIP)
        for name in dirs:
            path = Path(base) / name
            if path.is_symlink():
                report.gap(str(path.relative_to(root)), "symlink skipped")
        for name in sorted(files):
            if (
                name.startswith(".")
                or name.endswith((".key", ".pem", ".enc"))
                or name.split(".")[0] in {"credentials", "secrets"}
            ):
                continue
            path = Path(base) / name
            file = str(path.relative_to(root))
            if path.is_symlink() or not path.is_file():
                report.gap(file, "non-regular file skipped")
                continue
            if report.files >= _FILE_LIMIT:
                report.truncated = True
                report.gap(file, "source budget exceeded")
                break
            try:
                report.inspect(path, file)
            except OSError:
                report.gap(file, "unreadable source")
            if report.bytes > _BYTE_LIMIT:
                report.truncated = True
                break
        if (
            report.bytes > _BYTE_LIMIT
            or report.files >= _FILE_LIMIT
            and report.truncated
        ):
            break
    report.retry_forwarding()
    return {
        "scope": "static_candidates",
        "dynamic_sites": report.dynamic_sites,
        "files": report.files,
        "surfaces": report.surfaces,
        # Gems, configuration and metaprogramming can enable features without
        # a recognizable source location. Keep each review prompt visible.
        "unobserved": {
            group: review
            for group, review in _REVIEW.items()
            if group not in report.surfaces
        },
        "gaps": report.gaps,
        "truncated": report.truncated,
    }
