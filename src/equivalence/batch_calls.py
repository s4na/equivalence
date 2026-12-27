"""Collect direct calls, loops and database accesses from one handler body."""

import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .discovery import children, field, literal, text, walk
from .model import Unsupported
from .rails_params import name_of

_LOOPS = {"find_each", "find_in_batches", "in_batches"}
ACTIONS = {
    "select": _LOOPS
    | {"find", "find_by", "first", "last", "pluck", "count", "exists?"},
    "update": {"update", "update_all", "touch_all"},
    "insert": {"create", "insert", "insert_all"},
    "delete": {"delete", "destroy", "delete_all", "destroy_all"},
}


def string_literal(node):
    if node and node.type == "raw_string_literal":
        return text(node)[1:-1]
    try:
        return literal(node)
    except Unsupported:
        return None


def _sql(value):
    """Only direct single-table statements give usable operation evidence."""
    if not value or len(value) > 16384:
        return None
    try:
        statements = sqlglot.parse(value, read="mysql")
    except (SqlglotError, RecursionError):
        return None
    if len(statements) != 1 or not isinstance(
        statements[0], (exp.Select, exp.Insert, exp.Update, exp.Delete)
    ):
        return None
    query = statements[0]
    tables = list(query.find_all(exp.Table))
    if (
        len(tables) == 1
        and isinstance(tables[0].this, exp.Identifier)
        and len(tables[0].parts) == 1
    ):
        return {"operation": query.key, "table": tables[0].name}
    return None


def _option(node, *, scalar=False):
    if (
        node
        and node.type == "integer"
        and re.fullmatch(r"0|[1-9](?:_?[0-9]){0,17}", text(node))
    ):
        return int(text(node))
    if node and node.type in {"true", "false"}:
        return node.type == "true"
    if not scalar and node and node.type in {"array", "symbol_array"}:
        return [_option(n, scalar=True) for n in children(node)]
    return name_of(node)


def _loop(ctx, call, method):
    values = {}
    for arg in children(field(call, "arguments")):
        key = name_of(field(arg, "key"))
        if key and key not in values:
            value = _option(field(arg, "value"))
            values[key] = value
            if value is not None and not (isinstance(value, list) and None in value):
                continue
        elif key:
            values[key] = None
        ctx.gap("dynamic or duplicate batch option", arg)
    return {
        "line": field(call, "method").start_point.row + 1,
        "method": method,
        "options": values,
    }


def _receiver_model(call):
    receiver = field(call, "receiver")
    # Scope chains and ordinary batch blocks retain the base model.
    for _ in range(32):
        if not receiver:
            return None
        if receiver.type in ("constant", "scope_resolution"):
            return text(receiver).removeprefix("::")
        if receiver.type != "call" or text(field(receiver, "method")) not in (
            _LOOPS
            | {
                "where",
                "all",
                "order",
                "limit",
                "select",
                "find",
                "find_by",
                "first",
                "last",
                "unscoped",
                "joins",
                "includes",
            }
        ):
            return None
        receiver = field(receiver, "receiver")
    return None


def _block_model(call):
    variable = field(call, "receiver")
    if not variable or variable.type != "identifier":
        return None
    scope = call.parent
    while scope and scope.type not in {
        "method",
        "singleton_method",
        "block",
        "do_block",
    }:
        scope = scope.parent
    if not scope or scope.type not in {"block", "do_block"}:
        return None
    params = children(field(scope, "parameters"))
    outer = scope.parent
    if (
        len(params) != 1
        or text(params[0]) != text(variable)
        or text(field(outer, "method")) not in {"find_each", "in_batches"}
    ):
        return None
    if any(
        n.type in {"assignment", "operator_assignment"}
        and text(field(n, "left")) == text(variable)
        for n in walk(scope)
    ):
        return None
    return _receiver_model(outer)


def _sites(body):
    """Keep lexical selector order even in chains with nested Ruby blocks."""
    sites = []
    pending = [body] if body is not None else []
    while pending:
        call = pending.pop()
        if call.type in {
            "method",
            "singleton_method",
            "class",
            "module",
            "func_literal",
            "lambda",
        }:
            continue
        pending.extend(children(call))
        if call.type not in {"call", "call_expression"}:
            continue
        selector = field(call, "method") or field(call, "function")
        if selector:
            sites.append((field(selector, "field") or selector, call))
    return sorted(sites, key=lambda site: site[0].start_byte)


def collect_entry(ctx, node, kind, target, body):
    """Collect direct call sites. Nested handler declarations belong to separate entries."""
    entry = dict(
        ctx.location(node), kind=kind, target=target, calls=[], accesses=[], loops=[]
    )
    for selector, call in _sites(body):
        name = text(selector)
        args = children(field(call, "arguments"))
        if call.type == "call":
            if name in _LOOPS:
                entry["loops"].append(_loop(ctx, call, name))
            operation = next(
                (k for k, v in ACTIONS.items() if name.rstrip("!") in v), None
            )
            if operation and (model := _receiver_model(call) or _block_model(call)):
                entry["accesses"].append({"operation": operation, "model": model})
            direct = name in {
                "execute",
                "exec_query",
                "select_all",
                "select_one",
                "find_by_sql",
            }
            offset = 0
        else:
            direct = name.removesuffix("Context") in {
                "Exec",
                "Query",
                "QueryRow",
            }
            offset = int(name.endswith("Context"))
        if direct and len(args) > offset:
            access = _sql(string_literal(args[offset]))
            if access:
                entry["accesses"].append(access)
            else:
                ctx.gap("dynamic or unsupported SQL", call)
        if name and re.fullmatch(r"[\w!?]+", name):
            site = {"method": name, "line": selector.start_point.row + 1}
            if kind == "enqueue":
                receiver = field(field(call, "function"), "operand")
                member = field(receiver, "field")
                if member:
                    site["receiver"] = text(member)
            entry["calls"].append(site)
    return entry
