"""Trace controller responses and Jbuilder fields without rendering templates."""

import re

from .model import Unsupported, require
from .rails_collections import collection_item, iteration_source
from .rails_index import literal_names
from .rails_params import name_of, options
from .rails_schema import schema_columns
from .syntax import children, field, literal, text

_NO_COLUMNS = ("only", ())
_NAME = re.compile(r"[\w-]+(?:/[\w-]+)*")


def pointer(prefix, key):
    return prefix + "/" + key.replace("~", "~0").replace("/", "~1")


def render_action(ctx, env):
    """The routed action selects the template, even when a helper renders it."""
    render_view(ctx, ctx.action_template, ctx.instance_variables(env))


def render_view(ctx, template, env, prefix=""):
    """Resolve one JSON view and its literal partials, isolating partial locals."""
    _View(ctx).render(template, env.copy(), prefix)


def render_partial(ctx, node, env, options):
    """Use the same local variable rules as a partial reached from Jbuilder."""
    bindings = {
        k: v
        for k, v in options.items()
        if k in ("partial", "locals", "as", "object", "collection")
    }
    _View(ctx).partial(node, env, "", [], bindings, "collection" in bindings)


class _View:
    def __init__(self, ctx):
        self.ctx = ctx
        self.stack = []
        self.remaining = 64

    def render(self, name, env, prefix, caller=None):
        if not name or not _NAME.fullmatch(name):
            self.ctx.gap("dynamic or invalid JSON template", caller)
            return
        if name in self.stack or len(self.stack) >= 16 or not self.remaining:
            self.ctx.gap("recursive or excessive JSON templates", caller)
            return
        self.remaining -= 1
        source = self.ctx.parse(f"app/views/{name}.json.jbuilder")
        if source is not None:
            self.stack.append(name)
            start = len(self.ctx.queries)
            self.visit(source, env, prefix)
            # A template or partial can be skipped, cached or repeated.
            # Writes during rendering are candidates, never definite effects.
            if any(q["kind"] == "write" for q in self.ctx.queries[start:]):
                self.ctx.gap("conditional database write during rendering", source)
            self.stack.pop()

    def bind(self, env, name, value, node):
        if value is None:
            env.pop(name, None)
            self.ctx.gap("unresolved template binding", node)
        else:
            env[name] = self.ctx.emit("binding", name, node, [value])

    def visit(self, node, env, prefix):
        if node is None:
            return
        kind = node.type
        if kind in ("program", "body_statement", "block_body", "then", "else"):
            for item in children(node):
                self.visit(item, env, prefix)
        elif kind == "call" and text(field(node, "receiver")) == "json":
            self.build(node, env, prefix)
        elif kind == "assignment":
            self.ctx.expr(node, env)
        elif kind in (
            "if",
            "unless",
            "elsif",
            "if_modifier",
            "unless_modifier",
            "case",
        ):
            self.branches(node, env, prefix)
        else:
            self.ctx.gap("unsupported JSON template statement", node)

    def branches(self, node, env, prefix):
        # Presence of a key and its value can depend on different inputs.
        guards = []
        paths = []
        states = []
        for branch, guard in self.ctx.alternatives(node, env):
            guards.append(guard)
            self.ctx.guards.append(guard)
            before = self.ctx.writes
            self.ctx.writes = before.copy()
            local = env.copy()
            self.visit(branch, local, prefix)
            states.append(self.ctx.writes)
            self.ctx.writes = before
            paths.append(local)
            self.ctx.guards.pop()
        self.ctx.merge_writes(states, node, guards)
        self.ctx.merge_locals(env, paths, node, guards)

    def build(self, node, env, prefix):
        method = text(field(node, "method"))
        args = children(field(node, "arguments"))
        block = field(node, "block")
        if method in ("cache!", "cache_if!"):
            # Cache keys are not the values serialized inside the block.
            self.visit(field(block, "body"), env.copy(), prefix)
            return
        if method == "set!":
            name = name_of(args.pop(0)) if args else None
            if name is None:
                self.ctx.gap("dynamic JSON key", node)
                return
            prefix = pointer(prefix, name)
        elif method.endswith("!") and method not in (
            "extract!",
            "partial!",
            "array!",
            "child!",
        ):
            self.ctx.gap("unsupported Jbuilder directive", node)
            return
        elif method and not method.endswith("!"):
            prefix = pointer(prefix, method)

        options = {}
        while args and args[-1].type == "pair":
            pair = args.pop()
            key = name_of(field(pair, "key"))
            if not key or key in options:
                self.ctx.gap("dynamic JSON options", pair)
                return
            options[key] = field(pair, "value") or field(pair, "key")

        if method == "array!" and len(args) == 1 and not options and not block:
            # Known arrays carry their own dimensions into serialization.
            value = iteration_source(self.ctx, self.ctx.expr(args[0], env), node)
            if value not in self.ctx.elements:
                prefix += "/*"
            _serialize(self.ctx, value, node, prefix)
            return

        collection = (
            method == "array!" or "collection" in options or bool(args and block)
        )
        if collection or (method == "child!" and not prefix.endswith("/*")):
            prefix += "/*"
        if method == "partial!" or "partial" in options:
            if method != "partial!" and ("as" not in options or not args):
                self.ctx.gap("missing inline partial object or alias", node)
                return
            self.partial(node, env, prefix, args, options, collection)
            return
        if options:
            self.ctx.gap("unsupported JSON options", node)
            return
        value = self.ctx.expr(args[0], env) if args else None
        if collection:
            value = iteration_source(self.ctx, value, node)
        if block:
            local = env.copy()
            params = children(field(block, "parameters"))
            if args:
                if len(params) != 1 or params[0].type != "identifier":
                    self.ctx.gap("unsupported JSON collection binding", node)
                    return
                self.ctx.guards.append(self.ctx.collection_guard(value, node))
                value = collection_item(self.ctx, value, node)
                self.bind(local, text(params[0]), value, params[0])
            self.visit(field(block, "body"), local, prefix)
            if args:
                self.ctx.guards.pop()
        elif len(args) > 1:
            if collection:
                self.ctx.guards.append(self.ctx.collection_guard(value, node))
                value = collection_item(self.ctx, value, node)
            # Supports json.(row, :a, :b), extract!, and array! with keys.
            for arg in args[1:]:
                key = name_of(arg)
                if key is None:
                    self.ctx.gap("dynamic JSON attribute", arg)
                    continue
                prop = self.ctx.read_attribute(value, key, arg, env)
                _serialize(self.ctx, prop, arg, pointer(prefix, key))
            if collection:
                self.ctx.guards.pop()
        elif args and method not in ("", "extract!"):
            _serialize(self.ctx, value, node, prefix)
        else:
            self.ctx.gap("missing JSON value", node)

    def partial(self, node, env, prefix, args, options, collection):
        target = options.pop("partial", None)
        if target is None and args:
            target = args.pop(0)
        try:
            path = literal(target)
        except Unsupported:
            self.ctx.gap("dynamic JSON partial", node)
            return
        if not _NAME.fullmatch(path):
            self.ctx.gap("invalid JSON partial", node)
            return
        directory, _, name = path.rpartition("/")
        if not directory:
            directory = (
                self.stack[-1].rpartition("/")[0] if self.stack else self.ctx.path
            )
        template = (directory + "/" if directory else "") + "_" + name
        local = self.ctx.instance_variables(env)
        options.pop("cached", None)
        alias = options.pop("as", None)
        source = options.pop("collection", None) or options.pop("object", None)
        positional = source is None and bool(args)
        if positional:
            source = args.pop(0)
        if args or (alias and not source) or "object" in options:
            self.ctx.gap("unsupported JSON partial binding", node)
            return
        if source is not None:
            key = name_of(alias) if alias else name
            if not key or key in options or (alias and alias.type == "hash_key_symbol"):
                self.ctx.gap("dynamic JSON partial alias", node)
                return
            options[key] = source
        extra = options.pop("locals", None)
        if extra is not None:
            if extra.type != "hash":
                self.ctx.gap("dynamic JSON partial locals", extra)
                return
            for pair in children(extra):
                key = name_of(field(pair, "key"))
                if not key or key in options:
                    self.ctx.gap("dynamic JSON partial local", pair)
                    return
                options[key] = field(pair, "value") or field(pair, "key")
        guard = None
        for key, arg in options.items():
            value = (
                env.get(text(arg))
                if arg.type == "hash_key_symbol"
                else self.ctx.expr(arg, env)
            )
            if (
                not collection
                and arg is source
                and positional
                and text(field(node, "method")) != "partial!"
                and (value in self.ctx.many or value in self.ctx.elements)
            ):
                # Named attributes with a partial accept both records and
                # collections. A partial's arbitrary local is not a collection.
                collection = True
                prefix += "/*"
            if collection and arg is source:
                value = iteration_source(self.ctx, value, arg)
                guard = self.ctx.collection_guard(value, arg)
                value = collection_item(self.ctx, value, arg)
            self.bind(local, key, value, arg)
        if guard is not None:
            self.ctx.guards.append(guard)
        self.render(template, local, prefix, node)
        if guard is not None:
            self.ctx.guards.pop()


