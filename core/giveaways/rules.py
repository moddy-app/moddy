"""Giveaway rules: duration, who may enter, chances and the draw.

Pure: no Discord, no database. See docs/features/GIVEAWAYS.md.
"""

from __future__ import annotations

import random
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

MIN_DURATION = timedelta(minutes=1)
MAX_DURATION = timedelta(days=60)
MAX_PRIZE = 200
MAX_WINNERS = 20
#: Giveaways running at once on one server.
MAX_RUNNING = 25
MAX_REQUIRED_ROLES = 2
MAX_BONUS_CHANCES = 10
MAX_MESSAGES = 100_000
#: Right numbers of the counting game a giveaway may ask for.
MAX_COUNTED = 1_000_000
MAX_AGE_DAYS = 3650
MAX_ENTRIES = 100_000

RUNNING, PAUSED, DRAWING, ENDED = "running", "paused", "drawing", "ended"

_DURATION_RE = re.compile(r"(\d+)\s*([smhdw])")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: Optional[str]) -> timedelta:
    """``"30m"``, ``"2h"``, ``"1d12h"``, ``"1w"`` -> a timedelta; a bare number
    is minutes. ``ValueError`` for anything else or outside 1 minute .. 60 days."""
    raw = (text or "").strip().lower()
    if raw.isdigit():
        raw += "m"
    pieces = list(_DURATION_RE.finditer(raw))
    if not pieces or _DURATION_RE.sub("", raw).strip():
        raise ValueError(f"Invalid duration: {text!r}")
    seconds = sum(int(m.group(1)) * _UNIT_SECONDS[m.group(2)] for m in pieces)
    if not MIN_DURATION.total_seconds() <= seconds <= MAX_DURATION.total_seconds():
        raise ValueError(f"Duration out of range: {text!r}")
    return timedelta(seconds=seconds)


def clean_conditions(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Only the conditions that are really set, within their limits."""
    raw = raw or {}
    found: Dict[str, Any] = {}

    def number(key: str, high: int, low: int = 1) -> None:
        value = raw.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= low:
            found[key] = min(value, high)

    roles = [r for r in dict.fromkeys(raw.get("required_role_ids") or ()) if r]
    if roles:
        found["required_role_ids"] = roles[:MAX_REQUIRED_ROLES]
        if raw.get("any_role") and len(found["required_role_ids"]) > 1:
            found["any_role"] = True
    for key in ("forbidden_role_id", "bonus_role_id"):
        if raw.get(key):
            found[key] = raw[key]
    if "bonus_role_id" in found:
        number("bonus_chances", MAX_BONUS_CHANCES, low=2)
        found.setdefault("bonus_chances", 2)
    number("messages", MAX_MESSAGES)
    number("counted", MAX_COUNTED)
    number("account_days", MAX_AGE_DAYS)
    number("member_days", MAX_AGE_DAYS)
    number("max_entries", MAX_ENTRIES)
    return found


def unmet(conditions: Dict[str, Any], *, role_ids: Iterable[int],
          account_created: Optional[datetime], joined_at: Optional[datetime],
          messages: int, now: datetime,
          counted: int = 0) -> List[Tuple[str, Dict[str, Any]]]:
    """Every condition a member does not meet, as ``(reason, values)``.

    All of them at once, so nobody has to fix them one refusal at a time.
    """
    have = set(role_ids)
    missing: List[Tuple[str, Dict[str, Any]]] = []

    required = conditions.get("required_role_ids") or []
    if required:
        any_role = conditions.get("any_role")
        ok = (any if any_role else all)(r in have for r in required)
        if not ok:
            missing.append(("any_role" if any_role else "roles", {"roles": list(required)}))
    forbidden = conditions.get("forbidden_role_id")
    if forbidden and forbidden in have:
        missing.append(("forbidden_role", {"roles": [forbidden]}))
    for key, since in (("account_days", account_created), ("member_days", joined_at)):
        days = conditions.get(key)
        if days and (since is None or now - since < timedelta(days=days)):
            missing.append((key, {"days": days}))
    wanted = conditions.get("messages")
    if wanted and messages < wanted:
        missing.append(("messages", {"wanted": wanted, "sent": messages}))
    numbers = conditions.get("counted")
    if numbers and counted < numbers:
        missing.append(("counted", {"wanted": numbers, "counted": counted}))
    return missing


def chances(conditions: Dict[str, Any], role_ids: Iterable[int]) -> int:
    bonus = conditions.get("bonus_role_id")
    if bonus and bonus in set(role_ids):
        return conditions.get("bonus_chances", 2)
    return 1


def draw(entrants: Sequence[Tuple[int, int]], count: int,
         rng: Optional[random.Random] = None) -> List[int]:
    """``count`` different winners among ``(member_id, chances)``."""
    rng = rng or random.SystemRandom()
    pool = [(member, weight) for member, weight in entrants if weight > 0]
    winners: List[int] = []
    while pool and len(winners) < count:
        index = rng.choices(range(len(pool)), weights=[w for _, w in pool])[0]
        winners.append(pool.pop(index)[0])
    return winners
