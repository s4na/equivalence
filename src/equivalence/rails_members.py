"""Ruby method precedence, visibility and the model facts collected for a class."""

from dataclasses import dataclass
from dataclasses import field as factory

from .rails_names import _name
from .syntax import field, text


@dataclass
class Members:
    record: bool = False
    methods: dict = factory(default_factory=dict)
    overridden: dict = factory(default_factory=dict)
    json_wrapper: tuple | None = None
    wrap_json: bool | None = True
    private: set = factory(default_factory=set)
    # Named scopes, generated enum scopes and explicit singleton methods
    # share a single Ruby method table. Only the winning definition survives.
    class_methods: dict = factory(default_factory=dict)
    action_callbacks: list = factory(default_factory=list)
    model_callbacks: list = factory(default_factory=list)
    conditional_callbacks: set = factory(default_factory=set)
    aliases: dict = factory(default_factory=dict)
    delegates: dict = factory(default_factory=dict)
    stores: dict = factory(default_factory=dict)
    param_attribute: str = ""
    reflections: dict = factory(default_factory=dict)
    associations: dict = factory(default_factory=dict)
    unresolved_associations: dict = factory(default_factory=dict)
    association_scopes: dict = factory(default_factory=dict)
    association_keys: dict = factory(default_factory=dict)
    through: dict = factory(default_factory=dict)
    through_sources: dict = factory(default_factory=dict)
    belongs_to: dict = factory(default_factory=dict)
    collections: dict = factory(default_factory=dict)
    extensions: dict = factory(default_factory=dict)
    enums: dict = factory(default_factory=dict)
    constants: dict = factory(default_factory=dict)

    @property
    def callbacks(self):
        """Names of unconditional before actions in execution order."""
        return [
            item.name
            for item in self.action_callbacks
            if item.phase == "before" and item.condition is None
        ]

    def define(self, node, private, singleton, direct):
        name = text(field(node, "name"))
        if singleton:
            target = self.class_methods if singleton == "extension" else direct
            target[name] = ("method", node)
        else:
            self.methods[name] = node
            if private:
                self.private.add(name)
            else:
                self.private.discard(name)

    def visibility(self, method, args):
        for arg in args:
            if arg.type == "method":
                name = text(field(arg, "name"))
                self.methods[name] = arg
            else:
                name = _name(arg)
            if method == "public":
                self.private.discard(name)
            else:
                self.private.add(name)

    def merge(self, own, action, direct):
        self.private.difference_update(own.methods)
        self.private.update(own.private)
        if action:
            for name, method in own.methods.items():
                if name in self.methods:
                    self.overridden[method.id] = self.methods[name]
        self.methods.update(own.methods)
        self.class_methods.update(own.class_methods)
        if direct is not None:
            self.class_methods.update(direct)
        self.constants.update(own.constants)
