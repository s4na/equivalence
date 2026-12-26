"""Inventory Rails features that need independent runtime evidence.

Signals are fixed framework vocabulary and path categories. Never include the
source or argument values in the report, even for dynamic configuration.
"""

import hashlib
import json
import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

import tree_sitter_ruby
from tree_sitter import Language, Parser

from .discovery import children, field, text, walk
from .model import require
from .rails_params import name_of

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

# Only literal framework selectors and constants may become signal labels.
_METHODS = {
    "models": "attribute enum serialize store store_accessor normalizes accepts_nested_attributes_for",
    "validations": "validates validate validates_with validates_each validates_associated valid? invalid?",
    "callbacks": "set_callback skip_callback define_callbacks run_callbacks",
    "associations": "belongs_to has_one has_many has_and_belongs_to_many delegated_type",
    "queries": "where joins includes preload eager_load group having order reorder limit offset pluck find find_by find_by_sql find_each find_in_batches in_batches scope default_scope select_all exec_query update_all insert_all upsert_all delete_all",
    "transactions": "transaction with_lock lock! after_all_transactions_commit",
    "databases": "connects_to connected_to connected_to_many establish_connection current_role current_shard",
    "encryption": "encrypts encrypt_fixtures",
    "composite_keys": "query_constraints extract_value",
    "controllers": "params permit permit! expect expect! redirect_to redirect_back send_data send_file respond_to render head",
    "api": "api_only",
    "middleware": "middleware insert_before insert_after",
    "routes": "resources resource namespace concern concerns draw constraints direct resolve",
    "engines": "mount isolate_namespace",
    "views": "render layout content_for render_to_string",
    "helpers": "helper helper_method link_to number_to_currency url_for",
    "forms": "form_with form_for form_tag fields_for button_to",
    "cache": "cache cache_if cache_unless cache_key cache_key_with_version fresh_when stale? expires_in expires_now cache_store",
    "i18n": "translate localize with_locale locale time_zone use_zone in_time_zone",
    "jobs": "perform_later perform_now perform_all_later perform_async perform_in perform_at queue_as retry_on discard_on queue_adapter",
    "storage": "has_one_attached has_many_attached purge_later rails_blob_path active_storage",
    "mailers": "deliver_now deliver_later mail action_mailer",
    "mailboxes": "bounce_with",
    "rich_text": "has_rich_text rich_text_area",
    "cable": "stream_from stream_for broadcast_to",
    "hotwire": "turbo_frame_tag turbo_stream turbo_stream_from broadcasts_to broadcast_replace_to broadcast_append_to",
    "configuration": "load_defaults configure after_initialize to_prepare on_load",
    "autoload": "autoload autoload_paths eager_load_paths autoload_lib autoload_lib_once",
    "extensions": "delegate delegate_missing_to class_attribute mattr_accessor blank? present? presence deep_symbolize_keys constantize safe_constantize",
    "notifications": "instrument subscribe unsubscribe",
    "security": "protect_from_forgery skip_forgery_protection has_secure_password authenticate_or_request_with_http_basic authenticate_or_request_with_http_token sanitize html_safe raw content_security_policy filter_parameters",
    "sessions": "session session_store cookies flash reset_session",
    "errors": "rescue_from rescue_responses report_exception logger",
    "dynamic": "send __send__ public_send define_method define_singleton_method class_eval module_eval instance_eval eval constantize safe_constantize const_get method_missing",
}
_CONSTANTS = {
    "models": "ActiveRecord ActiveModel ApplicationRecord",
    "controllers": "ActionController ApplicationController",
    "api": "ActionController::API",
    "middleware": "Rack ActionDispatch",
    "engines": "Rails::Engine Rails::Railtie",
    "views": "ActionView",
    "i18n": "I18n",
    "jobs": "ActiveJob ApplicationJob Sidekiq SolidQueue",
    "storage": "ActiveStorage",
    "mailers": "ActionMailer ApplicationMailer",
    "mailboxes": "ActionMailbox ApplicationMailbox",
    "rich_text": "ActionText",
    "cable": "ActionCable ApplicationCable",
    "hotwire": "Turbo Stimulus",
    "extensions": "ActiveSupport::Concern ActiveSupport::CurrentAttributes",
    "notifications": "ActiveSupport::Notifications",
    "encryption": "ActiveRecord::Encryption",
    "autoload": "Zeitwerk",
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


def _index(groups):
    index = defaultdict(list)
    for group, words in groups.items():
        for key in words.split():
            index[key].append(group)
    return index


_CALLS = _index(_METHODS)
_NAMES = _index(_CONSTANTS)
_CALLBACK = re.compile(
    r"(?:skip_|append_|prepend_)?(?:before|after|around)_(?:action|validation|save|create|update|destroy|touch|find|initialize|rollback|(?:create_|update_|destroy_|save_)?commit|perform|enqueue)"
)
_BARE = {
    "has_secure_password",
    "protect_from_forgery",
    "skip_forgery_protection",
    "turbo_stream",
    "params",
    "session",
    "cookies",
    "flash",
}


def _signals(node):
    if node.type in {"constant", "scope_resolution"}:
        name = text(node).removeprefix("::")
        for group in _NAMES.get(name, ()):
            yield group, name
        return
    if (
        node.type == "identifier"
        and node.parent
        and (
            field(node.parent, "object") == node
            or field(node.parent, "receiver") == node
            or node.parent.type in {"body_statement", "program", "block_body"}
        )
    ):
        name = text(node)
        if name in _BARE:
            for group in _CALLS[name]:
                yield group, name
        return
    if (
        node.type in {"method", "singleton_method"}
        and text(field(node, "name")) == "method_missing"
    ):
        yield "dynamic", "method_missing"
        return
    if node.type != "call":
        return
    name = text(field(node, "method"))
    receiver = (
        text(field(node, "receiver")) if name in {"t", "l", "zone", "error"} else None
    )
    for group in _CALLS.get(name, ()):
        yield group, name
    if _CALLBACK.fullmatch(name):
        yield "callbacks", name
        if name.endswith(("_enqueue", "_perform")):
            yield "jobs", name
    if name.startswith("validates_"):
        yield "validations", "validates_*"
    if name in {"t", "l"} and receiver in {"", "I18n"}:
        yield "i18n", name
    if name == "zone" and receiver == "Time":
        yield "i18n", "Time.zone"
    if name == "error" and receiver == "Rails":
        yield "errors", "Rails.error"
    if (
        name == "primary_key"
        and field(node.parent, "right")
        and field(node.parent, "right").type == "array"
    ):
        yield "composite_keys", "primary_key array"
    if name == "create_table" and any(
        name_of(field(arg, "key")) == "primary_key"
        and field(arg, "value")
        and field(arg, "value").type in {"array", "symbol_array"}
        for arg in children(field(node, "arguments"))
        if arg.type == "pair"
    ):
        yield "composite_keys", "primary_key array"
    if name in _METHODS["associations"].split():
        options = {
            name_of(field(arg, "key")): field(arg, "value")
            for arg in children(field(node, "arguments"))
            if arg.type == "pair"
        }
        for option in sorted(
            options.keys()
            & {
                "before_add",
                "after_add",
                "before_remove",
                "after_remove",
                "dependent",
                "touch",
                "autosave",
                "counter_cache",
            }
        ):
            yield "callbacks", option
        if (
            name == "belongs_to"
            and text(options.get("optional")) != "true"
            and text(options.get("required")) != "false"
        ):
            yield "validations", "belongs_to presence"
    if name in {"pin", "pin_all_from"}:
        args = children(field(node, "arguments"))
        if args and (name_of(args[0]) or "").startswith("@hotwired/"):
            yield "hotwire", "Hotwire import"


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
            for group, label in _signals(node):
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
