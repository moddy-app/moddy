"""Every way to earn something, declared once (pure: no Discord, no database).

A module that rewards activity (Levels, Economy) reads this
registry: its config, its validation and its ``/config`` screen all follow.
**Adding a source** is one :class:`Source` here, its texts under
``activity.sources.<key>`` in the 5 locales, and one ``bot.activity_rewards.emit(...)``
where the thing happens. The reward modules do not change.

Each module stores, per source, how much it gives and its guards::

    {"message": {"min": 10, "max": 20, "cooldown": 60}, "bump": {"amount": 100}}

A source that gives 0 is off.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

MAX_AMOUNT = 10_000


@dataclass(frozen=True)
class Setting:
    """One guard of a source, as an integer the server may change."""

    key: str
    default: int
    minimum: int
    maximum: int


@dataclass(frozen=True)
class Source:
    key: str
    #: A random amount between ``min`` and ``max`` instead of a fixed ``amount``.
    ranged: bool = False
    #: Moddy module this source comes from; offered only while it is active.
    module: Optional[str] = None
    guards: Tuple[Setting, ...] = ()
    #: Rewarded once per event reference (``ActivityEvent.ref``), for good.
    #: With a ``renew_days`` guard, once per that many days.
    claimed: bool = False
    #: Writing or talking: proof that the member is active (inactivity decay).
    proves_presence: bool = False

    @property
    def amounts(self) -> Tuple[str, ...]:
        return ("min", "max") if self.ranged else ("amount",)

    @property
    def fields(self) -> Tuple[str, ...]:
        return self.amounts + tuple(g.key for g in self.guards)


_ALL = (
    Source("message", ranged=True, proves_presence=True,
           guards=(Setting("cooldown", 60, 0, 3600),)),
    # Amounts are per minute spent talking.
    Source("voice", ranged=True, proves_presence=True),
    Source("reaction", guards=(Setting("cooldown", 60, 5, 86_400),)),
    Source("invite", claimed=True,
           guards=(Setting("stay_days", 3, 1, 60), Setting("account_days", 7, 0, 365))),
    Source("boost", claimed=True, guards=(Setting("renew_days", 30, 1, 365),)),
    Source("bump", module="bump_reminder"),
    Source("starboard", module="starboard", claimed=True),
    # One right number in the counting channel.
    Source("counting", module="counting", guards=(Setting("cooldown", 0, 0, 3600),)),
)

SOURCES: Dict[str, Source] = {source.key: source for source in _ALL}


def _int(value: Any, default: int, low: int, high: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def normalize(raw: Any, defaults: Mapping[str, Mapping[str, int]]) -> Dict[str, Dict[str, int]]:
    """The complete settings of every source, whatever is stored.

    ``defaults`` is what the module gives out of the box, per source; a source
    it does not name gives nothing until the server decides otherwise.
    """
    raw = raw if isinstance(raw, dict) else {}
    result: Dict[str, Dict[str, int]] = {}
    for key, source in SOURCES.items():
        stored = raw.get(key) if isinstance(raw.get(key), dict) else {}
        base = defaults.get(key, {})
        entry = {name: _int(stored.get(name), base.get(name, 0), 0, MAX_AMOUNT)
                 for name in source.amounts}
        if source.ranged and entry["max"] < entry["min"]:
            entry["max"] = entry["min"]
        for guard in source.guards:
            entry[guard.key] = _int(stored.get(guard.key), guard.default,
                                    guard.minimum, guard.maximum)
        result[key] = entry
    return result


@dataclass(frozen=True)
class SettingProblem:
    source: str
    field: str
    minimum: int
    maximum: int


def find_problem(raw: Any) -> Optional[SettingProblem]:
    """The first setting a config may not hold (out of range, not a number,
    a maximum under its minimum), or None. Missing settings are fine."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return SettingProblem("", "", 0, 0)
    for key, entry in raw.items():
        source = SOURCES.get(key)
        if source is None:
            continue  # a source of a newer version: kept out, never fatal
        if not isinstance(entry, dict):
            return SettingProblem(key, source.fields[0], 0, MAX_AMOUNT)
        bounds = {name: (0, MAX_AMOUNT) for name in source.amounts}
        bounds.update({g.key: (g.minimum, g.maximum) for g in source.guards})
        for name, (low, high) in bounds.items():
            value = entry.get(name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                return SettingProblem(key, name, low, high)
        if source.ranged and (entry.get("max") or 0) < (entry.get("min") or 0):
            return SettingProblem(key, "max", entry["min"], MAX_AMOUNT)
    return None


def is_on(source: str, settings: Mapping[str, int]) -> bool:
    """Whether these settings give anything at all."""
    return any(settings.get(name, 0) > 0 for name in SOURCES[source].amounts)


def roll(source: str, settings: Mapping[str, int], units: int = 1) -> int:
    """What one event gives: drawn per unit (a voice event is several minutes)."""
    if not SOURCES[source].ranged:
        return settings.get("amount", 0) * units
    low, high = settings.get("min", 0), settings.get("max", 0)
    return sum(random.randint(low, max(low, high)) for _ in range(units))
