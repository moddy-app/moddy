"""What every converter shares: the view of the server, the report, the result.

A converter turns one part of a Manage export into what Moddy stores. It is
**pure**: it reads the exported data and a :class:`GuildView`, and returns a
:class:`Conversion`. Writing is the job of the appliers
(``services/manage_migration_appliers.py``), so a conversion can be shown
without changing anything (dry run) and tested without Discord or a database.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Tuple

EXPORT_VERSION = 1

# Outcome of one Manage module (the contract's `modules` values).
PENDING = "pending"
DONE = "done"
FAILED = "failed"
LATER = "later"        # Moddy has no converter, or its module does not exist yet
KEPT = "kept"          # already set up in Moddy, the admin has to choose
SKIPPED = "skipped"    # nothing to move
STATUSES = (PENDING, DONE, FAILED, LATER, KEPT, SKIPPED)


class ConversionError(Exception):
    """This part cannot be converted. ``code`` is an i18n key of the report."""

    def __init__(self, code: str, **params: Any):
        super().__init__(code)
        self.code = code
        self.params = params


# --------------------------------------------------------------------------- #
# Values: the only place where Manage's ids and dates become Moddy's
# --------------------------------------------------------------------------- #

def snowflake(value: Any) -> Optional[int]:
    """A Discord id exported as text, or None when it is not one."""
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    if not (text.isascii() and text.isdigit() and 15 <= len(text) <= 20):
        return None
    number = int(text)
    return number if number < 1 << 63 else None


def snowflakes(values: Any) -> List[int]:
    """The valid ids of a list, in order, without duplicates."""
    if not isinstance(values, (list, tuple)):
        return []
    return list(dict.fromkeys(i for i in map(snowflake, values) if i is not None))


def moment(value: Any) -> Optional[datetime]:
    """Milliseconds (or an ISO date) -> an aware UTC datetime."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str) and not value.strip().lstrip("-").isdigit():
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        number = float(value)
        return datetime.fromtimestamp(number / 1000, tz=timezone.utc) if number > 0 else None
    except (ValueError, OverflowError, OSError):
        return None


def integer(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        number = default
    return max(low, min(high, number))


def text(value: Any, limit: int, default: str = "") -> str:
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else default


# --------------------------------------------------------------------------- #
# The server, as a converter may look at it
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class GuildView:
    """What exists on the server right now. Built from ``discord.Guild`` by the
    service, by hand in tests."""

    guild_id: int
    name: str = ""
    #: channel id -> type name: text, news, voice, category, forum, stage, thread
    channels: Mapping[int, str] = field(default_factory=dict)
    roles: FrozenSet[int] = frozenset()
    #: Roles Moddy can give: below its own top role, not managed.
    assignable_roles: FrozenSet[int] = frozenset()
    #: Threads are not all cached: an unknown one is not "deleted".
    premium: bool = False
    locale: str = "fr"
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    #: What Moddy already stores for this server: ``guilds.data.modules``.
    modules: Mapping[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #

@dataclass
class ModuleReport:
    """What moved and what did not, for one Manage module. Stored as JSON and
    drawn in the server's language: codes and numbers here, never sentences.

    ``moved``: ``{"members": 120}``. ``missing``: ``[{"code": "channel_deleted",
    "params": {"id": "123"}}]``; every code is a key under
    ``manage_migration.report.codes`` in the locales.
    """

    moved: Dict[str, int] = field(default_factory=dict)
    missing: List[Dict[str, Any]] = field(default_factory=list)

    def count(self, what: str, number: int = 1) -> None:
        if number:
            self.moved[what] = self.moved.get(what, 0) + number

    def miss(self, code: str, **params: Any) -> None:
        entry = {"code": code, "params": params}
        if entry not in self.missing:
            self.missing.append(entry)

    def to_dict(self) -> Dict[str, Any]:
        return {"moved": dict(self.moved), "missing": list(self.missing)}


@dataclass
class Conversion:
    """The result of one converter.

    ``config``: the new stored config of the Moddy module (None = no config).
    ``rows``: everything that goes to tables, by name, read by the applier.
    """

    report: ModuleReport = field(default_factory=ModuleReport)
    config: Optional[Dict[str, Any]] = None
    rows: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    #: True when Manage had the module switched off: the Moddy module is
    #: written ``state = "paused"``, never active.
    paused: bool = False


Convert = Callable[[Mapping[str, Any], GuildView, ModuleReport], Conversion]


@dataclass(frozen=True)
class Converter:
    """One Manage module.

    ``moddy_module``: the Moddy module id receiving it, None when it is not a
    module (sanctions). A converter whose module is not registered in this
    version of Moddy reports ``later`` and runs by itself once it is there.
    ``merges``: several Manage modules feed the same Moddy module (autorole +
    tagrole): ``view.modules[moddy_module]`` then already holds what an earlier
    one of the *same transfer* wrote, and ``convert`` completes it.
    """

    key: str
    moddy_module: Optional[str]
    convert: Convert
    merges: Tuple[str, ...] = ()
    #: ``available(manager) -> bool`` replaces the "module is registered" test,
    #: for a feature added later to a module that already exists (modmail).
    available: Optional[Callable] = None


def usable_channel(view: GuildView, value: Any, report: ModuleReport,
                   *types: str) -> Optional[int]:
    """The channel when it still exists (and has one of ``types``), else None
    and a line in the report. Nothing set = None, silently."""
    channel_id = snowflake(value)
    if channel_id is None:
        return None
    kind = view.channels.get(channel_id)
    if kind is None:
        report.miss("channel_deleted", id=str(channel_id))
        return None
    if types and kind not in types:
        report.miss("channel_type", id=str(channel_id))
        return None
    return channel_id


def usable_role(view: GuildView, value: Any, report: ModuleReport,
                *, assign: bool = False) -> Optional[int]:
    """The role when it still exists. ``assign``: Moddy has to give it; a role
    above Moddy is kept (the admin only has to move it) but reported."""
    role_id = snowflake(value)
    if role_id is None:
        return None
    if role_id not in view.roles:
        report.miss("role_deleted", id=str(role_id))
        return None
    if assign and role_id not in view.assignable_roles:
        report.miss("role_too_high", id=str(role_id))
    return role_id
