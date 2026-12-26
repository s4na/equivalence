"""Read the Rails declarations reachable from one controller or model."""

import re
from dataclasses import dataclass
from dataclasses import field as factory

from .discovery import children, field, text
from .rails_params import name_of, options

_CONSTANT = re.compile(r"[A-Z]\w*(?:::[A-Z]\w*)*", re.ASCII)
_PATH = re.compile(r"[a-z]\w*(?:/[a-z]\w*)*", re.ASCII)
_MIXINS = {"include", "prepend", "extend"}
_PREFIXES = ("", "append_", "prepend_", "skip_")
_UNTRACED_CALLBACKS = {
    f"{prefix}{phase}_action" for prefix in _PREFIXES for phase in ("around", "after")
}
_CALLBACKS = _UNTRACED_CALLBACKS | {prefix + "before_action" for prefix in _PREFIXES}
_ASSOCIATIONS = {"has_one", "belongs_to", "has_many", "has_and_belongs_to_many"}
_MODEL_CALLBACKS = {
    f"{phase}_{event}": event
    for phase in ("before", "after", "around")
    for event in [
        "initialize",
        "find",
        "touch",
        "validation",
        "save",
        "create",
        "update",
        "destroy",
        "commit",
        "rollback",
    ]
}
_MODEL_CALLBACKS.update(
    after_save_commit="save",
    after_create_commit="create",
    after_update_commit="update",
    after_destroy_commit="destroy",
    validate="validation",
    validates_each="validation",
    validates_with="validation",
    set_callback="*",
)


def _conditional_declarations(node):
    """Collect possible registrations without entering method or block bodies."""
    pending = children(node)
    while pending:
        item = pending.pop()
        if item.type in ("call", "method", "singleton_method", "singleton_class"):
            yield item
        elif item.type not in ("class", "module", "lambda"):
            pending.extend(children(item))


def singularize(name):
    """Conventional English nouns only. No application inflections are loaded."""
    stem, sep, word = name.rpartition("_")
    singular = {
        "people": "person",
        "children": "child",
        "men": "man",
        "women": "woman",
        "indices": "index",
        "matrices": "matrix",
        "analyses": "analysis",
    }.get(word)
    if not singular:
        for suffix, replacement in (
            (r"(ss|us|is|news|series|species)$", r"\1"),
            (r"([^aeiou])ies$", r"\1y"),
            (r"(status|alias|bus|ss|sh|ch|x|z)es$", r"\1"),
            (r"s$", ""),
        ):
            singular, matched = re.subn(suffix, replacement, word)
            if matched:
                break
    return stem + sep + singular


def classify(name):
    return "".join(word.capitalize() for word in singularize(name).split("_"))


def _path(name):
    joined = name.replace("::", "/")
    split = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", joined)
    return re.sub(r"([a-z\d])([A-Z])", r"\1_\2", split).lower()


def _name(node):
    if node and node.type in ("bare_string", "bare_symbol"):
        return text(node) if re.fullmatch(r"[a-z_]\w*", text(node)) else ""
    return name_of(node) or ""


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


@dataclass
class _Members:
    record: bool = False
    methods: dict = factory(default_factory=dict)
    overridden: dict = factory(default_factory=dict)
    json_wrapper: tuple | None = None
    wrap_json: bool | None = True
    private: set = factory(default_factory=set)
    # Named scopes, generated enum scopes and explicit singleton methods
    # share a single Ruby method table. Only the winning definition survives.
    class_methods: dict = factory(default_factory=dict)
    callbacks: list = factory(default_factory=list)
    model_callbacks: list = factory(default_factory=list)
    conditional_callbacks: set = factory(default_factory=set)
    aliases: dict = factory(default_factory=dict)
    delegates: dict = factory(default_factory=dict)
    stores: dict = factory(default_factory=dict)
    param_attribute: str = ""
    reflections: dict = factory(default_factory=dict)
    associations: dict = factory(default_factory=dict)
    unresolved_associations: dict = factory(default_factory=dict)
    association_scopes: dict = factory(default_factory=dict)
    association_keys: dict = factory(default_factory=dict)
    through: dict = factory(default_factory=dict)
    through_sources: dict = factory(default_factory=dict)
    belongs_to: dict = factory(default_factory=dict)
    collections: dict = factory(default_factory=dict)
    extensions: dict = factory(default_factory=dict)
    enums: dict = factory(default_factory=dict)
    constants: dict = factory(default_factory=dict)


def _definitions(root, namespace="", depth=0):
    """Only open class and module bodies, never nested method bodies."""
    if depth >= 16:
        return
    for node in children(root):
        if node.type in ("class", "module"):
            name = text(field(node, "name"))
            full = name[2:] if name.startswith("::") else namespace + name
            yield full, node, namespace
            yield from _definitions(field(node, "body"), full + "::", depth + 1)


