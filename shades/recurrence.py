"""Recurrence rules of the scheduled wake-ups (PLAN §4.2 bis, P2-12). Pure.

A small format of our own, read by the dashboard (``shade_wakeups.recurrence``)::

    {"freq": "weekly", "interval": 1, "days": ["fri"], "time": "18:00",
     "start": "2026-12-11", "until": null, "count": null}

- ``freq``: ``daily`` / ``weekly`` / ``monthly`` / ``yearly``;
- ``interval``: every N periods (``2`` + ``weekly`` = every other week),
  counted from ``start`` (the local date the rule was created on);
- ``days``: weekly only, ``mon`` … ``sun`` (at least one);
- ``month_day``: monthly / yearly (1-31); ``month``: yearly (1-12);
- ``time``: local ``HH:MM`` in the wake-up's IANA ``timezone``;
- ``until``: last local date (inclusive), ``count``: number of fires; both optional.

Every occurrence is computed in local time, then converted to UTC, so
"every day at 9:00" stays at 9:00 across daylight saving time. Edge cases,
decided once (PLAN §4.2 bis): day 31 → the last day of a shorter month;
29 February → 28 February in other years; a local time that does not exist
(spring forward) → the next minute that exists; a time that exists twice
(fall back) → the first one. Only ``zoneinfo`` (standard library).
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, Optional

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

FREQS = ("daily", "weekly", "monthly", "yearly")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MAX_INTERVAL = 52
MAX_COUNT = 1000
#: How far a search looks ahead (an every-4-years 29 February fits).
_HORIZON_DAYS = 366 * 5
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class RecurrenceError(ValueError):
    """``code`` is an ``actions.reasons.wakeup_<code>`` suffix."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def zone(name: Optional[str]) -> ZoneInfo:
    """The IANA zone, or raise ``RecurrenceError("timezone")``."""
    try:
        return ZoneInfo(str(name or "UTC"))
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise RecurrenceError("timezone") from None


def parse_time(value: Any) -> time:
    match = _TIME.match(str(value or "").strip())
    if not match:
        raise RecurrenceError("time")
    return time(int(match.group(1)), int(match.group(2)))


def _parse_date(value: Any) -> date:
    if not isinstance(value, str) or not _DATE.match(value):
        raise RecurrenceError("date")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise RecurrenceError("date") from None


def normalize(raw: Dict[str, Any], *, start: date) -> Dict[str, Any]:
    """Validate a rule and return its stored form (raises ``RecurrenceError``)."""
    if not isinstance(raw, dict):
        raise RecurrenceError("recurrence")
    freq = raw.get("freq")
    if freq not in FREQS:
        raise RecurrenceError("recurrence")
    interval = raw.get("interval", 1)
    if not isinstance(interval, int) or isinstance(interval, bool) \
            or not 1 <= interval <= MAX_INTERVAL:
        raise RecurrenceError("interval")
    at = parse_time(raw.get("time"))
    out: Dict[str, Any] = {"freq": freq, "interval": interval, "time": at.strftime("%H:%M"),
                           "start": (_parse_date(raw["start"]) if raw.get("start")
                                     else start).isoformat(),
                           "until": None, "count": None}
    if freq == "weekly":
        days = raw.get("days") or []
        if not isinstance(days, list) or not days or any(d not in DAYS for d in days):
            raise RecurrenceError("days")
        out["days"] = [d for d in DAYS if d in days]
    if freq in ("monthly", "yearly"):
        month_day = raw.get("month_day")
        if not isinstance(month_day, int) or isinstance(month_day, bool) \
                or not 1 <= month_day <= 31:
            raise RecurrenceError("month_day")
        out["month_day"] = month_day
    if freq == "yearly":
        month = raw.get("month")
        if not isinstance(month, int) or isinstance(month, bool) or not 1 <= month <= 12:
            raise RecurrenceError("month")
        if month_day > [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]:
            raise RecurrenceError("month_day")
        out["month"] = month
    if raw.get("until"):
        until = _parse_date(raw["until"])
        if until < date.fromisoformat(out["start"]):
            raise RecurrenceError("until")
        out["until"] = until.isoformat()
    if raw.get("count") is not None:
        count = raw.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= MAX_COUNT:
            raise RecurrenceError("count")
        out["count"] = count
    return out


def to_utc(day: date, at: time, tz: ZoneInfo) -> datetime:
    """Local ``day`` + ``at`` in ``tz`` → aware UTC. A time skipped by the clock
    change → the next minute that exists; a repeated one → the first (fold 0)."""
    local = datetime.combine(day, at)
    for _ in range(24 * 60):
        aware = local.replace(tzinfo=tz)
        utc = aware.astimezone(timezone.utc)
        if utc.astimezone(tz).replace(tzinfo=None) == local:
            return utc
        local += timedelta(minutes=1)
    raise RecurrenceError("time")   # pragma: no cover - no zone skips a whole day


def _clamp_day(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _matches(rule: Dict[str, Any], day: date, start: date) -> bool:
    freq, interval = rule["freq"], rule.get("interval") or 1
    if freq == "daily":
        return (day - start).days % interval == 0
    if freq == "weekly":
        if DAYS[day.weekday()] not in rule["days"]:
            return False
        weeks = ((day - timedelta(days=day.weekday()))
                 - (start - timedelta(days=start.weekday()))).days // 7
        return weeks % interval == 0
    if freq == "monthly":
        months = (day.year - start.year) * 12 + day.month - start.month
        return months % interval == 0 and day == _clamp_day(day.year, day.month,
                                                            rule["month_day"])
    years = day.year - start.year
    return (years % interval == 0 and day.month == rule["month"]
            and day == _clamp_day(day.year, rule["month"], rule["month_day"]))


def next_after(rule: Dict[str, Any], tz_name: str, after: datetime, *,
               fired: int = 0) -> Optional[datetime]:
    """The first occurrence strictly after ``after`` (aware), in UTC; None once the
    rule has ended (``until`` passed, ``count`` reached). ``fired``: fires so far."""
    if rule.get("count") is not None and fired >= rule["count"]:
        return None
    tz = zone(tz_name)
    at = parse_time(rule["time"])
    start = date.fromisoformat(rule["start"])
    until = date.fromisoformat(rule["until"]) if rule.get("until") else None
    day = max(after.astimezone(tz).date(), start)
    for _ in range(_HORIZON_DAYS):
        if until is not None and day > until:
            return None
        if _matches(rule, day, start):
            when = to_utc(day, at, tz)
            if when > after:
                return when
        day += timedelta(days=1)
    return None


def first(rule: Dict[str, Any], tz_name: str, now: datetime) -> Optional[datetime]:
    """The first fire of a new rule (strictly after ``now``)."""
    return next_after(rule, tz_name, now, fired=0)


def describe(rule: Dict[str, Any]) -> str:
    """Compact English summary (the model repeats it in its own words)."""
    every = rule.get("interval") or 1
    unit = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}[rule["freq"]]
    text = f"every {unit}" if every == 1 else f"every {every} {unit}s"
    if rule["freq"] == "weekly":
        text += " on " + ",".join(rule["days"])
    if rule["freq"] == "monthly":
        text += f" on day {rule['month_day']}"
    if rule["freq"] == "yearly":
        text += f" on {rule['month']:02d}-{rule['month_day']:02d}"
    text += f" at {rule['time']}"
    if rule.get("until"):
        text += f" until {rule['until']}"
    if rule.get("count"):
        text += f", {rule['count']} times"
    return text
