"""
Opening hours of a ticket panel. Pure: no Discord, no database.

Stored on the panel as ``schedule``::

    {"days": [0, 1, 2, 3, 4], "start": 18, "end": 10, "timezone": "Europe/Paris"}

``None`` means always open, which is also what "every day, all day" is stored
as: there is no on/off switch, a restriction exists as soon as the days or the
hours are narrowed.

- ``days``: 0 = Monday … 6 = Sunday (``date.weekday()``).
- ``start`` / ``end``: whole hours, 0-23. The end hour is excluded (18 → 10
  closes at 10:00). ``start == end`` means the whole day.
- ``end < start`` runs overnight and belongs to the day it **starts** on:
  Friday 18 → 10 stays open until Saturday 10:00.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

ALL_DAYS = list(range(7))
DEFAULT_TIMEZONE = "Europe/Paris"

#: The zones offered in /config (a select holds 25). The dashboard offers the
#: same list; any other valid IANA name stored through the API is honoured.
TIMEZONES = (
    "UTC", "Europe/London", "Europe/Paris", "Europe/Athens", "Europe/Moscow",
    "Africa/Casablanca", "America/Sao_Paulo", "America/Halifax", "America/New_York",
    "America/Chicago", "America/Denver", "America/Los_Angeles", "America/Anchorage",
    "Pacific/Honolulu", "America/Martinique", "Indian/Reunion", "Asia/Dubai",
    "Asia/Karachi", "Asia/Kolkata", "Asia/Bangkok", "Asia/Shanghai", "Asia/Tokyo",
    "Australia/Sydney", "Pacific/Noumea", "Pacific/Auckland",
)

#: Where the timezone starts, from the server language.
_LOCALE_TIMEZONES = {
    "fr": "Europe/Paris", "de": "Europe/Berlin", "es-ES": "Europe/Madrid",
    "pt-BR": "America/Sao_Paulo", "en-US": "America/New_York",
}


def default_timezone(locale: str) -> str:
    zone = _LOCALE_TIMEZONES.get(locale, DEFAULT_TIMEZONE)
    return zone if zone in TIMEZONES else DEFAULT_TIMEZONE


def valid_timezone(name: Any) -> bool:
    if not isinstance(name, str) or not name:
        return False
    try:
        ZoneInfo(name)
    except Exception:  # noqa: BLE001 - unknown, malformed or path-like key
        return False
    return True


def _hour(value: Any) -> int:
    try:
        hour = int(value)
    except (TypeError, ValueError):
        return 0
    return hour if 0 <= hour <= 23 else 0


def normalize_schedule(raw: Any) -> Optional[Dict[str, Any]]:
    """The stored shape, or ``None`` when nothing restricts the panel.

    No usable day means every day: closing a panel is what pausing it is for.
    """
    if not isinstance(raw, dict):
        return None
    listed = raw.get("days")
    days = sorted({d for d in listed if type(d) is int and 0 <= d <= 6}) \
        if isinstance(listed, list) else []
    days = days or list(ALL_DAYS)
    start, end = _hour(raw.get("start")), _hour(raw.get("end"))
    if start == end:
        start = end = 0
        if days == ALL_DAYS:
            return None
    zone = raw.get("timezone")
    return {"days": days, "start": start, "end": end,
            "timezone": zone if valid_timezone(zone) else DEFAULT_TIMEZONE}


def is_open(schedule: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> bool:
    if not schedule:
        return True
    now = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(schedule["timezone"]))
    days, start, end = schedule["days"], schedule["start"], schedule["end"]
    today, hour = now.weekday(), now.hour
    if start == end:
        return today in days
    if start < end:
        return today in days and start <= hour < end
    # Overnight: this evening's window, or the one opened yesterday.
    return (today in days and hour >= start) or ((today - 1) % 7 in days and hour < end)


def next_opening(schedule: Dict[str, Any], now: Optional[datetime] = None) -> datetime:
    """When a closed panel opens again (aware datetime)."""
    zone = ZoneInfo(schedule["timezone"])
    now = (now or datetime.now(timezone.utc)).astimezone(zone)
    for offset in range(8):
        date = now.date() + timedelta(days=offset)
        opening = datetime.combine(date, time(schedule["start"]), tzinfo=zone)
        if date.weekday() in schedule["days"] and opening > now:
            return opening
    raise ValueError("a schedule always has an opening within a week")


# display
def is_english(locale: str) -> bool:
    return str(locale).startswith("en")


def week(locale: str) -> List[int]:
    """The days in reading order: Sunday first in English."""
    return [6, 0, 1, 2, 3, 4, 5] if is_english(locale) else list(ALL_DAYS)


def format_hour(hour: int, locale: str) -> str:
    """``6 PM`` in English, ``18h`` in French, ``18:00`` elsewhere."""
    if is_english(locale):
        return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"
    if str(locale).startswith("fr"):
        return f"{hour:02d}h"
    return f"{hour:02d}:00"