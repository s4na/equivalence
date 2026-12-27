"""Keep Active Record receivers, predicate values and mutations separate."""

import re

from .discovery import field, text
from .rails_association_writes import AssociationWrites
from .rails_attributes import read_property
from .rails_builders import arguments
from .rails_callbacks import prepare_write
from .rails_params import name_of
from .rails_persistence import _DIRECT_WRITES, _SAVED, capture_write, prepare_attributes

_RELATION = {
    "where",
    "not",
    "missing",
    "associated",
    "order",
    "reorder",
    "group",
    "having",
    "limit",
    "offset",
    "joins",
    "left_joins",
    "left_outer_joins",
    "includes",
    "preload",
    "eager_load",
    "distinct",
    "references",
    "select",
    "reselect",
    "merge",
    "from",
    "lock",
    "readonly",
    "all",
    "none",
    "unscoped",
    "or",
    "and",
    "unscope",
}
_READS = {
    "find",
    "find_by",
    "find_by!",
    "first",
    "first!",
    "last",
    "last!",
    "take",
    "take!",
    "sole",
    "ids",
    "pluck",
    "pick",
    "sum",
    "count",
    "maximum",
    "minimum",
    "average",
    "exists?",
    "load",
    "reload",
    "find_each",
}
_WRITES = {
    "create",
    "create!",
    "save",
    "save!",
    "update",
    "update!",
    "update_all",
    "update_column",
    "update_columns",
    "destroy",
    "destroy!",
    "delete",
    "delete_all",
    "delete_by",
    "destroy_by",
    "destroy_all",
    "insert",
    "insert_all",
    "upsert",
    "upsert_all",
    "find_or_create_by",
    "find_or_create_by!",
    "touch",
}


_SAVE = {"save", "validation", "commit", "rollback"}
_CALLBACK_EVENTS = {
    "create": _SAVE | {"create", "initialize"},
    "find_or_create_by": _SAVE | {"create", "find", "initialize"},
    "update": _SAVE | {"update"},
    "save": _SAVE | {"create", "update"},
    "destroy": {"destroy", "commit", "rollback"},
    "destroy_by": {"destroy", "commit", "rollback", "find", "initialize"},
    "destroy_all": {"destroy", "commit", "rollback", "find", "initialize"},
    "touch": {"touch", "commit", "rollback"},
}
_SCALARS = {
    "pluck",
    "ids",
    "pick",
    "exists?",
    "count",
    "sum",
    "average",
    "minimum",
    "maximum",
}
_RECORDS = (_READS - _SCALARS - {"load", "find_each"}) | {
    "create",
    "create!",
    "find_or_create_by",
    "find_or_create_by!",
}


