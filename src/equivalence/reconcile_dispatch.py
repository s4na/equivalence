"""Check that two concrete requests exercise the selected Rails and Go handlers."""

from functools import lru_cache

from . import go_boundaries, snapshots
from .contracts import valid_request, valid_state
from .flows import ALL_LAYERS
from .model import Unsupported
from .observation_json import observation_key
from .rails_routes import resolve_route


def _supported(record):
    return (
        isinstance(record, dict)
        and record.get("profile") in ("mysql", "http+state")
        and record.get("projection", "sql") == "sql"
        and not record.keys() & {"scenario", "races", "batch", "fixtures", "sources"}
        and isinstance(record.get("issues", {}), dict)
        and record.get("issues", {}).keys() <= set(ALL_LAYERS)
    )


class Dispatch:
    """Keep concrete Rails route lookups local to one source comparison."""

    def __init__(self, rails, route, wrappers, overlaps):
        self.route = route
        self.overlaps = overlaps
        self.resolve = lru_cache(maxsize=512)(
            lambda label: resolve_route(rails, label, wrappers)
        )

    def mismatch(self, pair):
        """Return the first reason the pair cannot be compared, or None."""
        if not all(_supported(record) for record in pair):
            return "missing or unsupported capture"
        request = pair[0].get("request")
        if not valid_request(request) or observation_key(request) != observation_key(
            pair[1].get("request")
        ):
            return "missing or different request"
        url = request["path"].partition("?")[0]
        if (
            any(s in url for s in ("#", "\\", "//", "{", "}"))
            or " " in url
            or any(p.startswith(":") or p in (".", "..") for p in url.split("/"))
        ):
            return "unsupported concrete request"
        try:
            matched = self.resolve(request["method"] + " " + url)
        except Unsupported:
            return "unresolved concrete request"
        if matched != self.route or "possible_shadow_line" in matched:
            return "request dispatch does not identify the selected action"
        if go_boundaries.ambiguous(request, self.overlaps):
            return "ambiguous Go dispatch"
        if all(
            valid_state(row.get("state")) for row in pair
        ) and not snapshots.same_start(pair[0]["state"], pair[1]["state"]):
            return "conflicting initial rows"
        return None
