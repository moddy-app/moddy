"""What happens after the add: which message, which packs, which limits (pure).

Confidential until 2027-01-01. Orchestration:
``services/manage_onboarding_service.py``. Manage module keys and statuses are
the ones of ``migration/CONTRAT.md``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from zoneinfo import ZoneInfo

from core.managemigration.base import DONE, FAILED, KEPT, LATER
from core.managemigration.registry import NOT_TAKEN, ORDER, SET_UP_AGAIN

# --------------------------------------------------------------------------- #
# The arrival message
# --------------------------------------------------------------------------- #

WITH = "with"           # modules were moved
WITHOUT = "without"     # Manage had no module switched on
PARTIAL = "partial"     # Manage had modules, none of them could move
FAILURE = "failed"      # the transfer failed


@dataclass(frozen=True)
class Arrival:
    variant: str
    done: List[str] = field(default_factory=list)
    later: List[str] = field(default_factory=list)
    not_taken: List[str] = field(default_factory=list)
    failed: List[str] = field(default_factory=list)
    kept: List[str] = field(default_factory=list)  # Moddy had a setting: to choose
    set_up: List[str] = field(default_factory=list)  # on Moddy too, but settings not copied


def _ordered(keys: Iterable[str]) -> List[str]:
    rank = {key: index for index, key in enumerate((*ORDER, *NOT_TAKEN))}
    return sorted(set(keys), key=lambda key: (rank.get(key, len(rank)), key))


def _lookup_modules(lookup: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    modules = (lookup or {}).get("modules")
    return modules if isinstance(modules, Mapping) else {}


def enabled_modules(lookup: Optional[Mapping[str, Any]]) -> List[str]:
    """Manage modules that were switched on, according to the lookup."""
    return _ordered(key for key, value in _lookup_modules(lookup).items()
                    if isinstance(value, Mapping) and value.get("enabled"))


def used_modules(lookup: Optional[Mapping[str, Any]]) -> List[str]:
    """Manage modules set up or switched on."""
    return _ordered(key for key, value in _lookup_modules(lookup).items()
                    if isinstance(value, Mapping)
                    and (value.get("enabled") or value.get("configured")))


def plan_arrival(transfer: Mapping[str, Any],
                 lookup: Optional[Mapping[str, Any]] = None) -> Optional[Arrival]:
    """The arrival message of a finished transfer, or None when there is none."""
    state = transfer.get("state")
    if state not in ("done", "failed"):
        return None
    statuses = transfer.get("modules")
    statuses = statuses if isinstance(statuses, Mapping) else {}
    done = _ordered(k for k, v in statuses.items() if v == DONE)
    kept = _ordered(k for k, v in statuses.items() if v == KEPT)
    later = _ordered(k for k, v in statuses.items() if v == LATER and k not in NOT_TAKEN)
    failed = _ordered(k for k, v in statuses.items() if v == FAILED)
    left = [k for k in used_modules(lookup) if k in NOT_TAKEN]
    not_taken = [k for k in left if k not in SET_UP_AGAIN]
    set_up = [k for k in left if k in SET_UP_AGAIN]
    if state == "failed" or (failed and not done and not kept):
        variant = FAILURE
    elif done:
        variant = WITH
    elif kept or later or left or enabled_modules(lookup):
        variant = PARTIAL
    else:
        variant = WITHOUT
    return Arrival(variant, done, later, not_taken, failed, kept, set_up)


# --------------------------------------------------------------------------- #
# Founder badge and Premium month
# --------------------------------------------------------------------------- #

#: Boolean attribute of ``users.attributes`` (same mechanism as the badges).
FOUNDER_ATTRIBUTE = "MANAGE_FOUNDER"
FOUNDER_DEADLINE = datetime(2027, 1, 15, 23, 59, 59, tzinfo=ZoneInfo("Europe/Paris"))


def founder_eligible(transfer: Mapping[str, Any], now: datetime) -> bool:
    """A successful transfer finished in time."""
    return transfer.get("state") == "done" and now <= FOUNDER_DEADLINE


def premium_eligible(lookup: Optional[Mapping[str, Any]]) -> bool:
    """The free month is for servers that had at least one module switched on.
    Only recorded: the bot cannot grant Premium (docs/guides/PREMIUM.md)."""
    return bool(enabled_modules(lookup))


# --------------------------------------------------------------------------- #
# Quick setup
# --------------------------------------------------------------------------- #

#: Server type -> Moddy modules, proposed one by one in this order.
PACKS: Dict[str, Tuple[str, ...]] = {
    "community": ("welcome_channel", "auto_role", "starboard"),
    "gaming": ("welcome_channel", "levels", "economy"),
    "creator": ("social_notifications", "welcome_channel", "levels"),
    "shop": ("tickets", "logs", "voice_transcription"),
    "protection": ("altguard", "logs", "automod_ai"),
}
SERVER_TYPES: Tuple[str, ...] = tuple(PACKS)

#: Modules whose set-up is more than one choice: their own /config screen does it.
CONFIG_ONLY: Tuple[str, ...] = ("social_notifications", "tickets", "altguard")

#: A single proposal (event) is a pack of one, named after its module.
SINGLE = "one-"


def pack_of(pack: str) -> Tuple[str, ...]:
    if pack.startswith(SINGLE):
        module_id = pack[len(SINGLE):]
        known = {m for modules in PACKS.values() for m in modules} | set(PROPOSALS)
        return (module_id,) if module_id in known else ()
    return PACKS.get(pack, ())


def next_step(pack: str, start: int, taken: Iterable[str]) -> Optional[int]:
    """Index of the first module of ``pack`` from ``start`` not in ``taken``
    (already set up, or not available here)."""
    taken = set(taken)
    modules = pack_of(pack)
    for index in range(max(0, start), len(modules)):
        if modules[index] not in taken:
            return index
    return None


# --------------------------------------------------------------------------- #
# Recap (7 and 30 days after the transfer)
# --------------------------------------------------------------------------- #

RECAP_DAYS: Tuple[int, ...] = (7, 30)
#: Recap line -> (metric of stats/registry.py, dimension filter).
RECAP_METRICS: Dict[str, Tuple[str, Dict[str, str]]] = {
    "welcomed": ("module.action", {"module": "welcome_channel", "action": "sent"}),
    "sanctions": ("case.created", {}),
    "tickets": ("ticket.opened", {}),
}
#: A recap this late says nothing any more (bot down, flag off): dropped.
RECAP_LATE = timedelta(days=5)


def recap_due(transferred_at: datetime, days: int, now: datetime) -> Optional[bool]:
    """True: send it. False: too late, skip it. None: not yet."""
    due = transferred_at + timedelta(days=days)
    if now < due:
        return None
    return now - due <= RECAP_LATE


def total(rows: Iterable[Mapping[str, Any]], dims: Mapping[str, str]) -> int:
    return sum(int(row.get("value") or 0) for row in rows
               if all(str((row.get("dims") or {}).get(k)) == v for k, v in dims.items()))


# --------------------------------------------------------------------------- #
# Proposals after an event
# --------------------------------------------------------------------------- #

#: Modules an event can suggest. Bump Reminder is not here:
#: services/bump_suggestion_service.py already offers it when a directory joins.
PROPOSALS: Tuple[str, ...] = ("altguard", "voice_transcription", "translate_button",
                              "welcome_channel")

PROPOSAL_INTERVAL = timedelta(days=7)
REFUSALS_BEFORE_SILENCE = 2
SILENCE = timedelta(days=30)

# Event thresholds (counted in memory: a restart only delays a proposal).
RECENT_ACCOUNT = timedelta(days=7)
RAID_WINDOW = 10 * 60          # seconds
RAID_JOINS = 5                 # recent accounts in the window
VOICE_WINDOW = 24 * 3600
VOICE_MESSAGES = 5
LANGUAGE_WINDOW = 24 * 3600
LANGUAGE_MESSAGES = 5          # per language, two languages needed


def can_propose(last_at: Optional[datetime], silenced_until: Optional[datetime],
                proposed: Iterable[str], module_id: str, now: datetime) -> bool:
    if module_id in set(proposed):
        return False
    if silenced_until is not None and now < silenced_until:
        return False
    return last_at is None or now - last_at >= PROPOSAL_INTERVAL


def after_refusal(refusals: int, now: datetime) -> Tuple[int, Optional[datetime]]:
    """``(refusals kept, silent until)`` after one more "no"."""
    refusals += 1
    if refusals >= REFUSALS_BEFORE_SILENCE:
        return 0, now + SILENCE
    return refusals, None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
