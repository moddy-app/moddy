"""Light relations with members (PLAN §3.5, §3.4 "Relations").

The code says who the requester is **to the shade** — a newcomer on the
server, someone it knows, a staff member — from facts it already has:
``joined_at`` (member cache), Discord permissions, and the member's memory
notes recalled this turn (P2-06: a ``relation`` note, or several notes about
them). The sheet's ``relations`` settings say how to treat each kind.

The line is added to the context (layer 5) **only when the sheet sets a
non-default treatment for that kind**: a default sheet pays no token.
Never a judgement about the member: the kinds are neutral facts.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

#: A member who joined less than this ago is a newcomer.
NEWCOMER_DAYS = 7
#: Permissions that make someone "staff" for the tone (not for any right).
STAFF_PERMS = ("manage_guild", "moderate_members", "kick_members", "ban_members")


def is_staff(member) -> bool:
    perms = getattr(member, "guild_permissions", None)
    if perms is None:
        return False
    return any(bool(getattr(perms, p, False)) for p in STAFF_PERMS) or bool(
        getattr(perms, "administrator", False))


def is_newcomer(member, *, now: Optional[datetime] = None) -> bool:
    joined = getattr(member, "joined_at", None)
    if not isinstance(joined, datetime):
        return False
    now = now or datetime.now(timezone.utc)
    if joined.tzinfo is None:
        joined = joined.replace(tzinfo=timezone.utc)
    return now - joined < timedelta(days=NEWCOMER_DAYS)


def is_known(memory_chunks: Sequence, requester_id: int) -> bool:
    """A ``relation`` note, or at least two notes, about the requester were recalled."""
    mine = [c for c in memory_chunks or ()
            if getattr(c, "source", None) == "memory" and getattr(c, "author_id", None) == requester_id]
    return len(mine) >= 2 or any("(relation)" in (c.text or "") for c in mine)


def kind(member, memory_chunks: Sequence, requester_id: int, *,
         now: Optional[datetime] = None) -> Optional[str]:
    """``staff`` | ``known`` | ``newcomer`` | None (staff first, then known, then new)."""
    if member is not None and is_staff(member):
        return "staff"
    if is_known(memory_chunks, requester_id):
        return "known"
    if member is not None and is_newcomer(member, now=now):
        return "newcomer"
    return None


_SETTING = {"staff": ("staff", "same"), "known": ("regulars", "equal"),
            "newcomer": ("newcomers", "neutral")}
_TEXT = {"staff": "{name} is a staff member of this server.",
         "known": "{name} is someone you know (see the memory notes).",
         "newcomer": "{name} joined this server recently."}


def note(sheet, relation: Optional[str], name: str) -> Optional[str]:
    """The context line for ``relation``, only if the sheet treats that kind specially."""
    if relation not in _SETTING:
        return None
    field, default = _SETTING[relation]
    if getattr(sheet.relations, field) == default:
        return None
    return "Relation: " + _TEXT[relation].format(name=name)
