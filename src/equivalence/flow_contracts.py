"""Check each capture against its contract even if its peer is missing."""

from . import batches, checkpoints, snapshots
from . import contracts as acceptance
from .contract_result import aggregate
from .flow_fields import changes, valid_digest
from .flow_layers import complete
from .observation_json import observation_key


def publication(capture, target):
    # A missing peer or a different initial state prevents comparison,
    # but cannot erase a verified violation in this execution.
    unknown = {"result": "unknown"}
    if (
        not valid_digest(capture.get("initial"))
        or capture.get("profile") not in ("mysql", batches.PROFILE)
        or capture.get("projection", "sql") != "sql"
        or capture.get("issues")
        or capture.keys() & {"scenario", "races"}
        or not all(
            complete(name, capture) for name in ("jobs", "mysql", "order", "state")
        )
    ):
        return unknown
    if capture["profile"] == batches.PROFILE:
        if capture.keys() & {
            "request",
            "http",
            "projection",
            "sources",
            "fixtures",
        } or not batches.consistent(capture):
            return unknown
    elif (
        "batch" in capture
        or not acceptance.valid_request(capture.get("request"))
        or not complete("http", capture)
    ):
        return unknown
    return checkpoints.assess(capture, target)


def _contract_layers(record):
    profile = record.get("profile")
    if profile == snapshots.PROFILE and not snapshots.scope(record):
        return set()
    if (
        not valid_digest(record.get("initial"))
        or profile not in ("mysql", batches.PROFILE, snapshots.PROFILE)
        or record.get("projection", "sql") != "sql"
        or record.keys() & {"races", "scenario"}
    ):
        return set()
    valid = {
        name
        for name in ("http", "mysql", "order", "jobs", "state")
        if complete(name, record) and name not in record.get("issues", {})
    }
    if profile == batches.PROFILE:
        if (
            "jobs" not in valid
            or record.keys() & {"request", "http", "projection", "sources", "fixtures"}
            or not batches.consistent(record)
        ):
            return set()
        valid.add("batch")
    elif "batch" in record or not acceptance.valid_request(record.get("request")):
        return set()
    else:
        valid.add("request")
    if "jobs" in valid:
        jobs = record["jobs"]
        if any(job.get("issues") for job in jobs["events"]):
            valid.difference_update({"jobs", "state"})
        try:
            net = batches._net_state([{"state": jobs["foreground"]}, *jobs["events"]])
            if "state" in valid and observation_key(net) != observation_key(
                record["state"]
            ):
                valid.difference_update({"state", "jobs"})
        except (ValueError, TypeError):
            valid.difference_update({"state", "jobs"})
    if "state" in valid and not acceptance.valid_state(record["state"]):
        valid.discard("state")
    return valid


def assess_contracts(rows, left, right, contracts):
    """Check references after all cases have passed input validation."""
    for side, records in (("left", left), ("right", right)):
        captures = {}
        for row in rows:
            case = row["case"]
            record = records.get(case, {})
            captures[case] = record, _contract_layers(record)
        for row in rows:
            case = row["case"]
            row.setdefault("contract", {})[side] = acceptance.inspect(
                captures, case, contracts.get(case), changes, publication
            )
    for row in rows:
        contract = row["contract"]
        contract["result"] = aggregate(
            [contract[side]["result"] for side in ("left", "right")]
        )
