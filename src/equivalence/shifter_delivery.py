"""Check the static dependencies of a native server independently of HTTP cases."""

from .shifter_go_declarations import declaration_gaps as go_declarations
from .shifter_go_delivery import missing_go_handlers
from .shifter_rails_delivery import missing_rails_handlers
from .shifter_ruby_declarations import declaration_gaps as ruby_declarations
from .shifter_schema import schema_gaps


def native_gaps(source, app, routes, *, to_go):
    """Keep all findings even when one of the generated parts is unavailable."""
    handlers = missing_go_handlers if to_go else missing_rails_handlers
    declarations = ruby_declarations if to_go else go_declarations
    gaps = {
        "unresolved_handlers": handlers(app, routes),
        "declarations": declarations(source, app),
    }
    if to_go:
        schema = schema_gaps(source, app)
        if schema is not None:
            gaps["schema"] = schema
    return gaps
