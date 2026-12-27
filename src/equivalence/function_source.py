"""Read top-level Go functions and Ruby methods from a single source file."""

import os
import re
import stat
from pathlib import Path

import tree_sitter_go
import tree_sitter_ruby
from tree_sitter import Language, Parser

from .model import require
from .syntax import children, field, text

_FILE_LIMIT = 1024 * 1024
_GO_RESERVED = {"main", "init", "int", "bool", "true", "false", "nil"}


def _read(path):
    require(stat.S_ISREG(path.lstat().st_mode), "expected a regular source file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        require(stat.S_ISREG(os.fstat(fd).st_mode), "expected a regular source file")
        data = stream.read(_FILE_LIMIT + 1)
    require(len(data) <= _FILE_LIMIT, "source file too large")
    data.decode("utf-8")
    return data


def read_functions(file):
    path = Path(file)
    require(path.suffix in (".go", ".rb"), "expected .go or .rb source")
    ruby = path.suffix == ".rb"
    language = tree_sitter_ruby if ruby else tree_sitter_go
    top = Parser(Language(language.language())).parse(_read(path)).root_node
    require(not top.has_error, "source syntax error")
    declarations = children(top)
    if not ruby:
        require(
            declarations
            and declarations[0].type == "package_clause"
            and [text(n) for n in children(declarations[0])] == ["main"],
            "expected Go package main",
        )
        declarations = declarations[1:]
    require(0 < len(declarations) <= 64, "expected 1 to 64 functions")
    index = {}
    for fn in declarations:
        name = text(field(fn, "name"))
        require(
            fn.type == ("method" if ruby else "function_declaration")
            and re.fullmatch(r"[a-z][a-zA-Z_0-9]*", name)
            and (ruby or name not in _GO_RESERVED)
            and name not in index,
            "unsupported or duplicate top-level declaration",
        )
        index[name] = fn
    return ruby, index


def signature(fn, ruby):
    params = children(field(fn, "parameters"))
    require(len(params) == 1, "expected one integer argument")
    param = params[0]
    if ruby:
        require(param.type == "identifier", "expected a positional argument")
        name = text(param)
        result = None
    else:
        require(
            field(fn, "type_parameters") is None
            and param.type == "parameter_declaration"
            and len(param.children_by_field_name("name")) == 1
            and text(field(param, "type")) == "int",
            "expected one Go int argument",
        )
        name = text(field(param, "name"))
        result = text(field(fn, "result"))
        require(result in ("int", "bool"), "expected a Go int or bool result")
    require(
        re.fullmatch(r"[a-z][a-zA-Z_0-9]*", name)
        and (ruby or name not in _GO_RESERVED),
        "unsupported argument name",
    )
    return name, result
