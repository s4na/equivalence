"""Match generated route entries to registered endpoints or explicit manual slots."""

from .inventory_patterns import route_pattern
from .model import require
from .observation_json import observation_key, read_json
from .shifter_responses import validate_response


def registered_assignments(directory, document, *, partial):
    """Check the tables in order. Keep all registrations, even for the same pattern."""
    table = "shifted/routes.json" if document["target"] == "to-go" else "routes.json"
    router = read_json((directory / table).read_bytes())
    routes = document.get("routes")
    endpoints = document.get("endpoints")
    issues = document.get("issues")
    require(
        isinstance(issues, list)
        and (partial or not issues)
        and isinstance(routes, list)
        and 0 < len(routes) <= 4096
        and isinstance(endpoints, list)
        and isinstance(router, dict)
        and router.get("format") == "shifter-routes-v1"
        and router.get("issues", []) == []
        and isinstance(router.get("routes"), list)
        and len(router["routes"]) == len(routes),
        "incomplete generated routes",
    )
    assignments = []
    index = 0
    for source, entry in zip(routes, router["routes"], strict=True):
        require(
            isinstance(source, dict)
            and isinstance(source.get("method"), str)
            and isinstance(source.get("path"), str)
            and isinstance(source.get("target"), str)
            and source["target"]
            and isinstance(entry, dict),
            "invalid registration",
        )
        key, _ = route_pattern(source["method"], source["path"], "ruby")
        manual = "manual:" + source["target"]
        if partial and issues and entry.get("target") == manual:
            handler, endpoint = manual, None
        else:
            require(index < len(endpoints), "missing endpoint")
            handler, endpoint = f"endpoint{index}", endpoints[index]
            require(
                isinstance(endpoint, dict)
                and observation_key(source) == observation_key(endpoint.get("route")),
                "unresolved generated binding",
            )
            validate_response(endpoint, document.get("origin"))
            index += 1
        require(
            observation_key(entry) == observation_key({**source, "target": handler}),
            "mismatched route table",
        )
        assignments.append((key, handler, endpoint))
    require(index == len(endpoints), "unassigned endpoint")
    return assignments


def planned_bindings(directory, document, *, partial=False):
    """Only unambiguous patterns can identify a handler for comparison."""
    bindings = {}
    for key, handler, endpoint in registered_assignments(
        directory, document, partial=partial
    ):
        require(key not in bindings, "ambiguous generated route")
        bindings[key] = (handler, endpoint)
    return bindings
