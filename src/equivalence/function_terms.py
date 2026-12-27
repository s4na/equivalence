"""Translate pure one-argument calculations to guarded integer or Boolean results."""

import re

import z3

from .function_source import signature
from .model import Term, Unsupported, binary, require, span
from .syntax import children, field, function_body, only, statements, text, walk

_OPERATORS = {"+", "-", "*", "<", ">", "<=", ">=", "==", "!=", "&&", "||"}


def _combine(op, left, right, ruby):
    require(op in _OPERATORS, "unsupported operator")
    # Go converts an untyped integer constant before comparing it with an int.
    if not ruby and left.bounds and right.bounds and (left.width or right.width):
        left.typed(64)
        right.typed(64)
    value = binary(op, left, right, ruby=ruby)
    if not ruby and value.width is None and value.bounds:
        require(
            all(abs(bound).bit_length() <= 127 for bound in value.bounds),
            "Go constant expression too large",
        )
    return value


def _expression(node, name, argument, ruby):
    def lower(child):
        return _expression(child, name, argument, ruby)

    require(node is not None, "missing expression")
    kind = node.type
    if kind == "identifier":
        require(text(node) == name, "unexpected variable")
        return argument
    if kind in ("integer", "int_literal"):
        require(
            re.fullmatch(r"0|[1-9][0-9]{0,30}", text(node)),
            "expected a small decimal integer",
        )
        return Term.number(int(text(node)))
    if kind in ("true", "false"):
        return Term(z3.BoolVal(kind == "true"))
    if kind in (
        "parenthesized_expression",
        "parenthesized_statements",
        "expression_list",
        "argument_list",
    ):
        return lower(only(children(node)))
    if kind in ("binary", "binary_expression"):
        return _combine(
            text(field(node, "operator")),
            lower(field(node, "left")),
            lower(field(node, "right")),
            ruby,
        )
    if kind in ("unary", "unary_expression"):
        op = text(field(node, "operator"))
        value = lower(field(node, "operand"))
        if op == "-":
            return _combine("-", Term.number(0), value, ruby)
        if op == "!":
            return Term(z3.Not(value.boolean()))
    raise Unsupported("unsupported function expression")


def lower_function(fn, ruby, input_bits):
    """Keep the input domain separate from the width of each Go operation."""
    require(sum(1 for _ in walk(fn)) <= 512, "function too large")
    name, result = signature(fn, ruby)
    argument = Term(z3.Int("argument"), span(input_bits), None if ruby else 64)

    def expression(node):
        return _expression(node, name, argument, ruby)

    def returned(stmt):
        if stmt.type in ("return", "return_statement"):
            stmt = only(children(stmt))
        else:
            require(ruby, "expected an explicit Go return")
        value = expression(stmt)
        if result == "int":
            return value.typed(64)
        if result == "bool":
            value.boolean()
        return value

    statement = only(function_body(fn))
    if statement.type not in ("if", "if_statement"):
        return [(z3.BoolVal(True), returned(statement))]
    alternative = field(statement, "alternative")
    require(
        field(statement, "initializer") is None
        and alternative is not None
        and alternative.type in ("else", "block"),
        "expected one complete if/else",
    )
    condition = expression(field(statement, "condition")).boolean()
    yes = returned(only(statements(field(statement, "consequence"))))
    no = returned(only(statements(alternative)))
    return [(condition, yes), (z3.Not(condition), no)]
