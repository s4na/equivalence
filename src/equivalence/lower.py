"""Translate a bounded, side-effect-free subset to guarded response expressions."""

import re

import z3

from .model import Graph, Reply, Term, Unsupported, binary, require
from .syntax import children, field, literal, text


def only(items):
    require(len(items) == 1, "expected one expression")
    return items[0]


def statements(block):
    if block is None:
        return []
    seq = children(block)
    if len(seq) == 1 and seq[0].type == "statement_list":
        return children(seq[0])
    return seq


SIGNED = ("int", "int8", "int16", "int32", "int64")


def go_type(term, name):
    if name == "string":
        require(z3.is_string(term.value), "expected a string")
        return term
    if name == "bool":
        term.boolean()
        return term
    require(name in SIGNED, "unsupported Go type")
    return term.typed(int(name[3:] or 64))


def options(items, *, json_keys=False):
    pairs = {}
    for item in items:
        node = field(item, "key")
        value = field(item, "value")
        require(
            item.type == "pair" and node is not None and value is not None,
            "expected explicit field",
        )
        if node.type == "hash_key_symbol":
            key = text(node)
        elif node.type == "simple_symbol":
            key = text(node)[1:]
        elif json_keys and node.type == "string":
            key = literal(node)
        else:
            raise Unsupported("dynamic or unsupported field name")
        require(key not in pairs, "duplicate field name")
        pairs[key] = value
    return pairs


