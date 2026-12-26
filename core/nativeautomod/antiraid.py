"""
Anti-raid rules of the Discord AutoMod module — pure (no Discord, no database).

Three detections read the recent joins of a server:

- ``mass_join``      — many arrivals in a short time;
- ``young_accounts`` — several freshly created accounts in a short time;
- ``suspicious``     — several arrivals sharing an avatar or a name.

Each one has its own threshold, time window and action. The actions are
``alert`` (a card in the alert channel), ``kick`` (the accounts that tripped
the detection) and ``lockdown`` (invites paused, channels locked). The Discord
side lives in ``services/antiraid_service.py``.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

MASS_JOIN = "mass_join"
YOUNG_ACCOUNTS = "young_accounts"
SUSPICIOUS = "suspicious"
DETECTIONS = (MASS_JOIN, YOUNG_ACCOUNTS, SUSPICIOUS)

ALERT = "alert"
KICK = "kick"
LOCKDOWN = "lockdown"
ACTIONS = (ALERT, KICK, LOCKDOWN)

#: detection -> (default joins, default seconds, default action, fewest joins).
_DEFAULTS = {
    MASS_JOIN: (10, 10, LOCKDOWN, 3),
    YOUNG_ACCOUNTS: (5, 60, KICK, 1),
    SUSPICIOUS: (5, 60, ALERT, 2),
}

MAX_JOINS = 100
MIN_SECONDS = 5
MAX_SECONDS = 600
DEFAULT_AGE_DAYS = 7
MAX_AGE_DAYS = 365

#: Lockdown lengths offered, in minutes. 0 = until somebody lifts it.
DURATION_CHOICES = (10, 30, 60, 360, 1440, 0)
DEFAULT_DURATION = 30
MAX_DURATION = 1440
#: Discord pauses invites for a day at most.
MAX_INVITE_PAUSE_MINUTES = 1440

#: Names shorter than this (letters only) never count as "the same name".
MIN_STEM = 4


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def default_detection(detection: str) -> Dict[str, Any]:
    joins, seconds, action, _ = _DEFAULTS[detection]
    out = {"enabled": False, "joins": joins, "seconds": seconds, "action": action}
    if detection == YOUNG_ACCOUNTS:
        out["max_age_days"] = DEFAULT_AGE_DAYS
    return out


def min_joins(detection: str) -> int:
    return _DEFAULTS[detection][3]


def default_config() -> Dict[str, Any]:
    return normalize(None)


def normalize(raw: Any) -> Dict[str, Any]:
    """A complete, bounded anti-raid block from whatever is stored."""
    raw = raw if isinstance(raw, Mapping) else {}
    out: Dict[str, Any] = {}
    for detection in DETECTIONS:
        stored = raw.get(detection)
        stored = stored if isinstance(stored, Mapping) else {}
        default = default_detection(detection)
        entry = {
            "enabled": bool(stored.get("enabled", False)),
            "joins": _int(stored.get("joins"), default["joins"],
                          min_joins(detection), MAX_JOINS),
            "seconds": _int(stored.get("seconds"), default["seconds"],
                            MIN_SECONDS, MAX_SECONDS),
            "action": (stored.get("action") if stored.get("action") in ACTIONS
                       else default["action"]),
        }
        if detection == YOUNG_ACCOUNTS:
            entry["max_age_days"] = _int(
                stored.get("max_age_days"), DEFAULT_AGE_DAYS, 1, MAX_AGE_DAYS)
        out[detection] = entry

    lockdown = raw.get("lockdown")
    lockdown = lockdown if isinstance(lockdown, Mapping) else {}
    out["lockdown"] = {
        "minutes": _int(lockdown.get("minutes"), DEFAULT_DURATION, 0, MAX_DURATION),
        "pause_invites": bool(lockdown.get("pause_invites", True)),
        "lock_channels": bool(lockdown.get("lock_channels", True)),
        "kick_new_joins": bool(lockdown.get("kick_new_joins", False)),
    }
    role = raw.get("ping_role_id")
    out["ping_role_id"] = int(role) if str(role or "").isdigit() else None
    return out


def any_enabled(config: Mapping[str, Any]) -> bool:
    return any(config[d]["enabled"] for d in DETECTIONS)


def longest_window(config: Mapping[str, Any]) -> int:
    return max((config[d]["seconds"] for d in DETECTIONS if config[d]["enabled"]), default=0)


# --------------------------------------------------------------------------- #
# Detection
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Join:
    user_id: int
    at: float                       # seconds, any monotonic clock
    age_days: float                 # age of the account
    avatar: Optional[str] = None    # custom avatar hash, None for a default one
    name: str = ""


@dataclass
class Hit:
    detection: str
    action: str
    #: Accounts that tripped it, oldest first (the newest join is among them).
    members: List[int] = field(default_factory=list)
    seconds: int = 0


def name_stem(name: str) -> str:
    """``raider_042`` and ``Raider777`` both read ``raider``. Empty when too short."""
    plain = unicodedata.normalize("NFKD", name or "").casefold()
    stem = "".join(c for c in plain if c.isalpha())
    return stem if len(stem) >= MIN_STEM else ""


def evaluate(joins: Sequence[Join], newest: Join, config: Mapping[str, Any]) -> List[Hit]:
    """The detections ``newest`` trips, given the recent ``joins`` (it included)."""
    hits: List[Hit] = []
    for detection in DETECTIONS:
        rule = config[detection]
        if not rule["enabled"]:
            continue
        recent = [j for j in joins if 0 <= newest.at - j.at <= rule["seconds"]]
        members: List[Join] = []
        if detection == MASS_JOIN:
            members = recent
        elif detection == YOUNG_ACCOUNTS:
            limit = rule["max_age_days"]
            if newest.age_days < limit:
                members = [j for j in recent if j.age_days < limit]
        else:
            same_avatar = ([j for j in recent if j.avatar == newest.avatar]
                           if newest.avatar else [])
            stem = name_stem(newest.name)
            same_name = [j for j in recent if stem and name_stem(j.name) == stem]
            members = max(same_avatar, same_name, key=len)
        if len(members) >= rule["joins"]:
            hits.append(Hit(detection, rule["action"],
                            [j.user_id for j in members], rule["seconds"]))
    return hits
