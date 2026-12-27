"""Trace potential data paths through one Rails JSON action, without booting it."""

import re
from typing import NamedTuple

from .discovery import children, field, text
from .model import Unsupported, require
from .rails_builders import build_record
from .rails_callbacks import validate
from .rails_index import Index, literal_names
from .rails_params import name_of, options, parameters
from .rails_presenters import (
    record_identity,
    reflected_name,
    reflection,
    route_arguments,
)
from .rails_queries import Relations
from .rails_routes import resolve_route
from .rails_search import search_operation
from .rails_views import pointer, render_partial, render_view

_NO_COLUMNS = ("only", ())
_COLLECTION_READERS = {
    "size",
    "length",
    "empty?",
    "any?",
    "none?",
    "one?",
    "many?",
    "blank?",
    "present?",
}


def _args(node):
    return children(field(node, "arguments"))


def _body(node):
    return field(node, "body")


def _block_args(node):
    return children(field(node, "parameters"))


def _instance(env):
    return {k: v for k, v in env.items() if k.startswith("@")}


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


class _EndPath(Exception):
    """An explicit return ended just this path through the current method."""


class _Exit(NamedTuple):
    value: int | None
    writes: dict
    variables: dict
    guards: tuple


class Trace(Relations):
    def __init__(self, root, assigns=None):
        super().__init__(root)
        self.index = Index(self)
        self.controller = None
        self.stack = {}
        self.call_arguments = {}
        self.exits = []
        self.assigns = assigns or {}
        self.inferred_assignments = {}
        # None means every path already responded. Otherwise these guards
        # control whether Rails reaches the implicit view.
        self.implicit = ()
        self.steps = 0

    def geared_pagination(self):
        """Check for the library without loading Bundler or evaluating a Gemfile."""
        lock = self.root / "Gemfile.lock"
        if lock.is_symlink() or not lock.is_file():
            return False
        with lock.open("rb") as stream:
            data = stream.read(1024 * 1024)
        return bool(
            re.search(rb"(?m)^    geared_pagination \([0-9][^\r\n)]*\)\r?$", data)
        )

    def constant(self, path):
        if "::" in path:
            model, key = path.rsplit("::", 1)
            info = self.index.model(model)
        else:
            info, key = self.controller, path
        return info.constants.get(key) if info else None

    def run(self, route):
        if "possible_shadow_line" in route:
            self.gap(
                f"possible earlier route at config/routes.rb:{route['possible_shadow_line']}"
            )
        self.path = route["controller"]
        action = route["action"]
        self.controller = self.index.controller(self.path, action)
        target = self.controller.methods.get(action)
        if target is None or action in self.controller.private:
            self.gap("no public controller action")
            return self.summary(route)
        env = {}
        for callback in self.controller.callbacks:
            method = self.controller.methods.get(callback)
            if method is None:
                self.gap("unresolved callback: " + callback)
            else:
                self.invoke(callback, method, env, [], [])
                if self.implicit is None:
                    return self.summary(route)
                # The next callback and action run only on paths which have
                # not already sent a response.
                self.guards.extend(self.implicit)
                self.implicit = ()
        self.invoke(action, target, env, [], [])
        if self.implicit is not None:
            self.guards.extend(self.implicit)
            render_view(self, self.path + "/" + action, env)
        return self.summary(route)

    def invoke(self, name, method, env, args, values, receiver=None):
        if method.id in self.stack or len(self.stack) >= 20:
            self.gap("recursive or deep call", method)
            return None
        self.stack[method.id] = name
        self.call_arguments[method.id] = _block_args(method)
        local = _instance(env) if receiver is None else {"self": receiver}
        named = {
            name_of(field(a, "key")): v
            for a, v in zip(args, values)
            if a.type == "pair"
        }
        pos = iter(v for a, v in zip(args, values) if a.type != "pair")
        for param in _block_args(method):
            key = text(field(param, "name") or param)
            if param.type == "keyword_parameter":
                val = named.get(key)
            elif param.type in ("identifier", "optional_parameter"):
                val = next(pos, None)
            else:
                self.gap("unsupported method parameter", param)
                continue
            if val is None:
                val = self.expr(field(param, "value"), local)
            if val is None:
                self.gap("missing argument", param)
            local[key] = self.emit("argument", key, param, [val])
        self.exits.append([])
        depth = len(self.guards)
        try:
            value = self.expr(_body(method), local)
            self.save_exit(value, local)
        except _EndPath:
            pass
        exits = self.exits.pop()
        del self.guards[depth:]
        guards = sorted({guard for path in exits for guard in path.guards})
        self.merge_writes([path.writes for path in exits], method, guards)
        results = [path.value for path in exits if path.value is not None]
        if receiver is None:
            self.merge_locals(env, [path.variables for path in exits], method, guards)
        self.stack.pop(method.id)
        self.call_arguments.pop(method.id)
        if results:
            return self.emit("return", name, method, results)
        return None

    def save_exit(self, value, env):
        self.exits[-1].append(
            _Exit(value, self.writes.copy(), _instance(env), tuple(self.guards))
        )

    def identifier(self, name, node, env):
        if name in env:
            return env[name]
        if "self" in env:
            return self.call(node, env, name, env["self"], [])
        if name == "params":
            key = self.emit("parameter group", "params", node, [])
            self.prefixes[key] = []
            return key
        if self.controller and name in self.controller.methods:
            return self.invoke(name, self.controller.methods[name], env, [], [])
        self.gap("unresolved binding: " + name, node)
        return self.emit("unknown", name, node, [])

    def expr(self, node, env):
        if node is None:
            return None
        self.steps += 1
        require(self.steps <= 30000, "expression limit exceeded")
        kind = node.type
        if kind in (
            "body_statement",
            "block_body",
            "then",
            "else",
            "begin",
            "argument_list",
            "parenthesized_statements",
        ):
            value = None
            for item in children(node):
                if item.type in ("rescue", "ensure", "else"):
                    self.gap("exception or alternate exit not followed", item)
                    continue
                value = self.expr(item, env)
            return value
        if kind == "return":
            if not self.exits:
                self.gap("return outside a method", node)
                return None
            arguments = next(iter(children(node)), None)
            if len(children(arguments)) > 1:
                self.gap("multiple return values", node)
            value = self.expr(arguments, env)
            result = self.emit("return", "explicit", node, [value])
            self.save_exit(result, env)
            raise _EndPath
        if kind in ("block", "do_block"):
            return self.expr(_body(node) or next(iter(children(node)), None), env)
        if kind == "binary" and text(field(node, "operator")) in (
            "&&",
            "||",
            "and",
            "or",
        ):
            return self.branch(node, env)
        if kind in ("assignment", "operator_assignment"):
            left = field(node, "left")
            if left.type == "instance_variable" and "self" in env:
                self.gap("model instance state may persist between calls", left)
            conditional = text(field(node, "operator")) in ("||=", "&&=")
            value = (
                self.branch(node, env)
                if conditional
                else self.expr(field(node, "right"), env)
            )
            if left.type not in ("identifier", "instance_variable"):
                self.gap("unsupported assignment target", node)
                return value
            key = text(left)
            parents = [value]
            if kind == "operator_assignment" and not conditional and key in env:
                parents.append(env[key])
            env[key] = self.emit("binding", key, left, parents)
            return env[key]
        if kind in ("identifier", "instance_variable", "self"):
            if kind == "instance_variable" and "self" in env:
                self.gap("model instance state may persist between calls", node)
            return self.identifier(text(node), node, env)
        if kind == "super" and "self" in env:
            self.gap("inherited getter assumed", node)
            return self.property(env["self"], next(reversed(self.stack.values())), node)
        if kind == "super" or (
            kind == "call"
            and not field(node, "receiver")
            and text(field(node, "method")) == "super"
        ):
            current = next(reversed(self.stack), None)
            parent = (
                self.controller.overridden.get(current) if self.controller else None
            )
            if parent is None or "self" in env or field(node, "block"):
                self.gap("unresolved superclass call", node)
                return self.emit("unknown", "super", node)
            if kind == "super":
                args = self.call_arguments[current]
                if any(
                    arg.type not in ("identifier", "optional_parameter") for arg in args
                ):
                    self.gap("unresolved forwarded arguments", node)
                    return self.emit("unknown", "super", node)
                values = [env.get(text(field(arg, "name") or arg)) for arg in args]
            else:
                args = _args(node)
                values = [self.expr(arg, env) for arg in args]
            return self.invoke(self.stack[current], parent, env, args, values)
        if kind in ("constant", "scope_resolution"):
            name = text(node)
            key = self.emit("constant", name, node, [])
            if self.index.model(name):
                self.types[key] = name
            return key
        if kind == "element_reference":
            source = self.expr(field(node, "object"), env)
            return self.call(node, env, "[]", source, children(node)[1:])
        if kind == "call":
            name = text(field(node, "method"))
            receiver = field(node, "receiver")
            if (
                ("request" not in env or text(receiver).startswith("self."))
                and "self" not in env
                and self.controller
                and "request" not in self.controller.methods
                and not _args(node)
                and not field(node, "block")
                and (
                    (
                        name == "raw_post"
                        and text(receiver) in ("request", "self.request")
                    )
                    or (
                        name == "read"
                        and text(receiver) in ("request.body", "self.request.body")
                    )
                )
            ):
                if name == "read":
                    self.gap("request stream position unknown", node)
                return self.emit("input", "@request.body", node)
            if receiver is None and name in ("render", "head", "respond_to"):
                self.response(name, node, env)
                return None
            if name in ("find", "detect") and field(node, "block"):
                result = reflection(self, node, env)
                if result is not None:
                    return result
            source = self.expr(receiver, env) if receiver else env.get("self")
            if text(field(node, "operator")) == "&.":
                # The receiver is evaluated once. Keep the possible call and
                # its dependencies, but do not certify its conditional effects.
                self.gap("safe navigation may skip the call", node)
                guard = self.emit("guard", "not nil", receiver, [source])
                depth = len(self.guards)
                self.guards.append(guard)
                try:
                    value = self.call(node, env, name, source, _args(node))
                finally:
                    del self.guards[depth:]
                return self.emit("branch", "&.", node, [value, guard])
            return self.call(node, env, name, source, _args(node))
        if kind in (
            "case",
            "if",
            "unless",
            "elsif",
            "conditional",
            "if_modifier",
            "unless_modifier",
        ):
            return self.branch(node, env)
        if kind == "hash":
            entries = children(node)
            value = self.mapping("hash", node, self.pairs(entries, env))
            # A plain Ruby hash distinguishes symbol keys from strings.
            keys = self.literal_keys[value] = {}
            for entry in entries:
                key = field(entry, "key")
                name = name_of(key)
                if name is not None:
                    if name in keys and keys[name] != (key.type == "string"):
                        self.gap("ambiguous string and symbol keys", entry)
                    keys[name] = key.type == "string"
            return value
        if kind == "pair":
            return self.pair_value(node, env)
        if kind in ("array", "symbol_array", "string_array"):
            items = [self.expr(item, env) for item in children(node)]
            value = self.emit("transform", "array", node, items)
            self.elements[value] = items
            return value
        if kind in (
            "binary",
            "unary",
            "range",
            "interpolation",
            "string",
            "regex",
            "delimited_symbol",
            "bare_string",
            "bare_symbol",
        ):
            op = text(field(node, "operator")) or kind
            if op == "<<":
                source = self.expr(field(node, "left"), env)
                item = self.expr(field(node, "right"), env)
                if source in self.elements:
                    return self.append_items(node, source, [item])
                self.gap("possible mutation with <<", node)
                return self.emit("transform", op, node, [source, item])
            operands = [
                self.expr(n, env) for n in children(node) if n.type != "string_content"
            ]
            result = self.emit("transform", op, node, operands)
            if kind == "binary" and any(
                v in self.elements or v in self.fields for v in operands
            ):
                if op == "+" and all(
                    isinstance(self.elements.get(v), list)
                    and not self.nodes[v].get("guards")
                    for v in operands
                ):
                    # Concatenation allocates a new array. Limit cumulative
                    # expansion even when the same array is doubled repeatedly.
                    self.steps += sum(len(self.elements[v]) for v in operands)
                    require(self.steps <= 30000, "expression limit exceeded")
                    self.elements[result] = [
                        item for v in operands for item in self.elements[v]
                    ]
                else:
                    self.gap("unresolved container operator: " + op, node)
            return result
        if kind in (
            "integer",
            "float",
            "true",
            "false",
            "nil",
            "simple_symbol",
        ):
            return self.emit("literal", name_of(node) or kind, node)
        self.gap("unsupported expression: " + kind, node)
        return self.emit("unknown", kind, node)

    def alternatives(self, node, env):
        if node.type == "case":
            # Later arms depend on earlier patterns failing to match.
            guard = self.emit(
                "guard", "case", node, [self.expr(field(node, "value"), env)]
            )
            for arm in children(node):
                if arm.type == "else":
                    yield arm, guard
                    return
                if arm.type == "when":
                    matches = [
                        self.expr(item, env)
                        for pattern in children(arm)
                        if pattern.type == "pattern"
                        for item in children(pattern)
                    ]
                    guard = self.emit("guard", "when", arm, [guard, *matches])
                    yield _body(arm), guard
            yield None, guard
            return
        cond = field(node, "condition")
        predicate = self.expr(cond, env)
        guard = self.emit("guard", node.type, cond, [predicate])
        yield field(node, "consequence") or _body(node), guard
        yield field(node, "alternative"), guard

    def merge_locals(self, env, paths, node, guards):
        for key in sorted(set().union(*paths)):
            values = [path.get(key) for path in paths]
            if len(set(values)) == 1:
                env[key] = values[0]
            else:
                env[key] = self.emit("merge", key, node, [*values, *guards])
                if None in values:
                    self.gap("conditional binding: " + key, node)

    def branch(self, node, env):
        values = []
        if node.type in ("binary", "operator_assignment"):
            # The left operand is evaluated once. Its value is returned when
            # the right operand (including any side effects) is skipped.
            left = field(node, "left")
            if node.type == "operator_assignment" and text(left) not in env:
                if text(field(node, "operator")) == "||=":
                    return self.expr(field(node, "right"), env)
                return self.emit("literal", "nil", left)
            predicate = self.expr(left, env)
            values.append(predicate)
            guard = self.emit("guard", text(field(node, "operator")), left, [predicate])
            alternatives = ((field(node, "right"), guard), (None, guard))
        else:
            alternatives = self.alternatives(node, env)
        paths = []
        guards = []
        depth = len(self.guards)
        responses = []
        states = []
        for branch, guard in alternatives:
            # Evaluating a predicate can itself invoke helpers and write a row.
            before = self.writes
            previous = self.implicit
            guards.append(guard)
            self.guards.append(guard)
            local = env.copy()
            self.writes = before.copy()
            try:
                values.append(self.expr(branch, local))
                paths.append(local)
                states.append(self.writes)
            except _EndPath:
                pass
            self.writes = before
            responses.append(self.implicit)
            self.implicit = previous
            del self.guards[depth:]
        if len(set(responses)) == 1:
            self.implicit = responses[0]
        else:
            pending = [g for response in responses if response for g in response]
            self.implicit = tuple(dict.fromkeys([*guards, *pending]))
        if not paths:
            raise _EndPath
        if len(paths) < len(guards):
            self.guards.extend(dict.fromkeys(guards))
        self.merge_writes(states, node, guards)
        self.merge_locals(env, paths, node, guards)
        return self.emit("branch", node.type, node, [*values, *guards])

    def read_attribute(self, source, key, node, env):
        # Jbuilder extracts attributes from individual records, even when
        # the collection was produced by a scope with the same name.
        if source in self.fields:
            return self.call(node, env, "[]", source, [node])
        if source in self.types:
            info = self.index.model(self.types[source])
            if info and key in info.methods:
                return self.invoke(key, info.methods[key], env, [], [], source)
            if info and key in info.delegates:
                target, reader, decl = info.delegates[key]
                if decl.id in self.stack or len(self.stack) >= 20:
                    self.gap("recursive or deep delegation", decl)
                    return self.emit("unknown", key, decl, [source])
                self.stack[decl.id] = key
                try:
                    receiver = self.read_attribute(source, target, decl, env)
                    if receiver not in self.types:
                        self.gap("unresolved delegation target", decl)
                        return self.emit("unknown", key, decl, [receiver])
                    result = self.read_attribute(receiver, reader, decl, env)
                    return self.emit("return", key, decl, [result])
                finally:
                    del self.stack[decl.id]
            if info and info.record and key in ("to_key", "to_param"):
                return record_identity(self, source, info, key, node, env)
        return self.property(source, key, node)

    def record_presence(self, source, info, node):
        # Active Support returns the same object when present. A wrapper
        # shares its column writes even if the alias predates the update.
        if any(
            name in info.methods or name in info.delegates
            for name in ("present?", "blank?", "empty?")
        ):
            self.gap("custom record presence check", node)
        return self.emit("wrapper", "presence", node, [source])

    def append_items(self, node, source, items):
        # Keep candidate JSON fields on aliases of the same literal array.
        # General mutations can depend on control flow and are not replayed.
        self.gap("mutable array contents are approximate", node)
        array = self.elements[source]
        if isinstance(array, list) and not self.guards:
            for item in items:
                if self.elements.get(item) is not array:
                    array.append(item)
        return source

    def array_lookup(self, source, node, name, args, values):
        items = self.elements[source]
        guards = self.nodes[source].get("guards", ())
        token = text(args[0]) if len(args) == 1 else ""
        if name in ("first", "last") and not args:
            token = "0" if name == "first" else "-1"
        if (
            isinstance(items, list)
            and not guards
            and re.fullmatch(r"-?(0|[1-9][0-9]{0,15})", token)
        ):
            index = int(token)
            if -len(items) <= index < len(items):
                return self.emit("return", name, node, [items[index]])
            if name != "fetch":
                return self.emit("literal", "nil", node)
        self.gap("unresolved collection index", node)
        return self.emit("unknown", name, node, [source, *values])

    def call(self, node, env, name, source, args):
        block = field(node, "block")
        if source is not None:
            result = parameters(self, node, name, source, args, env)
            if result is not None:
                return result
        values = [self.expr(a, env) for a in args]
        info = self.index.model(self.types[source]) if source in self.types else None
        origin = self.origins.get(source, source)
        if origin in self.collections:
            owner, relation = self.collections[origin]
            owner_info = self.index.model(self.types[owner])
            extension = owner_info.extensions[relation].get(name)
            if extension is not None:
                return self.invoke(name, extension, env, args, values, source)
            if name == "proxy_association" and not args:
                return self.emit("proxy", name, node, [origin])
            if not args and not block and name in _COLLECTION_READERS:
                # These consumers can use an already loaded association.
                # Reflect candidate changes without inventing a SQL call.
                current = self.iteration_source(source, node)
                return self.emit("transform", name, node, [current])
        if (
            source in self.many
            and name in ("to_a", "to_ary", "records")
            and not args
            and not block
        ):
            relation = self.iteration_source(source, node)
            result = self.emit("transform", name, node, [relation])
            self.elements[result] = (self.collection_item(relation, node),)
            return result
        if (
            source is not None
            and self.nodes[source]["kind"] == "proxy"
            and name == "owner"
        ):
            proxy = self.nodes[source]["parents"][0]
            owner, _ = self.collections[proxy]
            value = self.emit("return", name, node, [owner])
            self.owner_references[value] = proxy
            return value
        if info and self.record_receiver(source):
            if name in info.methods:
                return self.invoke(name, info.methods[name], env, args, values, source)
            if not args and not block:
                if name in info.delegates or name in ("to_key", "to_param"):
                    return self.read_attribute(source, name, node, env)
                if name == "presence":
                    return self.record_presence(source, info, node)
        if info and name == "public_send" and len(values) == 1 and not block:
            reader = reflected_name(self, values[0])
            if reader in info.reflections and reader not in info.private:
                return self.read_attribute(source, reader, node, env)
        if source in self.elements and name in ("push", "append", "<<"):
            return self.append_items(node, source, values)
        if source in self.elements and name == "sort" and not args and not block:
            result = self.emit("wrapper", name, node, [source])
            self.elements[result] = tuple(self.elements[source])
            return result
        if source in self.elements and name in (
            "[]",
            "fetch",
            "at",
            "dig",
            "first",
            "last",
        ):
            return self.array_lookup(source, node, name, args, values)
        if source in self.types and name in (
            "[]",
            "read_attribute",
            "_read_attribute",
            "read_attribute_before_type_cast",
            "read_attribute_for_database",
        ):
            key = name_of(args[0]) if len(args) == 1 else None
            if key is not None and self.record_receiver(source):
                return self.property(source, key, node)
            self.gap("unresolved record attribute lookup", node)
            return self.emit("unknown", name, node, [source, *values])
        if block:
            return self.block(node, env, name, source, values, block)
        search = search_operation(self, node, name, source, args, values)
        if search is not None:
            return search
        if source in self.fields or source in self.elements:
            # Calls on containers may mutate every alias. Only replay a
            # definite clear of a literal container, never a conditional one.
            self.gap("unresolved container operation: " + name, node)
            if name == "clear" and not args and not self.guards:
                items = self.fields.get(source, self.elements.get(source))
                if isinstance(items, (dict, list)):
                    items.clear()
                    self.literal_keys.get(source, {}).clear()
                    return source
            return self.emit("unknown", name, node, [source, *values])
        if field(node, "receiver") is None and source is None:
            # The library stores the relation behind @page.records. Like an
            # explicit assignment, this cannot establish which rows were paged.
            if (
                name == "set_page_and_extract_portion_from"
                and name not in self.assigns
                and self.controller
                and name not in self.controller.methods
                and args
                and args[0].type != "pair"
                and all(
                    a.type == "pair"
                    and name_of(field(a, "key")) in ("per_page", "ordered_by")
                    for a in args[1:]
                )
                and self.geared_pagination()
            ):
                key = self.inferred_assignments[name] = "@page"
                # Page selection controls membership, not column values.
                if "current_page_param" not in self.controller.methods:
                    page = self.emit("input", "page", node)
                else:
                    page = self.invoke(
                        "current_page_param",
                        self.controller.methods["current_page_param"],
                        env,
                        [],
                        [],
                    )
                guard = self.emit("guard", "pagination", node, [page, *values[1:]])
                values = [values[0], guard]
            elif name in self.assigns:
                key = self.assigns[name]
            else:
                key = None
            if key:
                self.gap("assumed helper assignment: " + name, node)
                env[key] = self.emit("binding", key, node, values)
                return env[key]
            if self.controller and name in self.controller.methods:
                return self.invoke(
                    name, self.controller.methods[name], env, args, values
                )
        if source in self.types:
            if info and name in info.class_methods:
                if not args and self.record_receiver(source):
                    return self.read_attribute(source, name, node, env)
                kind, decl = info.class_methods[name]
                if kind == "method":
                    return self.invoke(name, decl, env, args, values, source)
                if kind == "scope":
                    body = self.invoke(name, decl, env, args, values, source)
                    value = self.emit("scope", name, node, [source, body])
                    self.types[value] = self.types[source]
                    if body in self.many:
                        self.many.add(value)
                    return value
                if kind == "enum" and info.record and not args:
                    column, _ = info.enums[name]
                    result = self.operation("where", decl, source, [], [])
                    self.queries[-1]["enum"] = {column: name}
                    return self.emit("scope", name, node, [result])
                self.gap("unresolved named scope: " + name, decl)
                return self.emit("unknown", name, node, [source, *values])
            if (
                info
                and info.record
                and name in ("build", "new")
                and not self.record_receiver(source)
            ):
                return build_record(self, info, name, node, source, args, values)
            query = (
                self.operation(name, node, source, args, values)
                if info and info.record
                else None
            )
            if query is not None:
                return query
            if info and name in info.methods:
                return self.invoke(name, info.methods[name], env, args, values, source)
            if (
                info
                and not args
                and (name in info.delegates or name in ("to_key", "to_param"))
            ):
                return self.read_attribute(source, name, node, env)
            if info and info.record and name == "valid?" and not args:
                return validate(self, info, source, node)
            if info and info.record and name == "presence" and not args:
                # Associations and elements of a relation can supply typed
                # receivers even without an explicit record lookup.
                return self.record_presence(source, info, node)
        # Kernel conversion functions use their argument, not implicit self.
        if (
            name in ("Array", "String", "Integer", "Float")
            and not field(node, "receiver")
            and len(args) == 1
        ):
            return self.emit("transform", name, node, values)
        if (
            source is not None
            and not args
            and name
            not in ("to_i", "to_s", "strip", "downcase", "upcase", "to_f", "presence")
        ):
            return self.property(source, name, node)
        if source is None and (name == "url_for" or name.endswith(("_url", "_path"))):
            values = route_arguments(self, name, values, node, env)
        if name not in (
            "url_for",
            "to_s",
            "to_i",
            "to_f",
            "strip",
            "split",
            "downcase",
            "upcase",
            "presence",
            "[]",
            "fetch",
            "include?",
            "dig",
        ) and not name.endswith(("_url", "_path")):
            self.gap("unresolved call: " + name, node)
        result = self.emit("transform", name, node, [source, *values])
        if name == "split" and source is not None:
            guard = self.emit("guard", "split size", node, [result])
            parts = self.emit("transform", "parts", node, [result, guard])
            self.elements[parts] = (result,)
            return parts
        return result

    def iteration_source(self, source, node):
        """Resolve a retained relation when it is consumed, before the block runs."""
        origin = self.origins.get(source, source)
        if origin in self.collections:
            return self.refresh_collection(source, origin, node)
        return source

    def collection_item(self, value, node):
        if value in self.many:
            item = self.emit("binding", "element", node, [value])
            self.many.discard(item)
            return item
        if value not in self.elements:
            return value
        guards = self.nodes[value].get("guards", ())
        return self.emit("binding", "element", node, [*self.elements[value], *guards])

    def collection_guard(self, source, node):
        # The source determines multiplicity even for a constant block.
        # For a known array only its guards affect the number of items.
        controls = (
            self.nodes[source].get("guards", ())
            if source in self.elements
            else [source]
        )
        return self.emit("guard", "iteration", node, controls)

    def block(self, node, env, name, source, values, block):
        if source in self.fields and name != "tap":
            # A hash yields pairs, not records. Unknown destructuring must
            # not expand the whole hash under every block parameter.
            self.gap("unsupported hash block: " + name, block)
            return self.emit("unknown", name, node, [source, *values])
        local = env.copy()
        params = _block_args(block)
        if name != "tap" and source in self.elements and not self.elements[source]:
            if name in ("inject", "reduce"):
                return values[0] if values else self.emit("literal", "nil", node)
            return source
        if name in (
            "map",
            "sort_by",
            "group_by",
            "filter",
            "collect",
            "each",
            "select",
            "reject",
            "reduce",
            "inject",
            "tap",
        ):
            if name != "tap":
                source = self.iteration_source(source, block)
            for i, param in enumerate(params):
                parent = (
                    values[0]
                    if i == 0 and name in ("inject", "reduce") and values
                    else source
                    if name == "tap"
                    else self.collection_item(source, param)
                )
                local[text(param)] = self.emit("binding", text(param), param, [parent])
        else:
            self.gap("block result assumed: " + name, node)
        before = self.writes.copy()
        previous = self.implicit
        depth = len(self.guards)
        try:
            value = self.expr(_body(block), local)
        except _EndPath:
            if name == "tap":
                raise
            self.gap("conditional return from an iteration", block)
            self.writes = before
            self.implicit = previous
            del self.guards[depth:]
            return source
        shadowed = {text(param) for param in params}
        captured = {
            key: value_id
            for key, value_id in local.items()
            if key not in shadowed and (key in env or key.startswith("@"))
        }
        if name == "tap":
            env.update(captured)
            return source
        # A collection can be empty. Join changes to pre-existing bindings
        # and records with the state before any iteration.
        del self.guards[depth:]
        after = env | captured
        if after != env or before != self.writes or previous != self.implicit:
            guard = self.collection_guard(source, block)
            self.merge_locals(env, [env.copy(), after], block, [guard])
            self.merge_writes([before, self.writes], block, [guard])
            if previous != self.implicit:
                self.gap("conditional response from an iteration", block)
                self.implicit = previous
        if name in ("sort_by", "reject", "select", "filter"):
            # These blocks select or order existing rows. Their return value
            # controls membership or position, not the attributes of each row.
            guard = self.emit("guard", name, block, [value])
            result = self.emit("wrapper", name, node, [source, guard])
            # Enumerable returns an array here. A later iteration over this
            # snapshot must not pick up writes to the original association.
            if self.origins.get(result) in self.collections:
                self.origins.pop(result)
            return result
        if name == "each":
            return source
        if name in ("map", "collect"):
            guard = self.collection_guard(source, block)
            return self.emit("wrapper", name, node, [value, guard])
        if name == "group_by":
            self.gap("dynamic grouped JSON keys", block)
            guard = self.emit("guard", name, block, [value])
            return self.emit("transform", name, node, [source, guard])
        if name in ("inject", "reduce"):
            # With no block invocation Ruby returns the seed, or the sole
            # element for an unseeded reduction of a one-element collection.
            initial = values[0] if values else self.collection_item(source, node)
            guard = self.emit("guard", name, block, [source])
            return self.emit("wrapper", name, node, [initial, value, guard])
        return self.emit("wrapper", name, node, [value])

    def response(self, name, node, env):
        args = _args(node)
        if name == "respond_to":
            block = field(node, "block")
            params = _block_args(block)
            if len(params) != 1:
                self.gap("dynamic respond_to", node)
                return
            for call in children(_body(block)):
                if (
                    text(field(call, "receiver")) == text(params[0])
                    and text(field(call, "method")) == "json"
                ):
                    self.expr(_body(field(call, "block")), env)
                    return
            self.gap("no literal JSON format", node)
            self.implicit = None
            return
        self.implicit = None
        opts = options(args)
        status = args[0] if name == "head" and args else opts.get("status")
        self.emit("response", name, node, [self.expr(status, env)] if status else [])
        if name == "head":
            return
        if "json" in opts:
            self.json_value(opts["json"], env, "", _json_columns(args, opts))
            return
        if "partial" in opts:
            render_partial(self, node, env, opts)
            return
        target = (
            opts.get("template") or opts.get("action") or (args[0] if args else None)
        )
        view = name_of(target)
        if not view:
            self.gap("dynamic render target", node)
            return
        render_view(self, view if "/" in view else self.path + "/" + view, env)

    def json_value(self, node, env, prefix, columns):
        if node.type == "hash":
            # A filtered hash first selects keys by Ruby type. Without that
            # information we cannot tell if the record itself is included.
            if columns:
                columns = _NO_COLUMNS
            for pair in children(node):
                key = name_of(field(pair, "key"))
                if not key:
                    self.gap("dynamic JSON key", pair)
                    continue
                path = pointer(prefix, key)
                if field(pair, "value"):
                    self.json_value(field(pair, "value"), env, path, columns)
                else:
                    self.serialize(
                        self.pair_value(pair, env), pair, path, columns=columns
                    )
            return
        self.serialize(self.expr(node, env), node, prefix, columns=columns)

    def serialize(self, value, node, prefix, guards=(), columns=None):
        self.steps += 1
        require(self.steps <= 30000, "expression limit exceeded")
        if value in self.elements or value in self.fields:
            guards = (*guards, *self.nodes[value].get("guards", ()))
            if value in self.elements:
                for item in self.elements[value]:
                    self.serialize(item, node, prefix + "/*", guards, columns)
            else:
                if columns:
                    columns = _NO_COLUMNS
                for key, child in self.fields[value].items():
                    self.serialize(child, node, pointer(prefix, key), guards, columns)
            return
        parents = [value, *guards]
        if value in self.types or value is None:
            self.gap("implicit serialization fields", node)
        if (
            self.writes
            and value in self.types
            and value not in self.many
            and self.record_receiver(value)
        ):
            parents.extend(self.record_writes(value, columns))
        self.emit("output", prefix, node, parents)


def trace_rails(root, endpoint, *, wrappers=(), assigns=None):
    """Return candidate dependencies for a JSON endpoint. No application execution."""
    require(
        all(
            re.fullmatch(r"[a-z_]\w*", k) and re.fullmatch(r"@[a-z_]\w*", v)
            for k, v in (assigns or {}).items()
        ),
        "expected helper=@variable",
    )
    trace = Trace(root, assigns)
    route = None
    try:
        route = resolve_route(root, endpoint, wrappers)
        result = trace.run(route)
    except (Unsupported, RecursionError, UnicodeDecodeError, OSError) as exc:
        trace.gap(
            str(exc)
            if isinstance(exc, Unsupported)
            else "unreadable or excessive source"
        )
        result = trace.summary(route)
    return {
        **result,
        "assumed_transparent": sorted(set(wrappers)),
        "assumed_assignments": trace.assigns | trace.inferred_assignments,
    }