class Relations(AssociationWrites):
    def column_name(self, info, name, node):
        seen = set()
        while info and name in info.aliases:
            if name in seen:
                self.gap("cyclic attribute alias", node)
                break
            seen.add(name)
            name = info.aliases[name]
        return name

    def record_receiver(self, source):
        origin = self.nodes[self.origins.get(source, source)]
        return origin["kind"] == "record" or (
            origin["kind"] == "query"
            and origin.get("finder", origin["label"]) in _RECORDS
        )

    def record_writes(self, source, columns):
        """Collect the latest column values for the loaded instance being rendered."""
        record = self.origins.get(source, source)
        # Constructors already carry all their initial inputs in the source node.
        if record in self.created or record in self.initializers:
            return
        info = self.index.model(self.types[source])
        if info and {"to_json", "as_json", "serializable_hash"} & info.methods.keys():
            return
        for (origin, column), value in self.writes.items():
            if origin != record or column.startswith("@"):
                continue
            if columns:
                key, names = columns
                if (column in names) != (key == "only"):
                    continue
            # A store accessor contributes through the serialized backing column.
            if info and any(column in readers for readers in info.stores.values()):
                continue
            yield value

    def dynamic_finder(self, method, node, receiver, args, values):
        """Follow a generated attribute lookup while leaving the schema open."""
        match = re.fullmatch(r"find_by_([_a-zA-Z]\w*)(!?)", method, re.ASCII)
        if (
            not match
            or method in ("find_by_sql", "find_by_token_for", "find_by_token_for!")
            or field(node, "block")
            or any(
                arg.type
                in ("pair", "splat_argument", "hash_splat_argument", "block_argument")
                for arg in args
            )
        ):
            return None
        origin = self.nodes[self.origins.get(receiver, receiver)]
        if origin["kind"] != "constant" and not (
            receiver in self.many
            and (
                origin["kind"] in ("association", "scope")
                or origin["kind"] == "query"
                and origin["label"] in _RELATION
            )
        ):
            return None
        finder = "find_by" + match[2]
        info = self.index.model(self.types[receiver])
        if finder in info.class_methods:
            return None
        columns = [self.column_name(info, key, node) for key in match[1].split("_and_")]
        if (
            not all(columns)
            or len(columns) != len(args)
            or len(set(columns)) != len(columns)
        ):
            return None
        self.gap("unverified dynamic finder columns", node)
        result = self.operation(finder, node, receiver, args, values)
        self.nodes[result].update(label=method, finder=finder)
        self.queries[-1].update(
            operation=method,
            arguments={
                key: self.argument(value)
                for key, value in zip(columns, values, strict=True)
            },
        )
        return result

    def check_callbacks(self, model, method, handled=()):
        info = self.index.model(model)
        if not info or not info.model_callbacks:
            return
        if method in _RELATION or method in _READS - _SCALARS:
            events = {"find", "initialize"}
        else:
            events = _CALLBACK_EVENTS.get(method.removesuffix("!"), set())
        for event, node in info.model_callbacks:
            if node.id in handled:
                continue
            callback = text(field(node, "method"))
            touch_commit = (
                method == "touch"
                and event in ("save", "update")
                and callback.endswith(("_commit", "_rollback"))
            )
            if touch_commit or events and (event == "*" or event in events):
                self.gap("untraced model callback: " + callback, node)

    def property(self, source, key, node, through=()):
        if source is None:
            self.gap("unknown attribute receiver", node)
            return None
        return read_property(self, source, key, node, through)

    def written_attribute(self, name, node, query, selection, value):
        result = self.emit("attribute", name, node, [selection, value])
        self.nodes[result]["write"] = query
        return result

    def merge_writes(self, states, node, guards=()):
        """Join the latest values of each column independently across paths."""
        if len(states) == 1:
            self.writes = states[0]
            return
        self.writes = {}
        for record, column in sorted(set().union(*states)):
            key = (record, column)
            values = [state.get(key) for state in states]
            if len(set(values)) == 1:
                self.writes[key] = values[0]
            elif column == _SAVED and None in values:
                self.gap("record saved on only some paths", node)
            else:
                if None in values and not column.startswith("@"):
                    values.append(self.property(record, column, node))
                self.writes[key] = self.emit("merge", column, node, [*values, *guards])

    def relation_base(self, method, node, receiver, args):
        """Drop canceled clauses from a simple chain, leaving the original intact."""
        if method == "unscoped":
            model = self.types[receiver]
            base = self.emit("constant", model, node)
            self.types[base] = model
            return base
        if method == "unscope":
            removed = {name_of(arg) for arg in args}
            if not removed or not removed <= {
                "where",
                "order",
                "select",
                "limit",
                "offset",
                "group",
                "having",
            }:
                self.gap("selective or dynamic unscope", node)
                return receiver
        elif method in ("reorder", "reselect"):
            removed = {method[2:]}
        else:
            return receiver
        if "where" in removed:
            removed.update(("not", "missing", "associated"))
        for name in ("order", "select"):
            if name in removed:
                removed.add("re" + name)
        base = receiver
        while True:
            origin = self.origins.get(base, base)
            entry = self.nodes[origin]
            if entry["kind"] != "query" or entry["label"] not in removed:
                break
            base = entry["parents"][0]
        if self.nodes[self.origins.get(base, base)]["kind"] != "constant":
            self.gap("partially resolved relation clauses", node)
        return base

    def operation(self, method, node, receiver, args, values):
        """Recognize operations on a model or relation, not arbitrary Ruby calls."""
        model = self.types.get(receiver)
        if model and method.startswith("find_by_"):
            return self.dynamic_finder(method, node, receiver, args, values)
        if not model or method not in _RELATION | _READS | _WRITES:
            return None
        if (
            not args
            and method not in _WRITES
            and method != "reload"
            and self.record_receiver(receiver)
        ):
            origin = self.origins.get(receiver, receiver)
            if (
                method in self.initializers.get(origin, {})
                or (origin, method) in self.writes
            ):
                return self.property(receiver, method, node)
        predicates = arguments(self, args, values)
        info = self.index.model(model)
        receiver = self.relation_base(method, node, receiver, args)
        record = self.origins.get(receiver, receiver)
        first_save, predicates = prepare_attributes(
            self, info, record, method, node, args, values, predicates
        )
        lifecycle = "create" if first_save else method
        handled = prepare_write(self, info, lifecycle, node, receiver, predicates)
        if handled or first_save:
            values = list(predicates.values())
        self.check_callbacks(model, lifecycle, handled)
        if record in self.collections and method in _READS:
            receiver = self.refresh_collection(receiver, record, node)
        selection = self.created.get(record, receiver)
        if first_save or (record, _SAVED) in self.writes:
            # The constructor already contains all attributes. Use its
            # original receiver to select the row independently of them.
            selection = self.nodes[record]["parents"][0]
        key = self.emit(
            "query",
            method,
            node,
            [selection if method == "reload" or first_save else receiver, *values],
        )
        if method == "reload":
            self._reload(record, key, node)
        if method == "update_column":
            column = name_of(args[0]) if args else None
            if column and len(args) == 2:
                predicates = {column: values[1]}
            else:
                self.gap("dynamic or unsupported column update", node)
        args_by_name = {
            name: self.argument(value) for name, value in predicates.items()
        }
        kind = (
            "write"
            if method in _WRITES
            else "relation"
            if method in _RELATION
            else "read"
        )
        query = {
            "node": key,
            "model": model,
            "operation": method,
            "kind": kind,
            "receiver": receiver,
            "arguments": args_by_name,
            "inputs": self.inputs(values),
            "receiver_inputs": self.inputs([selection]),
        }
        self.queries.append(query)
        self._result_type(query, record, args, values)
        if kind == "write":
            capture_write(
                self, query, record, selection, node, values, predicates, first_save
            )
        if method in ("ids", "pluck"):
            return self._projection(method, key, args, node)
        return key

    def _reload(self, record, key, node):
        # reload returns self. Preserve the latest possible write to
        # each attribute independently, including through aliases.
        self.origins[key] = record
        for (origin, column), previous in self.writes.items():
            if record == origin:
                self.writes[record, column] = self.emit(
                    "attribute", column, node, [key, previous]
                )

    def _result_type(self, query, record, args, values):
        key, method, model, kind = (
            query["node"],
            query["operation"],
            query["model"],
            query["kind"],
        )
        if method not in _SCALARS and method not in _DIRECT_WRITES | {
            "save",
            "save!",
            "update",
            "update!",
        }:
            self.types[key] = model
        if (
            kind == "relation"
            or method == "load"
            or (method in ("first", "last", "take") and args and args[0].type != "nil")
            or (
                method == "find"
                and (len(args) > 1 or values and values[0] in self.elements)
            )
        ):
            self.many.add(key)
        if kind == "relation" and method != "unscoped" and record in self.collections:
            self.collections[key] = self.collections[record]

    def _projection(self, method, key, args, node):
        # A query yields an unknown number of rows. For multiple
        # columns each row is itself an array of projected values.
        if method == "pluck" and (not args or any(name_of(a) is None for a in args)):
            self.gap("dynamic projection shape", node)
        item = key
        if method == "pluck" and len(args) > 1:
            item = self.emit("transform", "projected row", node, [key])
            self.elements[item] = (key,)
        guard = self.emit("guard", "query rows", node, [key])
        rows = self.emit("transform", "projection", node, [item, guard])
        self.elements[rows] = (item,)
        return rows

    def pairs(self, entries, env):
        args = {}
        for pair in entries:
            k = name_of(field(pair, "key"))
            if k is None:
                self.gap("dynamic key", pair)
                continue
            args[k] = self.pair_value(pair, env)
        return args

    def pair_value(self, pair, env):
        value = field(pair, "value")
        if value is not None:
            return self.expr(value, env)
        return self.identifier(text(field(pair, "key")), pair, env)

    def mapping(self, method, node, items):
        key = self.emit("transform", method, node, items.values())
        self.fields[key] = items
        return key
