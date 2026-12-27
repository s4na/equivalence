"""Recognize the leading write-disabled check in verified Shifter templates."""

import re

from .model import require

_GO_GATE = (
    "\tif !app.write {\n"
    "\t\tw.WriteHeader(http.StatusServiceUnavailable)\n"
    "\t\treturn\n"
    "\t}\n"
)
_GO_HANDLER = r"^func \(app application\) (endpoint[0-9]+)\(w http.ResponseWriter, r \*http.Request\) \{\n"
_RAILS_HANDLER = r"^  def (endpoint[0-9]+)\n    return head\(:service_unavailable\) unless SHIFTED_WRITES\n"


def _guarded_go(directory, kind):
    source = (directory / "main.go").read_text(encoding="utf-8")
    if kind == "exec":
        return set(re.findall(_GO_HANDLER + re.escape(_GO_GATE), source, re.MULTILINE))

    mutation = (directory / "writes.go").read_text(encoding="utf-8")
    if (
        "\nfunc (app application) mutate(w http.ResponseWriter, r *http.Request, m mutation) {\n"
        + _GO_GATE
    ) not in mutation:
        return set()
    return set(
        re.findall(
            _GO_HANDLER + r"\tapp\.mutate\(w, r, mutation\{", source, re.MULTILINE
        )
    )


def _guarded_rails(directory, kind):
    if kind == "exec":
        command = (directory / "config/commands.rb").read_text(encoding="utf-8")
        if (
            "\n  def call(env)\n    return [503, {}, []] unless SHIFTED_WRITES\n"
            not in command
        ):
            return set()
        config = (directory / "config/environment.rb").read_text(encoding="utf-8")
        return set(
            re.findall(
                r'^  "(endpoint[0-9]+)" => ShiftedCommand\.new\(', config, re.MULTILINE
            )
        )
    controller = (directory / "app/controllers/shifted_controller.rb").read_text(
        encoding="utf-8"
    )
    return set(re.findall(_RAILS_HANDLER, controller, re.MULTILINE))


def disabled_statuses(directory, target, bindings):
    """Read each known template once. A changed template needs a fresh review."""
    guarded = _guarded_go if target == "to-go" else _guarded_rails
    statuses = {}
    for kind in ("write", "exec"):
        handlers = {
            handler for handler, spec in bindings.values() if spec["kind"] == kind
        }
        if handlers:
            require(
                handlers == guarded(directory, kind),
                "unrecognized write-disabled response",
            )
            statuses.update(dict.fromkeys(handlers, 503))
    return statuses
