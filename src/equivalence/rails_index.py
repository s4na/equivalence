"""Read the Rails declarations reachable from one controller or model."""

from .discovery import children, field, text
from .rails_macros import _MODEL_CALLBACKS, ModelMacros
from .rails_members import Members
from .rails_names import (
    _CONSTANT,
    _PATH,
    _definitions,
    _name,
    _path,
    classify,
    literal_names,
    singularize,
)
from .rails_params import options

__all__ = ["Index", "classify", "literal_names", "singularize"]

_MIXINS = {"include", "prepend", "extend"}
_PREFIXES = ("", "append_", "prepend_", "skip_")
_UNTRACED_CALLBACKS = {
    f"{prefix}{phase}_action" for prefix in _PREFIXES for phase in ("around", "after")
}
_CALLBACKS = _UNTRACED_CALLBACKS | {prefix + "before_action" for prefix in _PREFIXES}


def _conditional_declarations(node):
    """Collect possible registrations without entering method or block bodies."""
    pending = children(node)
    while pending:
        item = pending.pop()
        if item.type in ("call", "method", "singleton_method", "singleton_class"):
            yield item
        elif item.type not in ("class", "module", "lambda"):
            pending.extend(children(item))


def _matches(action, options):
    for key in ("only", "except"):
        if key not in options:
            continue
        value = options[key]
        items = (
            children(value)
            if value and value.type in ("array", "symbol_array", "string_array")
            else [value]
        )
        names = [_name(item) for item in items]
        if not all(names):
            return None
        if (action in names) != (key == "only"):
            return False
    if options.keys() - {"only", "except", "raise"}:
        return None
    return True


