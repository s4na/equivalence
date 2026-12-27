"""Read Active Record declarations and attach their effects to a member table."""

from .discovery import children, field, text
from .rails_names import _CONSTANT, _name, classify, singularize
from .rails_params import options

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


class ModelMacros:
    def __init__(self, ctx, resolve_target):
        self.ctx = ctx
        self.resolve_target = resolve_target

    def primary_key(self, members, node):
        # The generated id reader and writer use this column.
        primary = _name(field(node, "right"))
        members.aliases.pop("id", None)
        if not primary:
            self.ctx.gap("unresolved primary key", node)
        elif primary != "id":
            members.aliases["id"] = primary

    def attribute(self, members, node, method, defaults):
        receiver = field(node, "receiver")
        if method == "default_scope":
            self.ctx.gap("untraced default scope", node)
            return True
        if method == "delegate":
            raw = children(field(node, "arguments"))
            opts = {**defaults, **options(raw)}
            target = _name(opts.get("to"))
            prefix = opts.get("prefix")
            stem = target if text(prefix) == "true" else _name(prefix)
            if (prefix and not stem and text(prefix) != "false") or not target:
                self.ctx.gap("dynamic delegation target or prefix", node)
                return True
            for arg in raw:
                if arg.type == "pair":
                    continue
                reader = _name(arg)
                if not reader:
                    self.ctx.gap("dynamic delegated method", arg)
                    continue
                key = f"{stem}_{reader}" if stem else reader
                members.delegates[key] = (target, reader, arg)
            return True
        if method == "alias_attribute":
            names = [_name(arg) for arg in children(field(node, "arguments"))]
            if len(names) == 2 and all(names) and text(receiver) in ("", "self"):
                members.aliases[names[0]] = names[1]
            else:
                self.ctx.gap("dynamic attribute alias", node)
            return True
        if method in ("store_accessor", "store") and text(receiver) in ("", "self"):
            self._store(members, node, method, defaults)
            return True
        if method in _MODEL_CALLBACKS:
            if not receiver or text(receiver) == "self":
                self._model_callback(members, node, method, defaults)
            return True
        return False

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

    def declare(self, members, direct, method, args, keywords, block, owner):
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
            self._association(members, key, method, args, keywords, block, owner)

    def _association(self, members, key, method, args, keywords, block, owner):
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
        target = self.resolve_target(owner, target)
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
