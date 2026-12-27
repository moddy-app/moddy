"""The rules of a temporary channel, as pure functions.

Permission overwrites are described as plain :class:`Overwrite` records; the
service turns them into ``discord.PermissionOverwrite``. Keeping the *what* here
is what lets a test assert that a locked channel really denies Connect to
everyone and still lets its owner in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import FrozenSet, Iterable, List, Optional, Sequence

from core.tempvoice.config import MAX_USER_LIMIT

#: What the bot needs on a channel it manages, whatever the server locks.
BOT_PERMISSIONS = frozenset({
    "view_channel", "connect", "manage_channels", "move_members",
    "send_messages", "read_message_history", "use_external_emojis",
})
OWNER_PERMISSIONS = frozenset({"view_channel", "connect"})
ACCESS_PERMISSIONS = frozenset({"view_channel", "connect"})

#: Panel "Settings": member features an owner can switch off for @everyone.
FEATURES = {
    "camera": "stream",
    "activities": "use_embedded_activities",
    "soundboard": "use_soundboard",
}

# Access kinds stored per (channel, member).
ALLOW = "allow"      # may join even when locked
DENY = "deny"        # blocked: cannot see or join
TEMP = "temp"        # let in from the waiting room, until they leave
KINDS = (ALLOW, DENY, TEMP)

# What a waiting room does to the people in it: silence.
WAITING_ROOM_DENIED = frozenset({
    "speak", "stream", "use_embedded_activities", "use_soundboard", "send_messages",
})


@dataclass(frozen=True)
class Overwrite:
    """One permission overwrite: a role or a member, what it allows and denies."""

    kind: str                         # "role" | "member"
    target_id: int
    allow: FrozenSet[str] = field(default_factory=frozenset)
    deny: FrozenSet[str] = field(default_factory=frozenset)


def channel_overwrites(*, everyone_id: int, bot_id: int, owner_id: int,
                       locked: bool, hidden: bool,
                       disabled_features: Iterable[str] = (),
                       allowed: Iterable[int] = (), blocked: Iterable[int] = (),
                       temporary: Iterable[int] = (),
                       moderator_role_ids: Iterable[int] = ()) -> List[Overwrite]:
    """The complete overwrite set of a temporary channel.

    Later entries never contradict earlier ones for the same target: a member
    who is both allowed and blocked is blocked (a block always wins).
    """
    everyone_deny = set()
    if locked:
        everyone_deny.add("connect")
    if hidden:
        everyone_deny.add("view_channel")
    for feature in disabled_features:
        permission = FEATURES.get(feature)
        if permission:
            everyone_deny.add(permission)

    out: List[Overwrite] = [
        Overwrite("role", everyone_id, deny=frozenset(everyone_deny)),
        Overwrite("member", bot_id, allow=BOT_PERMISSIONS),
        *moderator_overwrites(moderator_role_ids, everyone_id=everyone_id),
    ]
    # The owner and the bot can never be shut out of their own channel.
    blocked_set = {int(b) for b in blocked} - {owner_id, bot_id}
    out.append(Overwrite("member", owner_id, allow=OWNER_PERMISSIONS))
    for uid in dict.fromkeys(int(u) for u in [*allowed, *temporary]):
        if uid in blocked_set or uid in (owner_id, bot_id):
            continue
        out.append(Overwrite("member", uid, allow=ACCESS_PERMISSIONS))
    for uid in dict.fromkeys(blocked_set):
        if uid in (owner_id, bot_id):
            continue
        out.append(Overwrite("member", uid, deny=ACCESS_PERMISSIONS))
    return out


def moderator_overwrites(role_ids: Iterable[int], *, everyone_id: int) -> List[Overwrite]:
    """The moderator roles see and join every channel, locked or hidden.

    ``@everyone`` is never one of them: it would open every private channel.
    """
    return [Overwrite("role", rid, allow=ACCESS_PERMISSIONS)
            for rid in dict.fromkeys(int(r) for r in role_ids) if rid != everyone_id]


def waiting_room_overwrites(*, everyone_id: int, bot_id: int,
                            blocked: Iterable[int] = ()) -> List[Overwrite]:
    """The waiting room: anyone may come in and wait, nobody may talk or share."""
    out = [
        Overwrite("role", everyone_id,
                  allow=frozenset({"view_channel", "connect"}),
                  deny=WAITING_ROOM_DENIED),
        Overwrite("member", bot_id, allow=BOT_PERMISSIONS),
    ]
    for uid in dict.fromkeys(int(b) for b in blocked):
        if uid != bot_id:
            out.append(Overwrite("member", uid, deny=ACCESS_PERMISSIONS))
    return out


# --------------------------------------------------------------------------- #
# Limits
# --------------------------------------------------------------------------- #


def parse_limit(text: str, max_limit: int) -> int:
    """A member limit typed by an owner: ``0`` (or empty) = unlimited.

    Raises ``ValueError("not_a_number" | "too_high" | "too_low")``; the argument
    is an i18n key suffix, never user text.
    """
    cleaned = str(text or "").strip().lower()
    if cleaned in ("", "0", "unlimited", "illimité", "illimite", "∞"):
        return 0
    if not cleaned.lstrip("-").isdigit():
        raise ValueError("not_a_number")
    value = int(cleaned)
    if value < 0:
        raise ValueError("too_low")
    if value == 1:
        raise ValueError("too_low")   # a channel for one is never useful
    if value > min(max_limit, MAX_USER_LIMIT):
        raise ValueError("too_high")
    return value


# --------------------------------------------------------------------------- #
# Who may do what
# --------------------------------------------------------------------------- #


def can_manage(*, user_id: int, owner_id: int, role_ids: Iterable[int],
               manager_role_ids: Iterable[int], manage_guild: bool) -> bool:
    """Whether someone may use a channel's panel: its owner, a server manager
    (Manage Server), or a holder of one of the configured moderator roles."""
    if user_id == owner_id or manage_guild:
        return True
    return bool(set(role_ids) & set(manager_role_ids))


def can_claim(*, owner_id: int, claimer_id: int, present_ids: Iterable[int],
              owner_left: str) -> bool:
    """Whether ``claimer_id`` may take the channel over.

    Only when the server allows it (``owner_left == "claim"``), the owner is not
    in the channel, and the claimer is.
    """
    if owner_left != "claim":
        return False
    present = {int(p) for p in present_ids}
    return claimer_id != owner_id and owner_id not in present and claimer_id in present


def next_owner(present_ids: Sequence[int], *, exclude: Iterable[int] = ()) -> Optional[int]:
    """Who inherits an abandoned channel: the first person still in it."""
    excluded = {int(e) for e in exclude}
    for uid in present_ids:
        if int(uid) not in excluded:
            return int(uid)
    return None


# --------------------------------------------------------------------------- #
# Deletion
# --------------------------------------------------------------------------- #


def deletion_due(empty_since: Optional[float], delay: int, now: float) -> bool:
    """Whether an empty channel has been empty long enough to delete.

    ``empty_since`` is when it became empty (epoch seconds), ``None`` while it
    has people in it.
    """
    if empty_since is None:
        return False
    return now - empty_since >= max(0, delay)

