"""Keep Active Record receivers, predicate values and mutations separate."""

import re

from .discovery import children, field, text
from .rails_association_writes import AssociationWrites
from .rails_builders import arguments, projected, store_members
from .rails_callbacks import prepare_write
from .rails_index import classify, singularize
from .rails_params import name_of

# Branch-local persistence state, separate from staged columns and @associations.
_SAVED = "@@saved"
_READER_SUFFIXES = ("_before_type_cast", "_for_database", "_came_from_user?")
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


_DIRECT_WRITES = {"update_column", "update_columns", "update_all"}
_ASSIGNMENTS = {"create", "create!", "update", "update!"} | _DIRECT_WRITES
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
        owner = self.types.get(source)
        info = self.index.model(owner) if owner else None
        record = self.origins.get(source, source)
        if (
            info
            and info.record
            and key
            in (
                "attributes",
                "attributes_before_type_cast",
                "attributes_for_database",
                "as_json",
                "serializable_hash",
                "to_json",
                "to_hash",
                "to_h",
            )
        ):
            self.gap("implicit serialization fields", node)
            writes = [
                value for (origin, _), value in self.writes.items() if origin == record
            ]
            return self.emit("unknown", key, node, [source, *writes])
        if info and key in info.unresolved_associations:
            self.gap("unresolved association target: " + key, node)
            keys = info.unresolved_associations[key]
            writes = [
                self.writes.get((record, self.column_name(info, column, node)))
                for column in keys
                if column
            ]
            selection = self.created.get(record, source)
            return self.emit("association", key, node, [selection, *writes])
        target = info.associations.get(key) if info else None
        if target:
            self.check_callbacks(target, "find")
            attribute = info.association_keys[key]
            if not attribute:
                self.gap("unresolved association key", node)
            column = self.column_name(info, attribute, node)
            parent = self.writes.get((record, column))
            if parent is None and self.initializers:
                alternatives = [key]
                if key in info.collections:
                    alternatives.append(singularize(key) + "_ids")
                parent = projected(self, source, column, node, alternatives)
            if parent is None:
                parent = source
                if record in self.created:
                    parent = self.written_attribute(
                        column, node, record, self.created[record], None
                    )
            if key in info.through:
                # The intermediate relation can have an owner-dependent
                # scope. Its presence does not resolve the final SQL join.
                self.gap("unresolved through association join", node)
                via = info.through[key]
                if (
                    via in info.associations
                    and via not in (*through, key)
                    and len(through) < 12
                ):
                    parent = self.property(source, via, node, (*through, key))
                    # A join's source reflection can name a different class
                    # from the public association. Keep the SQL gap above.
                    if key in info.through_sources:
                        join = self.index.model(info.associations[via])
                        if join:
                            sources = set(info.through_sources[key]).intersection(
                                join.associations
                            )
                            if len(sources) == 1:
                                target = join.associations[sources.pop()]
            changes = self.collection_changes(source, key)
            result = self.emit("association", key, node, [parent, changes])
            self.types[result] = target
            scope = info.association_scopes.get(key)
            if scope is not None:
                params = children(field(scope, "parameters"))
                if scope.type != "lambda" or len(params) > 1:
                    self.gap("unresolved association scope", scope)
                    return result
                # Rails evaluates the lambda on the target relation and
                # supplies the owner as its optional first argument.
                body = self.invoke(
                    key, scope, {}, params, [source] if params else [], result
                )
                if self.types.get(body) != target:
                    self.gap("unresolved association scope result", scope)
                result = self.emit("scope", key, node, [result, body])
                self.types[result] = target
            if key in info.collections:
                self.collections[result] = (source, key)
                self.many.add(result)
            if key in info.belongs_to and parent in self.assigned_objects:
                self.related_records[result] = self.assigned_objects[parent]
            return result
        # Rails context objects often expose an accessor with the same
        # underscored name as a model. Record that assumption explicitly.
        if self.nodes[source]["kind"] == "constant" and key.isidentifier():
            candidate = classify(key)
            if self.index.model(candidate):
                result = self.emit("inferred receiver", key, node, [source])
                self.types[result] = candidate
                self.gap("model inferred from an accessor name", node)
                return result
        column = key
        if info and info.record and key.endswith(_READER_SUFFIXES):
            # Generated readers refer to the same assignment. We cannot
            # establish its type conversion or even the schema from source.
            for suffix in _READER_SUFFIXES:
                if key.endswith(suffix):
                    column = key.removesuffix(suffix)
                    break
            self.gap("assumed generated attribute reader: " + key, node)
        elif info and info.record and key.endswith("?"):
            # A generated predicate reads the underlying attribute, or
            # the enum column for a named value. We never load the schema.
            reader = key[:-1]
            column = info.enums[reader][0] if reader in info.enums else reader
            self.gap("assumed generated attribute predicate: " + key, node)
        column = self.column_name(info, column, node)
        selected = self.writes.get((record, column))
        if selected is not None:
            return self.emit("attribute", key, node, [selected])
        if record in self.related_records:
            # A known object may carry its own column writes. Look up
            # only the attribute read, after resolving this assignment.
            related = self.related_records[record]
            value = self.writes.get((related, column))
            if value is None:
                value = projected(self, related, column, node)
            return self.emit("attribute", key, node, [source, value])
        if record in self.created:
            return self.written_attribute(key, node, record, self.created[record], None)
        initial = projected(self, source, column, node)
        if initial is not None:
            return initial
        return self.emit(
            "attribute", key, node, [self.fields.get(source, {}).get(key, source)]
        )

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
        if (
            method in _ASSIGNMENTS
            and len(values) == 1
            and args[0].type != "pair"
            and values[0] in self.alternatives_by_key
        ):
            predicates = {}
            for name, candidate in self.alternatives_by_key[values[0]].items():
                column = self.column_name(info, name, node)
                previous = self.writes.get(
                    (record, column), self.initializers.get(record, {}).get(column)
                )
                if candidate in self.optional_values and previous is not None:
                    candidate = self.emit("merge", name, node, [previous, candidate])
                predicates[name] = candidate
        first_save = (
            record in self.initializers
            and (record, _SAVED) not in self.writes
            and (
                (method in ("save", "save!") and not args)
                or method in ("update", "update!")
            )
        )
        if first_save:
            assignments = predicates
            predicates = self.initializers[record].copy()
            # A previous valid? can change the attributes that validation
            # sees when Rails runs it again for the insert.
            predicates.update(
                (column, value)
                for (origin, column), value in self.writes.items()
                if origin == record and not column.startswith("@")
            )
            # Instance update assigns the new values before calling save.
            for name, value in assignments.items():
                column, value = self.pending_column(info, name, value, node)
                predicates[column] = value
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
            # reload returns self. Preserve the latest possible write to
            # each attribute independently, including through aliases.
            self.origins[key] = record
            for (origin, column), previous in self.writes.items():
                if record == origin:
                    self.writes[record, column] = self.emit(
                        "attribute", column, node, [key, previous]
                    )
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
        self.queries.append(
            {
                "node": key,
                "model": model,
                "operation": method,
                "kind": kind,
                "receiver": receiver,
                "arguments": args_by_name,
                "inputs": self.inputs(values),
                "receiver_inputs": self.inputs([selection]),
            }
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
        if kind == "write":
            self.capture_collection_write(record, key, method, model, values, node)
            if record in self.initializers and method in (
                "save",
                "save!",
                "update",
                "update!",
            ):
                self.writes[record, _SAVED] = key
        if kind == "write" and record in self.ambiguous_origins:
            self.gap("ambiguous record origin for write", node)
        if kind == "write" and (method == "update_all" or method not in _ASSIGNMENTS):
            # A relation-wide write does not refresh already loaded objects.
            # Preserve possible values on that relation without claiming a reload.
            self.gap("unverified record state after " + method, node)
        if method in _ASSIGNMENTS or first_save:
            if method in ("create", "create!"):
                record = key
                self.created[key] = selection
            if predicates and not any(k.isdigit() for k in predicates):
                info = self.index.model(model)
                for name, value in predicates.items():
                    # A constructor already projected an assigned object to
                    # its foreign key. Keep the object for subsequent reads.
                    related = self.assigned_objects.get(value) if first_save else None
                    column = self.column_name(info, name, node)
                    if info and method not in _DIRECT_WRITES:
                        setter = info.methods.get(name + "=") or info.methods.get(
                            column + "="
                        )
                        if setter:
                            self.gap("untraced custom attribute setter", setter)
                        elif column in info.belongs_to:
                            column, value, related = self.assigned_key(
                                info, column, value, node
                            )
                    attribute = self.written_attribute(
                        column, node, key, selection, value
                    )
                    self.writes[record, column] = attribute
                    if info and column in info.stores and value in self.fields:
                        self.fields[attribute] = self.fields[value]
                    for reader, member in store_members(
                        self, info, record, column, value, node
                    ):
                        derived = self.written_attribute(
                            reader, node, key, selection, member
                        )
                        self.writes[record, reader] = derived
                        if member in self.fields:
                            self.fields[derived] = self.fields[member]
                    if related is not None:
                        self.assigned_objects[attribute] = related
                        if (
                            related in self.initializers
                            and (related, _SAVED) not in self.writes
                        ):
                            self.gap("unverified autosave of associated record", node)
            else:
                self.gap("unresolved attribute write", node)
        if method in ("ids", "pluck"):
            # A query yields an unknown number of rows. For multiple
            # columns each row is itself an array of projected values.
            if method == "pluck" and (
                not args or any(name_of(a) is None for a in args)
            ):
                self.gap("dynamic projection shape", node)
            item = key
            if method == "pluck" and len(args) > 1:
                item = self.emit("transform", "projected row", node, [key])
                self.elements[item] = (key,)
            guard = self.emit("guard", "query rows", node, [key])
            rows = self.emit("transform", "projection", node, [item, guard])
            self.elements[rows] = (item,)
            return rows
        return key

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