class Index:
    def __init__(self, ctx):
        self.ctx = ctx
        self.models = {}
        self.files = {}

    def controller(self, path, action):
        members = Members()
        if not isinstance(path, str) or len(path) > 240 or not _PATH.fullmatch(path):
            self.ctx.gap("invalid controller name")
            return members
        source = self._file(
            f"app/controllers/{path}_controller.rb", path + "_controller", False
        )
        if source:
            if source[1].type != "class":
                self.ctx.gap("expected controller class", source[1])
            else:
                self._load(source, members, action, set())
        return members

    def model(self, name):
        if not isinstance(name, str) or len(name) > 240:
            return None
        name = name.removeprefix("::")
        if not _CONSTANT.fullmatch(name):
            return None
        if name not in self.models:
            source = self._file(f"app/models/{_path(name)}.rb", _path(name))
            self.models[name] = None
            if source:
                members = Members()
                self._load(source, members, None, set())
                self.models[name] = members
        return self.models[name]

    def _file(self, filename, path, optional=True):
        if filename not in self.files:
            if len(self.files) >= 4096:
                self.ctx.gap("Ruby lookup limit exceeded")
                return None
            root = self.ctx.parse(filename, optional=optional)
            definitions = [d for d in _definitions(root) if _path(d[0]) == path]
            if root and len(definitions) != 1:
                self.ctx.gap("missing or ambiguous Ruby declaration", root)
            self.files[filename] = definitions[0] if len(definitions) == 1 else None
        return self.files[filename]

    def _resolve(self, reference, namespace, action):
        name = text(reference)
        if name.startswith("::"):
            namespace, name = "", name[2:]
        if len(namespace + name) > 240 or not _CONSTANT.fullmatch(name):
            self.ctx.gap("dynamic ancestry", reference)
            return
        if name in (
            "ActionController::Base",
            "ActionController::API",
            "ActiveRecord::Base",
        ):
            return
        folder = "controllers" if action else "models"
        for prefix in dict.fromkeys((namespace, "")):
            path = _path(prefix + name)
            for location in ("", "concerns/"):
                item = self._file(f"app/{folder}/{location}{path}.rb", path)
                if item:
                    return item
        if action and name != "ApplicationController":
            self.ctx.gap("unresolved controller ancestor", reference)
        elif not action and name != "ApplicationRecord":
            self.ctx.gap("unresolved model ancestor", reference)

    def _inherit(self, source, members, action, seen):
        _, declaration, namespace = source
        for ref in children(field(declaration, "superclass")):
            if text(ref).removeprefix("::") in (
                "ActiveRecord::Base",
                "ApplicationRecord",
            ):
                members.record = True
            parent = self._resolve(ref, namespace, action)
            if parent:
                self._load(parent, members, action, seen)

    def _load(self, source, members, action, seen, direct=None, host_name=None):
        owner, declaration, namespace = source
        if owner in seen:
            return
        if len(seen) >= 64:
            self.ctx.gap("too many Ruby ancestors", declaration)
            return
        seen.add(owner)
        self._inherit(source, members, action, seen)
        macros = ModelMacros(self.ctx, self._association_target)
        # Each class has a fresh singleton table over its inherited methods.
        # A concern's included block writes directly to the host at the point
        # of inclusion. Its ClassMethods module has lower lookup priority.
        host = direct is None
        if host:
            direct = {}
            host_name = owner
        own = Members()
        for node, private, singleton, defaults in self._declarations(
            field(declaration, "body"),
            module_body=not host and declaration.type == "module",
        ):
            if node.type == "assignment":
                left = field(node, "left")
                if left.type == "constant":
                    own.constants[text(left)] = field(node, "right")
                elif (
                    not action
                    and not singleton
                    and text(field(left, "receiver")) == "self"
                    and text(field(left, "method")) == "primary_key"
                ):
                    macros.primary_key(members, node)
            elif node.type == "alias":
                self.ctx.gap("unresolved method alias", node)
            elif node.type == "method":
                own.define(node, private, singleton, direct)
            elif node.type == "singleton_method":
                receiver = text(field(node, "object"))
                if receiver in ("self", owner, owner.removeprefix(namespace)):
                    direct[text(field(node, "name"))] = ("method", node)
            elif node.type == "call":
                method = text(field(node, "method"))
                receiver = field(node, "receiver")
                if not action and text(receiver) in ("", "self"):
                    if singleton and method == "define_method":
                        target = (
                            own.class_methods if singleton == "extension" else direct
                        )
                        self._define_class_method(target, method, node)
                    elif not singleton and method in (
                        "scope",
                        "define_singleton_method",
                    ):
                        self._define_class_method(direct, method, node)
                        continue
                if singleton:
                    continue
                if not action and macros.attribute(members, node, method, defaults):
                    continue
                if (
                    action
                    and method == "wrap_parameters"
                    and text(receiver) in ("", "self")
                ):
                    self._wrapper(members, node, defaults)
                    continue
                if receiver and method not in _UNTRACED_CALLBACKS:
                    continue
                raw = children(field(node, "arguments"))
                args = [arg for arg in raw if arg.type != "pair"]
                keywords = {**defaults, **options(raw)}
                if method == "include":
                    # Ruby includes arguments right to left.
                    for ref in reversed(args):
                        module = self._resolve(ref, owner + "::", action)
                        if module:
                            self._load(module, members, action, seen, direct, host_name)
                elif method in ("private", "protected", "public"):
                    own.visibility(method, args)
                elif action and method in _CALLBACKS:
                    self._callback(
                        node, members.callbacks, action, method, args, keywords
                    )
                elif not action and args:
                    macros.declare(
                        members,
                        direct,
                        method,
                        args,
                        keywords,
                        field(node, "block"),
                        host_name,
                    )
        members.merge(own, action, direct if host else None)

    def _wrapper(self, members, node, defaults):
        """Rails inherits the formats, but replaces the name and attribute list."""
        raw = children(field(node, "arguments"))
        positional = [n for n in raw if n.type != "pair"]
        opts = {**defaults, **options(raw)}
        members.json_wrapper = None
        if None in defaults:
            members.wrap_json = None
            return
        if len(raw) == 1 and raw[0].type == "false":
            members.wrap_json = False
            return

        if "format" in opts:
            value = opts["format"]
            formats = (
                children(value)
                if value and value.type in ("array", "symbol_array", "string_array")
                else [value]
            )
            # The MIME reference is a Symbol. Rails stringifies include
            # entries, but does not convert strings in the format list.
            if any(
                f and f.type in ("simple_symbol", "bare_symbol") and _name(f) == "json"
                for f in formats
            ):
                members.wrap_json = True
            else:
                members.wrap_json = False if all(_name(f) for f in formats) else None
        if members.wrap_json is False:
            return
        root = _name(positional[0]) if len(positional) == 1 else None
        allowed = literal_names(opts.get("include"))
        if (
            not members.wrap_json
            or not root
            or not allowed
            or not all(allowed)
            or opts.keys() - {"include", "format"}
        ):
            self.ctx.gap("unresolved parameter wrapping", node)
            return
        members.json_wrapper = (root, frozenset(allowed), node)

    def _define_class_method(self, target, method, node):
        args = children(field(node, "arguments"))
        key = _name(args[0]) if args else ""
        if not key:
            self.ctx.gap("dynamic class method name", node)
        elif method == "scope" and len(args) == 2 and args[1].type == "lambda":
            target[key] = ("scope", args[1])
        elif method != "scope" and len(args) == 1 and field(node, "block"):
            target[key] = ("method", field(node, "block"))
        else:
            # A callable we cannot inspect still replaces an older definition.
            target[key] = ("unknown", node)

    def _mixin_gap(self, node, method):
        # Concern's included/class_methods blocks are handled below. Other
        # mixins can override the action, its helpers or model methods.
        if method == "extend" and text(field(node, "receiver")) in ("", "self"):
            args = children(field(node, "arguments"))
            if (
                len(args) == 1
                and text(args[0]).removeprefix("::") == "ActiveSupport::Concern"
            ):
                return
        self.ctx.gap("unsupported Ruby ancestry change: " + method, node)

    def _declarations(
        self, body, *, singleton=None, module_body=False, defaults=None, depth=0
    ):
        """Enter declaration blocks only; never register DSL calls from method bodies."""
        if depth >= 16:
            self.ctx.gap("nested Rails declarations", body)
            return
        private = False
        for node in children(body):
            method = text(field(node, "method"))
            # Methods on the module object are not mixed into its host.
            # An included block below runs with the host as self.
            if (module_body or singleton) and node.type in (
                "singleton_method",
                "singleton_class",
            ):
                continue
            if module_body and method == "define_singleton_method":
                continue
            if method in _MIXINS and (
                method != "include" or singleton or field(node, "receiver")
            ):
                self._mixin_gap(node, method)
            elif node.type == "identifier" and text(node) in (
                "private",
                "protected",
                "public",
            ):
                private = text(node) != "public"
            elif (
                node.type == "singleton_class" and text(field(node, "value")) == "self"
            ) or (
                node.type == "module" and text(field(node, "name")) == "ClassMethods"
            ):
                yield from self._declarations(
                    field(node, "body"),
                    singleton="extension" if node.type == "module" else "direct",
                    depth=depth + 1,
                )
            elif node.type == "call" and not field(node, "receiver"):
                block = field(field(node, "block"), "body")
                if method in ("included", "class_methods") and block:
                    yield from self._declarations(
                        block,
                        singleton="extension" if method == "class_methods" else None,
                        depth=depth + 1,
                    )
                elif method == "with_options" and block:
                    opts = options(children(field(node, "arguments")))
                    yield from self._declarations(
                        block,
                        singleton=singleton,
                        module_body=module_body,
                        defaults={**(defaults or {}), **opts},
                        depth=depth + 1,
                    )
                else:
                    yield node, private, singleton, defaults or {}
            elif node.type in ("if", "unless", "if_modifier", "unless_modifier"):
                for call in _conditional_declarations(node):
                    method = text(field(call, "method"))
                    if (
                        call.type in ("singleton_method", "singleton_class")
                        or (
                            singleton
                            and (call.type == "method" or method == "define_method")
                        )
                        or method in ("scope", "define_singleton_method")
                    ):
                        self.ctx.gap("conditional class method declaration", call)
                    elif method in _CALLBACKS:
                        self.ctx.gap("conditional callback declaration", node)
                    elif method == "wrap_parameters":
                        self.ctx.gap("conditional parameter wrapping", call)
                        yield call, private, singleton, {None: None}
                    elif method == "alias_attribute":
                        self.ctx.gap("conditional attribute alias", call)
                    elif method in ("store_accessor", "store"):
                        self.ctx.gap("conditional store declaration", call)
                    elif (
                        method == "primary_key"
                        and text(field(call, "receiver")) == "self"
                        and call.parent.type == "assignment"
                        and field(call.parent, "left") == call
                    ):
                        self.ctx.gap("conditional primary key", call)
                    elif method == "delegate":
                        self.ctx.gap("conditional method delegation", call)
                    elif method in _MIXINS:
                        self._mixin_gap(call, method)
                    elif method in _MODEL_CALLBACKS:
                        yield call, private, singleton, defaults or {}
            else:
                yield node, private, singleton, defaults or {}

    def _association_target(self, owner, name):
        # Active Record searches the declaring class, then each enclosing
        # namespace. Resolve a concern against its host, never the mixin.
        if name.startswith("::"):
            return name[2:]
        if not _CONSTANT.fullmatch(name):
            return ""
        while owner:
            candidate = owner + "::" + name
            if len(candidate) <= 240:
                path = _path(candidate)
                source = self._file(f"app/models/{path}.rb", path)
                if source and source[0] == candidate:
                    return candidate
            owner = owner.rpartition("::")[0]
        return name

    def _callback(self, node, callbacks, action, method, args, options):
        active = _matches(action, options)
        # Around and after callbacks can change the response, skip the
        # action, or perform writes. Never run them as ordinary preconditions.
        if method in _UNTRACED_CALLBACKS:
            if active is not False:
                self.ctx.gap("unsupported controller callback: " + method, node)
            return
        skip = method == "skip_before_action"
        names = [_name(arg) for arg in args]
        if active is None or (active and (not names or not all(names))):
            self.ctx.gap("conditional or dynamic callback", node)
        for name in names:
            if name in callbacks and (active is not False or not skip):
                callbacks.remove(name)
            if name and active and not skip:
                if method == "prepend_before_action":
                    callbacks.insert(0, name)
                else:
                    callbacks.append(name)
