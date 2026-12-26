"""Keep relational changes scoped to an owner and its named association."""

from .rails_graph import Evidence
from .rails_index import _path

_INSERTS = {"insert", "insert_all", "upsert", "upsert_all", "create", "create!"}
_REMOVALS = {"destroy_by", "delete_by", "destroy_all", "delete_all"}


class AssociationWrites(Evidence):
    def __init__(self, root):
        super().__init__(root)
        self.assigned_objects = {}
        self.related_records = {}
        self.collections = {}
        self.owner_references = {}

    def assigned_key(self, info, key, value, node):
        """Assigning a belongs_to object writes its key, not its other columns."""
        foreign = info.association_keys[key]
        primary = info.belongs_to[key]
        target = info.associations[key]
        if not foreign or not primary:
            self.gap("unresolved association key", node)
            return key, value, None
        related = None
        foreign = self.column_name(info, foreign, node)
        if self.types.get(value) == target:
            related = self.origins.get(value, value)
            value = self.property(value, primary, node)
        elif (
            value is None
            or self.nodes[value]["kind"] != "literal"
            or self.nodes[value]["label"] != "nil"
        ):
            self.gap("unresolved assigned association", node)
        return foreign, value, related

    def collection_changes(self, owner, name):
        return self.writes.get((self.origins.get(owner, owner), "@" + name))

    def pending_column(self, info, name, value, node):
        """Apply the same key mapping before validation as after a write."""
        column = self.column_name(info, name, node)
        if column in info.belongs_to and column + "=" not in info.methods:
            column, value, related = self.assigned_key(info, column, value, node)
            if related is not None:
                self.assigned_objects[value] = related
        return column, value

    def refresh_collection(self, receiver, record, node):
        # The caller may have saved the collection before an extension ran.
        owner, name = self.collections[record]
        info = self.index.model(self.types[owner])
        names = [name]
        while names[-1] in info.through and len(names) <= 12:
            via = info.through[names[-1]]
            if via in names:
                break
            names.append(via)
        changes = {self.collection_changes(owner, key) for key in names} - {None}
        if changes:
            changes.difference_update(self.ancestors([receiver]))
        if not changes:
            return receiver
        current = self.emit("association", name, node, [receiver, *sorted(changes)])
        self.types[current] = self.types[record]
        return current

    def _proxy_value(self, value):
        # Follow aliases of the owner or its key, but never search through
        # transformations that may refer to a different record.
        while value is not None and value not in self.owner_references:
            item = self.nodes[value]
            if (
                item["kind"] not in ("binding", "argument", "return")
                or len(item["parents"]) != 1
            ):
                break
            value = item["parents"][0]
        return value

    def bulk_owners(self, model, values):
        # A class-level insert only belongs to the proxy if a row's foreign
        # key actually comes from proxy_association.owner, not merely because
        # a method of the same collection happens to contain the insert.
        for value in values:
            for row in self.elements.get(value, (value,)):
                for column, attr in self.fields.get(row, {}).items():
                    attr = self._proxy_value(attr)
                    if attr is None or self.nodes[attr]["kind"] != "attribute":
                        continue
                    for ref in self.nodes[attr]["parents"]:
                        proxy = self.owner_references.get(self._proxy_value(ref))
                        if proxy is None or self.types[proxy] != model:
                            continue
                        owner, name = self.collections[proxy]
                        klass = self.types[owner]
                        info = self.index.model(klass)
                        foreign = info.collections[name]
                        if foreign is None:
                            foreign = _path(klass).split("/")[-1] + "_id"
                        if (
                            column == foreign
                            and self.nodes[attr]["label"] == info.association_keys[name]
                        ):
                            yield owner, name

    def capture_collection_write(self, record, query, method, model, values, node):
        if method not in _INSERTS | _REMOVALS:
            return
        if record in self.collections:
            affected = {self.collections[record]}
        elif method in _INSERTS and self.owner_references:
            affected = set(self.bulk_owners(model, values))
        else:
            return
        for owner, name in affected:
            # Keep these effects in the branch-local write state. A later
            # through association re-reads the same intermediate collection.
            prior = self.collection_changes(owner, name)
            origin = self.origins.get(owner, owner)
            self.writes[origin, "@" + name] = self.emit(
                "mutation", name, node, [prior, query]
            )
