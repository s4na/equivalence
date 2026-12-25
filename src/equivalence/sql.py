"""Canonicalize observed MySQL statements. Never execute the rendered SQL."""

from decimal import Decimal
from math import isfinite

import sqlglot
from sqlglot import ErrorLevel, exp
from sqlglot.errors import SqlglotError
from sqlglot.tokens import TokenType

_WRITES = (exp.Insert, exp.Update, exp.Delete)
_BOUNDARIES = {exp.Transaction: "begin", exp.Commit: "commit", exp.Rollback: "rollback"}
_WAIT = {None: "wait", True: "nowait", False: "skip_locked"}


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _render(node):
    sql = node.sql(dialect="mysql", comments=False, unsupported_level=ErrorLevel.RAISE)
    if modifiers := node.meta.get("mysql_update_modifiers"):
        _require(sql.startswith("UPDATE "), "unsupported UPDATE form")
        return f"UPDATE {modifiers} {sql.removeprefix('UPDATE ')}"
    return sql


def _literal(value):
    if value is None or type(value) in (bool, int, str):
        return exp.convert(value)
    if (type(value) is float and isfinite(value)) or (
        isinstance(value, Decimal) and value.is_finite()
    ):
        return exp.convert(value)
    raise ValueError("unsupported SQL argument")


def _update_modifiers(tokens):
    # SQLGlot can read LOW_PRIORITY as the table and the real table as an
    # alias. Remove only the leading modifier tokens and retain them as part
    # of the statement, before the parser can mistake them for identifiers.
    if not tokens or tokens[0].token_type != TokenType.UPDATE:
        return []
    modifiers = []
    for word in ("LOW_PRIORITY", "IGNORE"):
        index = len(modifiers) + 1
        if index < len(tokens):
            token = tokens[index]
            if (
                token.token_type in (TokenType.VAR, TokenType.IGNORE)
                and token.text.upper() == word
            ):
                modifiers.append(token)
    return modifiers


def _bind(placeholder, value):
    # ORDER BY 1 and GROUP BY 1 can refer to the first projection. A
    # prepared parameter at that position is a constant, even when bound
    # to an integer. Preserve this distinction through parentheses.
    parent = placeholder.parent
    while isinstance(parent, exp.Paren):
        parent = parent.parent
    if value.is_int and isinstance(parent, (exp.Ordered, exp.Group)):
        value = exp.Placeholder(this=f"bound_int_{_render(value)}")
    placeholder.replace(value)


def _bound(statement):
    if not isinstance(statement, dict) or statement.get("error", False) is not False:
        raise ValueError("failed or missing SQL observation")
    sql, args = statement.get("sql"), statement.get("args")
    _require(
        isinstance(sql, str) and isinstance(args, list),
        "expected a SQL template and bind array",
    )

    # Name real placeholders before parsing. AST traversal order differs from
    # wire order, e.g. LIMIT offset,count and nested SELECT expressions.
    tokens = sqlglot.tokenize(sql, read="mysql")
    positions = [t for t in tokens if t.token_type == TokenType.PLACEHOLDER]
    if len(positions) != len(args):
        raise ValueError("SQL bind count mismatch")
    if any(t.token_type == TokenType.COMMAND for t in tokens):
        raise ValueError("unsupported MySQL command")
    if any(t.token_type == TokenType.HINT for t in tokens) or any(
        c.lstrip().startswith(("!", "+")) for t in tokens for c in t.comments
    ):
        raise ValueError("executable SQL comment or hint")
    modifiers = _update_modifiers(tokens)
    bindings = {}
    parts = ["UPDATE "] if modifiers else []
    pos = modifiers[-1].end + 1 if modifiers else 0
    for index, token in enumerate(positions):
        key = f"eq_bind_{index}"
        bindings[key] = _literal(args[index])
        parts.extend((sql[pos : token.start], f" :{key} "))
        pos = token.end + 1
    parts.append(sql[pos:])
    trees = sqlglot.parse("".join(parts), read="mysql")
    if len(trees) != 1 or not isinstance(
        trees[0], (exp.Select, *_WRITES, *_BOUNDARIES)
    ):
        raise ValueError("expected one supported MySQL statement")
    tree = trees[0]
    if any(not q.expressions or q.args.get("into") for q in tree.find_all(exp.Select)):
        raise ValueError("unsupported SELECT")
    if isinstance(tree, exp.Update):
        if not tree.expressions or any(
            not isinstance(e, exp.EQ) for e in tree.expressions
        ):
            raise ValueError("unsupported UPDATE assignments")
        target = tree.this.this
        if (
            isinstance(target, exp.Identifier)
            and not target.quoted
            and target.name.upper() in ("LOW_PRIORITY", "IGNORE")
        ):
            raise ValueError("unsupported UPDATE modifier")
        if modifiers:
            tree.meta["mysql_update_modifiers"] = " ".join(
                t.text.upper() for t in modifiers
            )
    if isinstance(tree, exp.Insert) and not tree.expression:
        raise ValueError("missing INSERT values")
    if type(tree) in _BOUNDARIES and (
        tree.args.get("modes")
        or tree.args.get("savepoint")
        or tree.args.get("chain") is not None
    ):
        raise ValueError("unsupported transaction option")
    for placeholder in list(tree.find_all(exp.Placeholder)):
        value = bindings.pop(placeholder.name, None)
        if value is None:
            raise ValueError("unresolved SQL parameter")
        _bind(placeholder, value)
    if bindings:
        raise ValueError("unused SQL parameter")
    return tree


