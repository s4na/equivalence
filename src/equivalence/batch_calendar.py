"""Compare scheduled UTC instants over a bounded window and prepare worker inputs."""

import json
import re
from calendar import monthrange
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .model import Unsupported, require


def _instant(value):
    require(
        isinstance(value, str)
        and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?(?:Z|\+00:00)",
            value,
        ),
        "expected a UTC timestamp",
    )
    return datetime.fromisoformat(value)


def _field(field, low, high):
    values = set()
    for part in field.split(","):
        match = re.fullmatch(
            r"(\*|[0-9]{1,2})(?:-([0-9]{1,2}))?(?:/([0-9]{1,2}))?", part
        )
        require(match, "expected a numeric cron field")
        first, last, step = match.groups()
        if first == "*":
            require(last is None, "invalid cron range")
            start, stop = low, high
        else:
            require(last or not step, "steps require a range or wildcard")
            start, stop = int(first), int(last or first)
        stride = int(step or "1")
        require(low <= start <= stop <= high and stride > 0, "invalid cron field")
        values.update(range(start, stop + 1, stride))
    return sorted(values)


def _fields(schedule):
    require(isinstance(schedule, str) and len(schedule) <= 256, "invalid schedule")
    daily = re.fullmatch(
        r"every day at ([0-9]{1,2})(?::([0-9]{2}))? *(am|pm)?", schedule.strip().lower()
    )
    if daily:
        hour, minute, suffix = daily.groups()
        if suffix:
            require(1 <= int(hour) <= 12, "invalid 12-hour clock")
            hour = str(int(hour) % 12 + (12 if suffix == "pm" else 0))
        require(minute or suffix, "specify minutes or am/pm")
        schedule = f"{minute or '0'} {hour} * * *"

    fields = schedule.split()
    require(len(fields) == 5, "expected a five-field cron schedule")
    minute, hour, day, month, weekday = fields
    require(day == "*" or weekday == "*", "cannot restrict both day and weekday")
    return (
        _field(minute, 0, 59),
        _field(hour, 0, 23),
        None if day == "L" else _field(day, 1, 31),
        _field(month, 1, 12),
        {n % 7 for n in _field(weekday, 0, 7)},
    )


def _occurrences(spec, start, end):
    require(
        isinstance(spec, dict)
        and {"schedule", "zone"} <= spec.keys() <= {"schedule", "zone", "gap", "fold"},
        "expected schedule, zone and optional gap and fold policies",
    )
    key = spec["zone"]
    require(
        isinstance(key, str)
        and len(key) <= 128
        and re.fullmatch(r"[a-zA-Z0-9_+-]+(?:/[a-zA-Z0-9_+-]+)*", key)
        and not key.startswith(("posix/", "right/"))
        and key != "localtime",
        "expected a named time zone",
    )
    zone = ZoneInfo(key)
    if "gap" in spec:
        require(spec["gap"] == "skip", "unsupported gap policy")
    if "fold" in spec:
        require(spec["fold"] in ("first", "second", "both"), "unsupported fold policy")
    minutes, hours, days, months, weekdays = _fields(spec["schedule"])
    fires = set()
    # UTC offsets are strictly less than a day, including at date line changes.
    date = start.date() - timedelta(days=1)
    while date <= end.date() + timedelta(days=1):
        if (
            date.month in months
            and date.isoweekday() % 7 in weekdays
            and (
                date.day == monthrange(date.year, date.month)[1]
                if days is None
                else date.day in days
            )
        ):
            for hour in hours:
                for minute in minutes:
                    wall = datetime(date.year, date.month, date.day, hour, minute)
                    fires.update(_resolve(wall, zone, spec, start, end))
                    require(len(fires) <= 1024, "more than 1024 occurrences per side")
        date += timedelta(days=1)
    return {fire.isoformat().replace("+00:00", "Z") for fire in fires}


def _resolve(wall, zone, spec, start, end):
    # A gap projects to two *other* local times. A fold round-trips twice.
    candidates = sorted(
        {wall.replace(tzinfo=zone, fold=i).astimezone(UTC) for i in (0, 1)}
    )
    if candidates[-1] < start or candidates[0] >= end:
        return []
    valid = [t for t in candidates if t.astimezone(zone).replace(tzinfo=None) == wall]
    if not valid:
        require("gap" in spec, f"specify gap for nonexistent {wall} in {zone}")
    if len(valid) == 2 and any(start <= t < end for t in valid):
        require("fold" in spec, f"specify fold for repeated {wall} in {zone}")
        if spec["fold"] != "both":
            valid = [valid[0] if spec["fold"] == "first" else valid[1]]
    return [t for t in valid if start <= t < end]


def compare_calendar(spec):
    """Report only schedule differences. Worker execution requires a separate recording."""
    try:
        required = {"start", "end", "left", "right", "kind"}
        require(
            isinstance(spec, dict) and required <= spec.keys() <= required | {"args"},
            "expected start, end, left, right, kind and optional args",
        )
        start, end = _instant(spec["start"]), _instant(spec["end"])
        require(
            start < end <= start + timedelta(days=400),
            "expected a window of up to 400 days",
        )
        kind, args = spec["kind"], spec.get("args", {})
        require(
            isinstance(kind, str) and 0 < len(kind.strip()) and len(kind) <= 256,
            "invalid batch kind",
        )
        require(
            isinstance(args, dict)
            and "as_of" not in args
            and len(json.dumps(args, allow_nan=False)) <= 4096,
            "expected a small argument object without as_of",
        )
        left = _occurrences(spec["left"], start, end)
        right = _occurrences(spec["right"], start, end)
        require(left or right, "no scheduled occurrences in the window")
    except (
        Unsupported,
        ZoneInfoNotFoundError,
        OverflowError,
        ValueError,
        OSError,
    ) as exc:
        return {
            "result": "unknown",
            "reason": str(exc),
            "batches": {},
            "shared": [],
            "left_only": [],
            "right_only": [],
        }

    return {
        "result": "match" if left == right else "different",
        "shared": sorted(left & right),
        "left_only": sorted(left - right),
        "right_only": sorted(right - left),
        "batches": {
            f"at-{stamp}": {"kind": kind, "args": {**args, "as_of": stamp}}
            for stamp in sorted(left | right)
        },
    }