class Index:
    def __init__(self, ctx):
        self.ctx = ctx
        self.models = {}
        self.files = {}

    def controller(self, path, action):
        members = _Members()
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
                members = _Members()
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

    def _load(self, source, members, action, seen, direct=None, host_name=None):
        owner, declaration, namespace = source
        if owner in seen:
            return
        if len(seen) >= 64:
            self.ctx.gap("too many Ruby ancestors", declaration)
            return
        seen.add(owner)
        for ref in children(field(declaration, "superclass")):
            if text(ref).removeprefix("::") in (
                "ActiveRecord::Base",
                "ApplicationRecord",
            ):
                members.record = True
            parent = self._resolve(ref, namespace, action)
            if parent:
                self._load(parent, members, action, seen)
        # Each class has a fresh singleton table over its inherited methods.
        # A concern's included block writes directly to the host at the point
        # of inclusion. Its ClassMethods module has lower lookup priority.
        host = direct is None
        if host:
            direct = {}
            host_name = owner
        own = _Members()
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
                    # The generated id reader and writer use this column.
                    primary = _name(field(node, "right"))
                    members.aliases.pop("id", None)
                    if not primary:
                        self.ctx.gap("unresolved primary key", node)
                    elif primary != "id":
                        members.aliases["id"] = primary
            elif node.type == "alias":
                self.ctx.gap("unresolved method alias", node)
            elif node.type == "method":
                name = text(field(node, "name"))
                if singleton:
                    target = own.class_methods if singleton == "extension" else direct
                    target[name] = ("method", node)
                else:
                    own.methods[name] = node
                    if private:
                        own.private.add(name)
                    else:
                        own.private.discard(name)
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
                if not action and method == "default_scope":
                    self.ctx.gap("untraced default scope", node)
                    continue
                if not action and method == "delegate":
                    raw = children(field(node, "arguments"))
                    opts = {**defaults, **options(raw)}
                    target = _name(opts.get("to"))
                    prefix = opts.get("prefix")
                    stem = target if text(prefix) == "true" else _name(prefix)
                    if (prefix and not stem and text(prefix) != "false") or not target:
                        self.ctx.gap("dynamic delegation target or prefix", node)
                        continue
                    for arg in raw:
                        if arg.type == "pair":
                            continue
                        reader = _name(arg)
                        if not reader:
                            self.ctx.gap("dynamic delegated method", arg)
                            continue
                        key = f"{stem}_{reader}" if stem else reader
                        members.delegates[key] = (target, reader, arg)
                    continue
                if not action and method == "alias_attribute":
                    names = [_name(arg) for arg in children(field(node, "arguments"))]
                    if (
                        len(names) == 2
                        and all(names)
                        and text(receiver) in ("", "self")
                    ):
                        members.aliases[names[0]] = names[1]
                    else:
                        self.ctx.gap("dynamic attribute alias", node)
                    continue
                if (
                    not action
                    and method in ("store_accessor", "store")
                    and text(receiver) in ("", "self")
                ):
                    self._store(members, node, method, defaults)
                    continue
                if not action and method in _MODEL_CALLBACKS:
                    if not receiver or text(receiver) == "self":
                        self._model_callback(members, node, method, defaults)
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
                    for arg in args:
                        if arg.type == "method":
                            name = text(field(arg, "name"))
                            own.methods[name] = arg
                        else:
                            name = _name(arg)
                        if method == "public":
                            own.private.discard(name)
                        else:
                            own.private.add(name)
                elif action and method in _CALLBACKS:
                    self._callback(
                        node, members.callbacks, action, method, args, keywords
                    )
                elif not action and args:
                    self._model_macro(
                        members,
                        direct,
                        method,
                        args,
                        keywords,
                        field(node, "block"),
                        host_name,
                    )
        members.private.difference_update(own.methods)
        members.private.update(own.private)
        if action:
            for name, method in own.methods.items():
                if name in members.methods:
                    members.overridden[method.id] = members.methods[name]
        members.methods.update(own.methods)
        members.class_methods.update(own.class_methods)
        if host:
            members.class_methods.update(direct)
        members.constants.update(own.constants)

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

        def names(value):
            if value is None:
                return []
            if value.type in ("array", "symbol_array", "string_array"):
                return [_name(item) for item in children(value)]
            return [_name(value)]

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
        allowed = names(opts.get("include"))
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

    def _store(self, members, node, method, defaults):
        raw = children(field(node, "arguments"))
        args = [arg for arg in raw if arg.type != "pair"]
        opts = {**defaults, **options(raw)}
        column = _name(args[0]) if args else ""
        keys = args[1:] if method == "store_accessor" else [opts.get("accessors")]
        if method == "store" and "accessors" not in opts:
            return
        if not column:
            self.ctx.gap("dynamic store column", node)
            return
        affixes = []
        for option in ("prefix", "suffix"):
            value = opts.get(option)
            part = column if text(value) == "true" else _name(value)
            if value and not part and text(value) != "false":
                self.ctx.gap("dynamic store accessor name", node)
                return
            affixes.append(part)
        for arg in keys:
            items = (
                children(arg)
                if arg and arg.type in ("array", "symbol_array", "string_array")
                else [arg]
            )
            for item in items:
                key = _name(item)
                if not key:
                    self.ctx.gap("dynamic store accessor", node)
                    continue
                name = "_".join(filter(None, (affixes[0], key, affixes[1])))
                members.stores.setdefault(column, {})[name] = key

    @staticmethod
    def _model_callback(members, node, method, defaults):
        # Record declarations now. Only a relevant database operation incurs a gap.
        event = _MODEL_CALLBACKS[method]
        args = children(field(node, "arguments"))
        if method == "set_callback" and args:
            event = _name(args[0]) or "*"
            if event == "validate":
                event = "validation"
        if event in ("commit", "rollback"):
            on = _name(options(args).get("on", defaults.get("on")))
            if on in ("create", "update", "destroy"):
                event = on
        members.model_callbacks.append((event, node))
        if defaults or node.parent.type not in ("body_statement", "block_body"):
            members.conditional_callbacks.add(node.id)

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

    def _model_macro(self, members, direct, method, args, keywords, block, owner):
        key = _name(args[0])
        if not key:
            return
        if method == "to_param":
            members.param_attribute = key
        elif method == "has_rich_text":
            reader = "rich_text_" + key
            klass = "ActionText::RichText"
            if text(keywords.get("encrypted")) == "true":
                klass = "ActionText::EncryptedRichText"
            members.reflections[reader] = ("has_one", klass)
            members.aliases[reader] = key
        elif (
            method == "enum"
            and len(args) == 2
            and keywords.keys() <= {"default", "validate"}
        ):
            values = args[1]
            if (
                values.type == "call"
                and text(field(values, "method")) == "index_by"
                and text(field(values, "arguments")) == "(&:itself)"
            ):
                values = field(values, "receiver")
            if values and values.type in (
                "array",
                "symbol_array",
                "string_array",
                "hash",
            ):
                for value in children(values):
                    label = _name(field(value, "key") or value)
                    if label:
                        members.enums[label] = (key, value)
                        direct[label] = ("enum", value)
        elif method in _ASSOCIATIONS or method == "delegated_type":
            members.reflections.pop(key, None)
            members.associations.pop(key, None)
            members.belongs_to.pop(key, None)
            members.collections.pop(key, None)
            members.extensions.pop(key, None)
            members.unresolved_associations.pop(key, None)
            if method == "delegated_type" or (
                "polymorphic" in keywords and text(keywords["polymorphic"]) != "false"
            ):
                members.unresolved_associations[key] = (
                    _name(keywords["foreign_key"])
                    if "foreign_key" in keywords
                    else key + "_id",
                    _name(keywords["foreign_type"])
                    if "foreign_type" in keywords
                    else key + "_type",
                )
                return
            if "class_name" in keywords:
                target = _name(keywords["class_name"])
            elif "source_type" in keywords:
                target = _name(keywords["source_type"])
            else:
                target = classify(
                    _name(keywords["source"]) if "source" in keywords else key
                )
            target = self._association_target(owner, target)
            if _CONSTANT.fullmatch(target):
                members.reflections[key] = (method, target)
                members.associations[key] = target
                if method == "belongs_to":
                    members.belongs_to[key] = (
                        _name(keywords["primary_key"])
                        if "primary_key" in keywords
                        else "id"
                    )
                    owner_key = (
                        _name(keywords["foreign_key"])
                        if "foreign_key" in keywords
                        else key + "_id"
                    )
                else:
                    owner_key = (
                        _name(keywords["primary_key"])
                        if "primary_key" in keywords
                        else "id"
                    )
                if method in ("has_many", "has_and_belongs_to_many"):
                    members.collections[key] = (
                        _name(keywords["foreign_key"])
                        if "foreign_key" in keywords
                        else None
                    )
                    members.extensions[key] = {
                        text(field(item, "name")): item
                        for item in children(field(block, "body"))
                        if item.type == "method"
                    }
                members.association_keys[key] = owner_key
                members.through_sources.pop(key, None)
                if "through" in keywords:
                    members.through[key] = _name(keywords["through"])
                    if not {"source_type", "class_name"}.intersection(keywords):
                        members.through_sources[key] = (
                            (_name(keywords["source"]),)
                            if "source" in keywords
                            else (singularize(key), key)
                        )
                else:
                    members.through.pop(key, None)
                if len(args) > 1:
                    members.association_scopes[key] = args[1]
                else:
                    members.association_scopes.pop(key, None)
            else:
                members.unresolved_associations[key] = ()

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