def _sources(query):
    if isinstance(query, exp.Select):
        source = query.args.get("from_")
        if not source:
            return []
        return [source.this, *(j.this for j in query.args.get("joins", []))]
    if isinstance(query, exp.Insert):
        rows = query.expression
        return [rows] if isinstance(rows, exp.Values) and rows.alias else []
    if (
        query.args.get("tables")
        or query.args.get("using")
        or query.this.args.get("joins")
    ):
        raise ValueError("multi-table write")
    return [query.this]


def _target(write):
    target = write.this
    return target.this if isinstance(target, exp.Schema) else target


def _aliases(tree):
    # Rename table aliases, never output labels. Nested queries keep distinct
    # names so correlated references remain distinct from local references.
    scopes = list(tree.find_all(exp.Select, *_WRITES))
    names = {}
    for index, query in enumerate(scopes):
        tables = _sources(query)
        # Strip single-table qualifiers unless a projection alias could shadow
        # a column in ORDER BY, GROUP BY or HAVING.
        labels = {e.alias.casefold() for e in query.expressions if e.alias}
        simple = (
            len(tables) == len(scopes) == 1
            and isinstance(tables[0], exp.Table)
            and not any(
                c.table and c.name.casefold() in labels
                for c in query.find_all(exp.Column)
            )
        )
        aliases = {}
        for n, table in enumerate(tables):
            if (
                not isinstance(table, (exp.Table, exp.Subquery, exp.Values))
                or not table.alias_or_name
            ):
                raise ValueError("unsupported SQL source")
            old = table.alias_or_name
            if old in aliases or table.alias_column_names:
                raise ValueError("ambiguous SQL source")
            alias = None if simple else f"_q{index}_{n}"
            aliases[old] = alias
            table.set(
                "alias",
                exp.TableAlias(this=exp.to_identifier(alias)) if alias else None,
            )
        if isinstance(query, exp.Insert):
            # An upsert can reference either the existing row or the new one.
            target = _target(query).name
            if target in aliases or target in aliases.values():
                raise ValueError("ambiguous INSERT source")
            aliases[target] = target
        names[id(query)] = aliases
    for column in tree.find_all(exp.Column):
        if not column.table:
            continue
        scope = column.parent
        while scope:
            aliases = names.get(id(scope), {})
            if column.table in aliases:
                if column.db:
                    raise ValueError("database-qualified column")
                alias = aliases[column.table]
                column.set("table", exp.to_identifier(alias) if alias else None)
                break
            scope = scope.parent
        else:
            raise ValueError("unresolved table qualifier")


# Restrict reordering to pure filters. In particular, UDFs, assignments,
# subqueries, casts and arithmetic with errors must retain evaluation order.
_PURE = {
    exp.And,
    exp.Or,
    exp.Not,
    exp.Paren,
    exp.Column,
    exp.Identifier,
    exp.EQ,
    exp.NEQ,
    exp.LT,
    exp.LTE,
    exp.GT,
    exp.GTE,
    exp.Is,
    exp.NullSafeEQ,
    exp.In,
    exp.Between,
    exp.Like,
    exp.Boolean,
    exp.Literal,
    exp.Neg,
    exp.Null,
    exp.Count,
    exp.Min,
    exp.Max,
    exp.Sum,
    exp.Star,
}


def _conjuncts(expr):
    expr = expr.unnest()
    if isinstance(expr, exp.And):
        yield from _conjuncts(expr.this)
        yield from _conjuncts(expr.expression)
    else:
        yield expr


