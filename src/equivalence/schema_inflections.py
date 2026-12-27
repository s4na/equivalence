"""Infer conventional English foreign keys without loading an initializer."""

import re

from .model import require

# Match suffixes on the entire name. A custom rule also applies to compound
# names. Acronyms affect constant names, not the two operations here.
_IRREGULAR = (
    ("person", "people"),
    ("man", "men"),
    ("child", "children"),
    ("sex", "sexes"),
    ("move", "moves"),
    ("zombie", "zombies"),
)


class Inflections:
    def __init__(self):
        self.rules = list(_IRREGULAR)
        self.invariant = {
            "equipment",
            "information",
            "rice",
            "money",
            "species",
            "series",
            "fish",
            "sheep",
            "jeans",
            "police",
        }

    def irregular(self, singular, plural):
        self.invariant.difference_update((singular, plural))
        self.rules.append((singular, plural))

    def _custom(self, name, *, plural):
        if name in self.invariant:
            return name
        for one, many in reversed(self.rules):
            for suffix in (many, one):
                if name.endswith(suffix):
                    return name.removesuffix(suffix) + (many if plural else one)
        return None

    def singular(self, name):
        if word := self._custom(name, plural=False):
            return word
        require(
            not name.startswith("oxen") and name not in ("axes", "mice", "lice"),
            "unsupported implicit foreign key column",
        )
        if name.endswith(("ss", "news", "series", "status", "alias", "bus")):
            return name
        if name.endswith(("movies", "shoes", "databases", "tives", "hives")):
            return name[:-1]
        if name.endswith(
            ("xes", "ches", "sses", "shes", "statuses", "aliases", "buses", "oes")
        ):
            return name[:-2]
        if re.search(r"([^aeiouy]|qu)ies$", name):
            return name[:-3] + "y"
        # Leave exceptional suffixes to explicit foreign key declarations.
        require(
            not re.search(
                r"(ves|analyses|bases|diagnoses|parentheses|prognoses|synopses|theses|"
                r"crises|testes|vertices|indices|matrices|quizzes|is|ia|ta|octopus|virus|octopi|viri)$",
                name,
            ),
            "unsupported implicit foreign key column",
        )
        return name.removesuffix("s")

    def plural(self, name):
        if word := self._custom(name, plural=True):
            return word
        require(
            name
            not in ("ox", "oxen", "mouse", "louse", "mice", "lice", "axis", "testis")
            and not re.search(
                r"(quiz|octopus|virus|octopi|viri|buffalo|tomato|ia|ta|ium|tum|sis|"
                r"fe|lf|rf|(?:ind|matr|vert)[ie]x)$",
                name,
            ),
            "unsupported implicit foreign key target",
        )
        if name.endswith(("ss", "sh", "ch", "x", "status", "alias", "bus")):
            return name + "es"
        if re.search(r"([^aeiouy]|qu)y$", name):
            return name[:-1] + "ies"
        return name if name.endswith("s") else name + "s"
