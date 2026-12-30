"""``/lock`` and ``/unlock`` — the pure rules.

No Discord, no database, no I/O. Roles, permissions and overwrites are read
through the attributes discord.py gives them, so every rule is testable with
plain objects. The Discord calls live in ``services/channel_lock_service.py``.

What a lock does, in one sentence: it denies the *write* permissions to
@everyone, keeps them for Moddy and for the staff roles, and writes down what
every touched overwrite said before, so ``/unlock`` can put exactly that back.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Dict, Iterable, List, Optional

#: Permissions a lock takes away from @everyone (and gives back to the staff).
#: ``send_messages`` is the point; the others close the side doors (threads).
LOCK_PERMISSIONS = (
    "send_messages",
    "send_messages_in_threads",
    "create_public_threads",
    "create_private_threads",
)

#: A role holding any of these keeps writing in a locked channel. Administrators
#: bypass every overwrite on their own, so they need nothing.
STAFF_PERMISSIONS = (
    "manage_channels",
    "manage_messages",
    "manage_guild",
    "manage_roles",
    "moderate_members",
    "kick_members",
    "ban_members",
)

#: Discord allows 100 overwrites per channel; a server with more moderation
#: roles than this keeps the highest ones writing and the report says so.
MAX_STAFF_ROLES = 25

MIN_DURATION = timedelta(minutes=1)
MAX_DURATION = timedelta(days=30)

#: Give up restoring after this many failed automatic attempts (a permission
#: Moddy lost, a channel it can no longer see): retrying forever helps nobody.
MAX_UNLOCK_ATTEMPTS = 5

_DURATION_RE = re.compile(r"(\d+)\s*([smhdw])", re.IGNORECASE)
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}

SNAPSHOT_VERSION = 1


def parse_duration(text: Optional[str]) -> Optional[timedelta]:
    """``"30m"``, ``"2h"``, ``"1d12h"``, ``"1w"`` -> a timedelta. Blank -> ``None``.

    A bare number means minutes. Raises ``ValueError`` for anything else, and
    for a duration outside 1 minute .. 30 days.
    """
    raw = (text or "").strip().lower()
    if not raw:
        return None
    if raw.isdigit():
        raw += "m"
    matches = list(_DURATION_RE.finditer(raw))
    # The whole text must be made of duration pieces (spaces allowed).
    if not matches or _DURATION_RE.sub("", raw).strip():
        raise ValueError(f"Invalid duration: {text!r}")
    seconds = sum(int(m.group(1)) * _UNIT_SECONDS[m.group(2)] for m in matches)
    # Compared as a number: a timedelta overflows long before a typed one does.
    if not MIN_DURATION.total_seconds() <= seconds <= MAX_DURATION.total_seconds():
        raise ValueError(f"Duration out of range: {text!r}")
    return timedelta(seconds=seconds)


def lockable_keys(held: Iterable[str]) -> List[str]:
    """The lock permissions Moddy may touch: Discord only lets a bot allow or
    deny a permission it holds itself (docs: Edit Channel Permissions)."""
    mine = set(held)
    return [key for key in LOCK_PERMISSIONS if key in mine]


def staff_role_ids(roles: Iterable[Any], *, limit: int = MAX_STAFF_ROLES) -> List[int]:
    """Ids of the roles that keep writing: a moderation permission, no Administrator.

    ``roles`` are guild roles (anything with ``id``, ``permissions``,
    ``is_default()`` and optionally ``position``). Highest roles first, so the
    cap drops the least senior ones.
    """
    chosen = []
    for role in roles:
        is_default = getattr(role, "is_default", None)
        if callable(is_default) and is_default():
            continue
        perms = getattr(role, "permissions", None)
        if perms is None or getattr(perms, "administrator", False):
            continue
        if any(getattr(perms, key, False) for key in STAFF_PERMISSIONS):
            chosen.append(role)
    chosen.sort(key=lambda r: getattr(r, "position", 0), reverse=True)
    return [r.id for r in chosen[:limit]]


def count_staff_roles(roles: Iterable[Any]) -> int:
    """How many roles qualify, before the cap (for the report)."""
    return len(staff_role_ids(roles, limit=10**6))


@dataclass
class SnapshotTarget:
    """One overwrite the lock touched, with what it said on ``keys`` before."""

    kind: str                     # "role" | "member"
    id: int
    #: key -> True (allowed) / False (denied) / None (not set), as before the lock.
    values: Dict[str, Optional[bool]] = field(default_factory=dict)


def overwrite_values(overwrite: Any, keys: Iterable[str]) -> Dict[str, Optional[bool]]:
    """What a ``PermissionOverwrite`` says on ``keys`` (tri-state)."""
    out: Dict[str, Optional[bool]] = {}
    for key in keys:
        value = getattr(overwrite, key, None)
        out[key] = value if value in (True, False) else None
    return out


def dump_snapshot(targets: Iterable[SnapshotTarget]) -> Dict[str, Any]:
    """The JSON stored with the lock."""
    return {
        "version": SNAPSHOT_VERSION,
        "targets": [
            {"type": t.kind, "id": int(t.id), "values": dict(t.values)}
            for t in targets
        ],
    }


def load_snapshot(data: Any) -> List[SnapshotTarget]:
    """Read a stored snapshot back. Anything malformed is dropped, never raised:
    a damaged row must still let ``/unlock`` restore what it can."""
    targets: List[SnapshotTarget] = []
    entries = data.get("targets") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return targets
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("type")
        try:
            target_id = int(entry.get("id"))
        except (TypeError, ValueError):
            continue
        values = entry.get("values")
        if kind not in ("role", "member") or not isinstance(values, dict):
            continue
        clean = {
            str(k): (v if v in (True, False) else None)
            for k, v in values.items()
            if str(k) in LOCK_PERMISSIONS
        }
        if clean:
            targets.append(SnapshotTarget(kind=kind, id=target_id, values=clean))
    return targets


def already_closed(everyone_values: Dict[str, Optional[bool]]) -> bool:
    """@everyone already cannot write here (a lock set by hand, or a read-only
    channel): there is nothing for ``/lock`` to do."""
    return everyone_values.get("send_messages") is False


def lock_values(kind: str, keys: Iterable[str]) -> Dict[str, bool]:
    """What the lock writes: deny for @everyone, allow for staff and Moddy."""
    allow = kind != "everyone"
    return {key: allow for key in keys}
