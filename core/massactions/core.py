"""Rules of the mass actions: kinds, targets, pasted lists, pace (pure)."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Tuple

ADD_ROLE, REMOVE_ROLE, UNBAN_ALL, BAN, KICK = (
    "add_role", "remove_role", "unban_all", "ban", "kick")
KINDS = (ADD_ROLE, REMOVE_ROLE, UNBAN_ALL, BAN, KICK)
ROLE_KINDS = (ADD_ROLE, REMOVE_ROLE)
#: The kinds that only work on a list: never "everyone" (a stolen moderator
#: account must not be able to empty a server in one command).
LIST_KINDS = (BAN, KICK)

LIST, EVERYONE, HUMANS, BOTS, WITH_ROLE, WITHOUT_ROLE = (
    "mass_list", "mass_everyone", "mass_humans", "mass_bots", "mass_with_role",
    "mass_without_role")
TARGETS = (LIST, EVERYONE, HUMANS, BOTS, WITH_ROLE, WITHOUT_ROLE)
FILTERED_TARGETS = (WITH_ROLE, WITHOUT_ROLE)

#: Discord permission each kind needs (asked from the member AND from Moddy).
PERMISSION = {ADD_ROLE: "manage_roles", REMOVE_ROLE: "manage_roles",
              UNBAN_ALL: "ban_members", BAN: "ban_members", KICK: "kick_members"}

#: Kinds whose permission is enough. The others are for the server owner only.
DELEGATED_KINDS = ROLE_KINDS

#: A role with one of these is given to many people by the server owner only.
SENSITIVE = ("administrator", "manage_guild", "manage_roles", "manage_channels",
             "manage_webhooks", "manage_messages", "ban_members", "kick_members",
             "moderate_members", "mention_everyone")


def is_sensitive(role) -> bool:
    return role is not None and any(getattr(role.permissions, key, False) for key in SENSITIVE)


#: Discord's bulk-ban endpoint takes 200 users per call.
BULK_BAN = 200

#: Members named in the result when they failed (the count is always exact).
FAILED_SHOWN = 10

#: Requests per second for ALL the mass actions together: a fifth of Discord's
#: global limit (50/s), so the rest of the bot always has room. The limit of
#: each route, much lower, is followed by discord.py from the response headers.
REQUESTS_PER_SECOND = 10

_MENTION = re.compile(r"<@!?(\d{17,20})>")
_SPLIT = re.compile(r"[\s,;]+")
_ID = re.compile(r"\d{17,20}")


def parse_members(text: Optional[str]) -> Tuple[List[int], List[str]]:
    """``(ids, unreadable)`` from pasted mentions / ids. Order kept, no duplicate."""
    ids: dict = {}
    unreadable: List[str] = []
    # A space around each mention: "<@1><@2>" is two members.
    for token in _SPLIT.split(_MENTION.sub(r" \1 ", text or "")):
        if not token:
            continue
        if _ID.fullmatch(token):
            ids[int(token)] = None
        else:
            unreadable.append(token)
    return list(ids), unreadable


def in_target(member, target: str, filter_role_id: Optional[int]) -> bool:
    """Whether ``member`` belongs to a whole-server target."""
    if target == HUMANS:
        return not member.bot
    if target == BOTS:
        return bool(member.bot)
    if target in FILTERED_TARGETS:
        has = any(role.id == filter_role_id for role in member.roles)
        return has if target == WITH_ROLE else not has
    return target == EVERYONE


@dataclass
class Counts:
    """What a plan leaves out, and why."""

    unchanged: int = 0        # already have / do not have the role
    protected: int = 0        # owner, requester, Moddy, a role too high
    unknown: int = 0          # not a member of the server
    outside: int = 0          # banned although not on the server
    unreadable: List[str] = field(default_factory=list)


class Pacer:
    """Spaces the requests of every running mass action, first come first served."""

    def __init__(self, per_second: float = REQUESTS_PER_SECOND, *, clock=time.monotonic,
                 sleep=asyncio.sleep):
        self.interval = 1 / per_second
        self._clock, self._sleep = clock, sleep
        self._next = 0.0

    async def wait(self) -> None:
        now = self._clock()
        slot = max(now, self._next)
        self._next = slot + self.interval
        if slot > now:
            await self._sleep(slot - now)


def chunks(items: Iterable[int], size: int) -> Iterable[List[int]]:
    items = list(items)
    for start in range(0, len(items), size):
        yield items[start:start + size]