def _json_columns(args, opts):
    """Active Model applies only before except. A dynamic filter may omit any column."""
    if (
        len(opts) != len(args)
        or None in opts
        or {"serializer", "each_serializer"} & opts.keys()
    ):
        return _NO_COLUMNS
    for key in ("only", "except"):
        if key not in opts or text(opts[key]) in ("nil", "false"):
            continue
        names = literal_names(opts[key])
        if opts[key] is None or not all(names):
            return _NO_COLUMNS
        return (key, frozenset(names))
    return None


def _json_format(formats):
    """Only a single literal JSON format can select a Jbuilder template."""
    if formats is not None and formats.type == "array":
        items = children(formats)
        return len(items) == 1 and text(items[0]) == ":json"
    return text(formats) == ":json"


def response(ctx, name, node, env):
    if ctx.in_after:
        ctx.gap("response inside an after callback", node)
        return
    args = children(field(node, "arguments"))
    if name == "respond_to":
        block = field(node, "block")
        params = children(field(block, "parameters"))
        if len(params) != 1:
            ctx.gap("dynamic respond_to", node)
            return
        for call in children(field(block, "body")):
            if (
                text(field(call, "receiver")) == text(params[0])
                and text(field(call, "method")) == "json"
            ):
                ctx.expr(field(field(call, "block"), "body"), env)
                return
        ctx.gap("no literal JSON format", node)
        ctx.implicit = None
        return
    ctx.implicit = None
    opts = options(args)
    status = args[0] if name == "head" and args else opts.get("status")
    ctx.emit("response", name, node, [ctx.expr(status, env)] if status else [])
    if name == "head":
        return
    if "json" in opts:
        value = _json_value(ctx, opts["json"], env, "", _json_columns(args, opts))
        if (
            name == "render"
            and len(args) == len(opts)
            and opts.keys() <= {"json", "status"}
            and all(field(arg, "key").type == "hash_key_symbol" for arg in args)
            and not field(node, "block")
            and value in ctx.types
        ):
            _schema_fields(ctx, value, opts["json"])
        return
    if "formats" in opts and not _json_format(opts["formats"]):
        ctx.gap("unsupported render formats", node)
        return
    if "partial" in opts:
        render_partial(ctx, node, env, opts)
        return
    if (
        len(args) == 2
        and set(opts) == {"formats", "layout"}
        and all(field(a, "key").type == "hash_key_symbol" for a in args)
        and text(opts["layout"]) == "false"
        and not field(node, "block")
        and "self" not in env
        and ctx.controller
        and "render" not in ctx.controller.methods
    ):
        render_action(ctx, env)
        return
    target = opts.get("template") or opts.get("action") or (args[0] if args else None)
    view = name_of(target)
    if not view:
        ctx.gap("dynamic render target", node)
        return
    render_view(ctx, view if "/" in view else ctx.path + "/" + view, env)


