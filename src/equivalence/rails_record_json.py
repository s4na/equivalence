"""Select implicit record fields and their latest writes by the same rules."""

from dataclasses import dataclass

from .rails_names import literal_names
from .rails_schema import schema_columns
from .syntax import text


@dataclass(frozen=True)
class ColumnFilter:
    operation: str
    names: frozenset[str]

    def includes(self, column):
        return (column in self.names) == (self.operation == "only")


NO_COLUMNS = ColumnFilter("only", frozenset())


def json_columns(args, opts):
    """Active Model applies only before except. A dynamic filter may omit any column."""
    if (
        len(opts) != len(args)
        or None in opts
        or {"serializer", "each_serializer"} & opts.keys()
    ):
        return NO_COLUMNS
    for key in ("only", "except"):
        if key not in opts or text(opts[key]) in ("nil", "false"):
            continue
        names = literal_names(opts[key])
        if opts[key] is None or not all(names):
            return NO_COLUMNS
        return ColumnFilter(key, frozenset(names))
    return None


def projected_fields(ctx, value, selection):
    """Skip hidden fields before reading individual record attributes."""
    if selection == NO_COLUMNS:
        return {}
    columns = schema_columns(ctx, value)
    if selection is None:
        return columns
    return {key: node for key, node in columns.items() if selection.includes(key)}