def _order(clause, key):
    node = clause.args.get(key)
    if not node or not isinstance(node.unnest(), exp.And):
        return False
    if not all(type(part) in _PURE for part in node.walk()):
        return False
    clause.set(key, exp.and_(*sorted(_conjuncts(node), key=_render)))
    return True


def ordered_predicates(statement):
    """Normalize WHERE order alone for adapters with custom row projections."""
    try:
        tree = _bound(statement)
        where = tree.args.get("where")
        if where and _order(where, "this"):
            return {"sql": _render(tree), "args": []}
        return statement
    except (SqlglotError, RecursionError) as exc:
        raise ValueError("unsupported MySQL syntax") from exc


def parse(statement):
    """Return a bound MySQL syntax tree with normalized aliases and filters."""
    try:
        tree = _bound(statement)
        locks = list(tree.find_all(exp.Lock))
        if locks and (
            len(locks) != 1
            or locks[0].expressions
            or locks[0].args.get("wait") not in _WAIT
            or tree.find(exp.With)
        ):
            raise ValueError("unsupported lock")
        _aliases(tree)
        for identifier in tree.find_all(exp.Identifier):
            identifier.set("quoted", True)
        for ordered in tree.find_all(exp.Ordered):
            if ordered.args.get("desc") is False:
                ordered.set("desc", None)
        for clause in tree.find_all(exp.Where, exp.Having, exp.Join):
            # A batch lookup of one integer ID may use either predicate.
            # Restrict this to simple filters, preserving SELECT labels,
            # subqueries, multi-value lists and mixed-type conversions.
            if isinstance(clause, exp.Where):
                for part in list(_conjuncts(clause.this)):
                    if (
                        isinstance(part, exp.In)
                        and isinstance(part.this, exp.Column)
                        and len(part.expressions) == 1
                        and part.expressions[0].is_int
                    ):
                        part.replace(
                            exp.EQ(this=part.this, expression=part.expressions[0])
                        )
            if isinstance(clause, exp.Join) and clause.kind == "INNER":
                clause.set("kind", None)
            _order(clause, "on" if isinstance(clause, exp.Join) else "this")
        return tree
    except (SqlglotError, RecursionError) as exc:
        raise ValueError("unsupported MySQL syntax") from exc


def _table_name(table):
    _require(
        isinstance(table, exp.Table) and isinstance(table.this, exp.Identifier),
        "unsupported physical table",
    )
    return ".".join(p.name for p in table.parts)


def _effects(tree, position, track_reads):
    if type(tree) in _BOUNDARIES:
        yield {"kind": _BOUNDARIES[type(tree)]}
    # A read after a lock is a fresh decision point, even if it queries
    # the same row as an earlier read. Retain the read order
    # independently of adapters that group reads or collapse preloads.
    if track_reads and isinstance(tree, exp.Select) and not tree.find(exp.Lock):
        where = tree.args.get("where")
        yield {
            "kind": "read",
            "tables": [_table_name(t) for t in tree.find_all(exp.Table)],
            "where": _render(where.this) if where else None,
        }
    for lock in tree.find_all(exp.Lock):
        query = lock.parent
        if not isinstance(query, exp.Select) or not query.args.get("from_"):
            raise ValueError("unsupported lock source")
        where = query.args.get("where")
        yield {
            "kind": "lock",
            "position": position,
            "mode": "update" if lock.args.get("update") else "share",
            "tables": [_table_name(t) for t in _sources(query)],
            "where": _render(where.this) if where else None,
            "wait": _WAIT[lock.args.get("wait")],
        }
    if isinstance(tree, _WRITES):
        yield {"kind": tree.key, "tables": [_table_name(_target(tree))]}


def analyze(statements):
    """Keep both complete query order and lock/write/transaction order."""
    _require(isinstance(statements, list), "missing SQL trace")
    sql, effects = [], []
    transaction = False
    track_reads = False
    try:
        for statement in statements:
            tree = parse(statement)
            if type(tree) in _BOUNDARIES:
                begins = isinstance(tree, exp.Transaction)
                _require(begins != transaction, "unbalanced SQL transaction")
                transaction = track_reads = begins
            elif tree.find(exp.Lock):
                # The trace may include a locking read outside a BEGIN block.
                track_reads = True
            sql.append(_render(tree))
            effects.extend(_effects(tree, len(sql), track_reads))
    except (SqlglotError, RecursionError) as exc:
        raise ValueError("unsupported MySQL syntax") from exc
    _require(not transaction, "incomplete SQL transaction")
    return {"statements": sql, "effects": effects}