def _json_value(ctx, node, env, prefix, columns):
    if node.type == "hash":
        # A filtered hash first selects keys by Ruby type. Without that
        # information we cannot tell if the record itself is included.
        if columns:
            columns = _NO_COLUMNS
        for pair in children(node):
            key = name_of(field(pair, "key"))
            if not key:
                ctx.gap("dynamic JSON key", pair)
                continue
            path = pointer(prefix, key)
            if field(pair, "value"):
                _json_value(ctx, field(pair, "value"), env, path, columns)
            else:
                _serialize(ctx, ctx.pair_value(pair, env), pair, path, columns=columns)
        return
    value = ctx.expr(node, env)
    _serialize(ctx, value, node, prefix, columns=columns)
    return value


def _schema_fields(ctx, value, node):
    """Supplement the unresolved root only for direct, unprojected queries."""
    columns = schema_columns(ctx, value)
    if not columns:
        return
    prefix = "/*" if value in ctx.many else ""
    record = collection_item(ctx, value, node)
    for key, declaration in columns.items():
        prop = ctx.property(record, key, declaration)
        ctx.emit("output", pointer(prefix, key), node, [prop])


def _serialize(ctx, value, node, prefix, guards=(), columns=None):
    ctx.steps += 1
    require(ctx.steps <= 30000, "expression limit exceeded")
    if value in ctx.elements or value in ctx.fields:
        guards = (*guards, *ctx.nodes[value].get("guards", ()))
        if value in ctx.elements:
            for item in ctx.elements[value]:
                _serialize(ctx, item, node, prefix + "/*", guards, columns)
        else:
            if columns:
                columns = _NO_COLUMNS
            for key, child in ctx.fields[value].items():
                _serialize(ctx, child, node, pointer(prefix, key), guards, columns)
        return
    parents = [value, *guards]
    if value in ctx.types or value is None:
        ctx.gap("implicit serialization fields", node)
    if (
        ctx.writes
        and value in ctx.types
        and value not in ctx.many
        and ctx.record_receiver(value)
    ):
        parents.extend(ctx.record_writes(value, columns))
    ctx.emit("output", prefix, node, parents)