class Lower:
    def __init__(self, endpoint):
        self.ep = endpoint
        self.ruby = endpoint.language == "ruby"
        self.graph = Graph()
        self.budget = 512

    def lower(self):
        fn = self.definition(self.ep.handler)
        if self.ruby:
            require(
                not children(field(fn, "parameters")), "expected parameterless action"
            )
        else:
            params = children(field(fn, "parameters"))
            require(
                [text(field(p, "type")) for p in params]
                == ["http.ResponseWriter", "*http.Request"],
                "unexpected handler parameters",
            )
            self.writer, self.request = [text(field(p, "name")) for p in params]
        self.block(statements(field(fn, "body")), {}, z3.BoolVal(True))
        require(self.graph.exits, "no modeled response")
        return self.graph

    def definition(self, name):
        matches = self.ep.functions.get(name, [])
        require(len(matches) == 1, "missing or ambiguous function")
        return matches[0]

    def consume(self):
        self.budget -= 1
        require(self.budget >= 0, "expansion budget exceeded")

    def argument(self, node):
        if self.ruby:
            require(
                node.type == "element_reference"
                and text(field(node, "object")) == "params",
                "not a request input",
            )
            key = only(children(node)[1:])
            name = text(key)[1:] if key.type == "simple_symbol" else literal(key)
            require(
                name not in ("action", "controller", "format"), "Rails routing metadata"
            )
            return self.ep.names.get(name, "query." + name)
        method = text(field(node, "function"))
        name = literal(only(children(field(node, "arguments"))))
        if method == self.request + ".PathValue":
            require(name in self.ep.names, "unbound path parameter")
            return self.ep.names[name]
        require(method == self.request + ".URL.Query().Get", "not a query input")
        return "query." + name

    def helper(self, name, args, caller):
        fn = self.definition(name)
        self.graph.calls.append((caller, name))
        params = []
        for p in children(field(fn, "parameters")):
            if self.ruby:
                require(p.type == "identifier", "expected positional parameter")
                params.append((text(p), None))
            else:
                for n in p.children_by_field_name("name"):
                    params.append((text(n), text(field(p, "type"))))
        require(len(params) == len(args), "arity mismatch")
        names = [key for key, _ in params]
        require(len(set(names)) == len(names), "duplicate parameters")
        if self.ruby:
            require("params" not in names, "shadowed request binding")
        local = {k: go_type(v, t) if t else v for (k, t), v in zip(params, args)}
        value = self.block(statements(field(fn, "body")), local, None, name)
        return value if self.ruby else go_type(value, text(field(fn, "result")))

    def expr(self, n, env, owner):
        self.consume()

        def sub(child):
            return self.expr(child, env, owner)

        kind = n.type
        if kind == "identifier":
            require(text(n) in env, "unknown local")
            return env[text(n)]
        if kind in ("integer", "int_literal"):
            require(
                bool(re.fullmatch(r"0|[1-9][0-9]{0,30}", text(n))),
                "expected small decimal literal",
            )
            return Term.number(int(text(n)))
        if kind in ("true", "false"):
            return Term(z3.BoolVal(kind == "true"))
        if kind in ("string", "interpreted_string_literal"):
            return Term(z3.StringVal(literal(n)))
        if kind in (
            "parenthesized_expression",
            "parenthesized_statements",
            "literal_element",
            "expression_list",
            "argument_list",
        ):
            return sub(only(children(n)))
        if kind in ("binary", "binary_expression"):
            return binary(
                text(field(n, "operator")),
                sub(field(n, "left")),
                sub(field(n, "right")),
                ruby=self.ruby,
            )
        if kind in ("unary", "unary_expression"):
            v = sub(only(children(n)))
            if text(n).startswith("!"):
                return Term(z3.Not(v.boolean()))
            if text(n).startswith("-"):
                return binary("-", Term.number(0), v)
        if kind in ("call", "call_expression"):
            name = text(field(n, "method" if self.ruby else "function"))
            args = children(field(n, "arguments"))
            require(not field(n, "block"), "block argument")
            if not self.ruby:
                name = self.ep.references.get(field(n, "function"), name)
            if (
                self.ruby
                and field(n, "receiver")
                and field(n, "receiver").type == "constant"
            ):
                require(text(field(n, "operator")) == ".", "unsupported dispatch")
                name = text(field(n, "receiver")) + "." + name
            elif self.ruby and field(n, "receiver"):
                require(name == "to_i" and not args, "unsupported conversion")
                if owner:
                    require(
                        self.definition(owner).type == "method",
                        "no controller request binding",
                    )
                return self.graph.read(self.argument(field(n, "receiver")))
            elif self.ruby and owner and "." in owner:
                name = owner.split(".")[0] + "." + name
            return self.helper(name, [sub(a) for a in args], owner)
        raise Unsupported("unsupported expression")

    def obj(self, node, env, owner):
        if self.ruby:
            require(node.type == "hash", "expected a JSON object")
            pairs = options(children(node), json_keys=True)
        else:
            require(
                node.type == "composite_literal"
                and field(node, "type").type == "map_type"
                and text(field(field(node, "type"), "key")) == "string",
                "expected a JSON map",
            )
            value_type = text(field(field(node, "type"), "value"))
            require(
                value_type in (*SIGNED, "bool", "string"),
                "unsupported JSON map value type",
            )
            pairs = {}
            for pair in children(field(node, "body")):
                require(pair.type == "keyed_element", "expected a keyed field")
                key = literal(only(children(field(pair, "key"))))
                require(key not in pairs, "duplicate output key")
                pairs[key] = field(pair, "value")
        values = {key: self.expr(value, env, owner) for key, value in pairs.items()}
        if self.ruby:
            return values
        return {k: go_type(v, value_type) for k, v in values.items()}

    def response(self, node, env, status, owner):
        args = children(field(node, "arguments"))
        if self.ruby:
            require(
                text(field(node, "method")) == "render"
                and not field(node, "receiver")
                and not field(node, "block"),
                "unsupported rendering",
            )
            opts = options(args)
            require(
                set(opts) in ({"json"}, {"json", "status"}),
                "unsupported rendering options",
            )
            code = text(opts.get("status")) or "200"
            code = {
                ":ok": "200",
                ":bad_request": "400",
                ":not_found": "404",
                ":created": "201",
            }.get(code, code)
            require(bool(re.fullmatch("[2-5][0-9]{2}", code)), "dynamic status")
            return Reply(int(code), self.obj(opts["json"], env, owner))
        require(
            text(field(node, "function")) == f"json.NewEncoder({self.writer}).Encode",
            "unsupported response",
        )
        return Reply(status or 200, self.obj(only(args), env, owner))

    def _parse_argument(self, call, rhs, error, env, tail):
        """Follow the successful decimal parse path and check its error guard."""
        args = children(field(rhs, "arguments"))
        bits = 64
        if call == "strconv.ParseInt":
            require(
                len(args) == 3
                and text(args[1]) == "10"
                and text(args[2]) in ("8", "16", "32", "64"),
                "non-decimal parse",
            )
            bits = int(text(args[2]))
        else:
            require(len(args) == 1, "invalid parse")
        value = self.graph.read(self.argument(args[0]), bits, 64)
        if error != "_":
            require(
                error not in env and error not in (self.writer, self.request),
                "shadowed parse error",
            )
            require(
                tail
                and tail[0].type == "if_statement"
                and not field(tail[0], "initializer")
                and not field(tail[0], "alternative")
                and re.sub(r"\s", "", text(field(tail[0], "condition")))
                == error + "!=nil",
                "unmodeled parse error",
            )
            tail = tail[1:]
        return value, tail

    def _bind(self, n, env, owner, tail):
        """Extend just this branch's local bindings and return the remaining statements."""
        names = [field(n, "left")] if self.ruby else children(field(n, "left"))
        rhs = field(n, "right") if self.ruby else only(children(field(n, "right")))
        require(all(v.type == "identifier" for v in names), "unsupported binding")
        key = text(names[0])
        require(
            key != "params" if self.ruby else key not in (self.writer, self.request),
            "shadowed request binding",
        )
        require(key not in env and key != "_", "reassigned local")
        call = text(field(rhs, "function"))
        if not self.ruby and call in ("strconv.Atoi", "strconv.ParseInt"):
            require(owner is None and len(names) == 2, "unsupported parse")
            value, tail = self._parse_argument(call, rhs, text(names[1]), env, tail)
        else:
            require(len(names) == 1, "multiple assignment")
            value = self.expr(rhs, env, owner or self.ep.handler)
            if not self.ruby and value.bounds and not value.width:
                value = value.typed(64)
        return {**env, key: value}, tail

    def block(self, seq, env, guard, owner=None, status=None):
        self.consume()
        require(seq, "missing return")
        n, *tail = seq
        fn = owner or self.ep.handler
        if n.type in ("assignment", "short_var_declaration"):
            bindings, rest = self._bind(n, env, owner, tail)
            return self.block(rest, bindings, guard, owner, status)
        if n.type in ("if", "if_statement"):
            require(not field(n, "initializer"), "if initializer")
            test = self.expr(field(n, "condition"), env, fn).boolean()
            alt = field(n, "alternative")
            require(not alt or alt.type in ("else", "block"), "unsupported alternative")
            yes = statements(field(n, "consequence")) + tail
            no = statements(alt) + tail
            if owner is None:
                self.block(yes, env, z3.And(guard, test), None, status)
                self.block(no, env, z3.And(guard, z3.Not(test)), None, status)
                return
            a = self.block(yes, env, None, owner)
            b = self.block(no, env, None, owner)
            require(
                a.width == b.width and a.value.sort() == b.value.sort(),
                "incompatible return branches",
            )
            bounds = (
                (min(*a.bounds, *b.bounds), max(*a.bounds, *b.bounds))
                if a.bounds
                else None
            )
            return Term(z3.If(test, a.value, b.value), bounds, a.width)
        if owner:
            if n.type in ("return", "return_statement"):
                return self.expr(only(children(n)), env, fn)
            require(self.ruby and not tail, "unsupported helper statement")
            return self.expr(n, env, fn)
        if n.type == "expression_statement":
            n = only(children(n))
        if not self.ruby and text(field(n, "function")) == self.writer + ".WriteHeader":
            raw = text(only(children(field(n, "arguments"))))
            require(
                not status and re.fullmatch("[2-5][0-9]{2}", raw), "unsupported status"
            )
            return self.block(tail, env, guard, None, int(raw))
        require(
            not tail
            or (
                tail[0].type in ("return", "return_statement") and not children(tail[0])
            ),
            "additional work after response",
        )
        reply = self.response(n, env, status, fn)
        require(
            reply.status not in (204, 205, 304)
            and not self.ep.label.startswith("HEAD "),
            "bodyless response outside JSON model",
        )
        self.graph.exits.append((guard, reply))
        require(len(self.graph.exits) <= 24, "too many branches")
