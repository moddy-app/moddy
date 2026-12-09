"""What stays in a channel stays with its audience (PLAN §8.8).

> Information may be used in a channel only if **every** reader of that channel
> could already see it where it was born.

The check is deterministic and runs **before** the prompt: a context chunk
whose origin does not include the destination is removed, so the model never
receives it.

An :class:`Audience` describes who can read a channel **without listing the
members** (large servers have no member cache). It is computed from the
permission rules Discord itself applies (docs/guides/DISCORD_PERMISSIONS.md,
"Permission overwrites" and "Permission hierarchy"):

    base   = @everyone role | every role of the member
    if base has ADMINISTRATOR (or the member owns the guild): everything
    base  &= ~everyone_overwrite.deny ; base |= everyone_overwrite.allow
    base  &= ~(deny of every role overwrite the member has)
    base  |=  (allow of every role overwrite the member has)
    base  &= ~member_overwrite.deny ; base |= member_overwrite.allow

From those rules each audience keeps two bounds:

- an **upper bound** of its readers: someone who reads the channel holds at
  least one *grant* (``@everyone`` with view after its overwrite, a role whose
  base permissions or allow overwrite give view, a member allow overwrite, an
  administrator role). Denies only remove readers, so ignoring them is safe;
- a **lower bound**: keys whose holders are *guaranteed* to read it (an
  administrator role, a role allow overwrite unless a member overwrite denies
  that member, a role with base view when no overwrite removes view, a member
  allow overwrite, everyone when the channel is fully public).

:func:`is_included` proves "every reader of ``dest`` reads ``origin``" by
checking that every grant of ``dest`` is guaranteed in ``origin``. Whenever it
cannot prove it — unknown or hidden channel, another guild, a private thread
as the origin, a member deny it cannot rule out — it answers **False**.

Threads: viewing a thread needs ``view_channel`` on its parent, so a thread's
readers are a subset of its parent's (a public thread has its parent's
audience; a private thread a subset of it). A private thread is never used as
the origin of anything said elsewhere.

Pure: :class:`ChannelPerms` is a plain snapshot; :func:`snapshot` is the thin
adapter that reads it from a ``discord`` channel. Audiences are cached per
channel (:class:`AudienceCache`, bounded LRU, 10 min TTL as a safety net) and
invalidated by ``cogs/shades.py`` on channel / role / thread-member events.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from automod.cache import MISS, LruTtlCache

logger = logging.getLogger("moddy.shades.confidentiality")

VIEW_CHANNEL = 1 << 10
ADMINISTRATOR = 1 << 3

CACHE_MAX_CHANNELS = 5000
CACHE_TTL_S = 600


# --------------------------------------------------------------------------- #
# Snapshot (input) and audience (output)
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Overwrite:
    target_id: int
    is_role: bool
    allow: int
    deny: int


@dataclass(frozen=True)
class ChannelPerms:
    """What :func:`audience` needs to know about one channel (no Discord object)."""

    channel_id: int
    guild_id: int
    role_values: Mapping[int, int]          # every guild role id -> base permission value
    overwrites: Tuple[Overwrite, ...] = ()
    owner_id: Optional[int] = None
    #: set for a thread: the parent's own snapshot (its overwrites decide)
    parent: Optional["ChannelPerms"] = None
    private_thread: bool = False
    thread_member_ids: FrozenSet[int] = frozenset()

    @property
    def everyone_id(self) -> int:
        return self.guild_id  # the @everyone role id is the guild id


@dataclass(frozen=True)
class Audience:
    """Who can read a channel, as rules. Comparable and serialisable."""

    channel_id: int
    guild_id: int
    known: bool = True
    parent_id: Optional[int] = None
    private_thread: bool = False
    # upper bound (grants)
    grants_everyone: bool = False
    grant_roles: FrozenSet[int] = frozenset()
    grant_members: FrozenSet[int] = frozenset()
    # lower bound (guaranteed readers)
    public: bool = False
    guaranteed_roles: FrozenSet[int] = frozenset()
    guaranteed_members: FrozenSet[int] = frozenset()
    denied_members: FrozenSet[int] = frozenset()
    admin_roles: FrozenSet[int] = frozenset()
    owner_id: Optional[int] = None
    # for result_visible_in: base values of the granting roles, every deny bit
    role_values: Mapping[int, int] = field(default_factory=dict)
    deny_union: int = 0

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for key, value in self.__dict__.items():
            if isinstance(value, frozenset):
                value = sorted(value)
            elif isinstance(value, Mapping):
                value = {str(k): v for k, v in value.items()}
            out[key] = value
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Audience":
        kwargs = dict(data)
        for key in ("grant_roles", "grant_members", "guaranteed_roles", "guaranteed_members",
                    "denied_members", "admin_roles"):
            kwargs[key] = frozenset(int(v) for v in kwargs.get(key) or ())
        kwargs["role_values"] = {int(k): int(v) for k, v in (kwargs.get("role_values") or {}).items()}
        return cls(**kwargs)


def unknown(channel_id: int, guild_id: int = 0) -> Audience:
    """An audience nothing can be proven about: never included anywhere."""
    return Audience(channel_id=channel_id, guild_id=guild_id, known=False)


def _rules(perms: ChannelPerms) -> Dict[str, Any]:
    """The rule part of an audience, from one (non-thread) channel's overwrites."""
    roles = dict(perms.role_values)
    everyone_id = perms.everyone_id
    everyone_base = int(roles.get(everyone_id, 0))
    admin_roles = frozenset(r for r, v in roles.items() if int(v) & ADMINISTRATOR)

    ow_everyone = next((o for o in perms.overwrites if o.is_role and o.target_id == everyone_id),
                       None)
    role_ows = [o for o in perms.overwrites if o.is_role and o.target_id != everyone_id]
    member_ows = [o for o in perms.overwrites if not o.is_role]

    everyone_after = everyone_base
    if ow_everyone is not None:
        everyone_after = (everyone_after & ~ow_everyone.deny) | ow_everyone.allow
    everyone_view = bool(everyone_after & VIEW_CHANNEL)
    everyone_removes_view = bool(ow_everyone is not None and ow_everyone.deny & VIEW_CHANNEL
                                 and not ow_everyone.allow & VIEW_CHANNEL)

    roles_allow = frozenset(o.target_id for o in role_ows if o.allow & VIEW_CHANNEL)
    roles_deny = frozenset(o.target_id for o in role_ows
                           if o.deny & VIEW_CHANNEL and not o.allow & VIEW_CHANNEL)
    members_allow = frozenset(o.target_id for o in member_ows if o.allow & VIEW_CHANNEL)
    members_deny = frozenset(o.target_id for o in member_ows
                             if o.deny & VIEW_CHANNEL and not o.allow & VIEW_CHANNEL)

    # Base view from a role survives only when @everyone's overwrite does not remove it.
    base_view_roles = frozenset(r for r, v in roles.items()
                                if r != everyone_id and int(v) & VIEW_CHANNEL
                                and not everyone_removes_view)

    grant_roles = (roles_allow | base_view_roles | admin_roles) - {everyone_id}
    guaranteed = set(roles_allow)
    if not roles_deny:  # a base view no role overwrite can take away
        guaranteed |= base_view_roles
    public = (everyone_view or bool(int(everyone_base) & ADMINISTRATOR)) \
        and not roles_deny and not members_deny
    deny_union = 0
    for o in perms.overwrites:
        deny_union |= o.deny
    return dict(
        grants_everyone=everyone_view or bool(everyone_base & ADMINISTRATOR),
        grant_roles=grant_roles,
        grant_members=members_allow,
        public=public,
        guaranteed_roles=frozenset(guaranteed - {everyone_id}),
        guaranteed_members=members_allow,
        denied_members=members_deny,
        admin_roles=admin_roles,
        owner_id=perms.owner_id,
        role_values={r: int(roles.get(r, 0)) for r in grant_roles | {everyone_id}},
        deny_union=deny_union,
    )


def audience(perms: Optional[ChannelPerms]) -> Optional[Audience]:
    """The audience of a channel snapshot; None for no snapshot."""
    if perms is None:
        return None
    if perms.parent is not None:  # a thread: its parent's rules decide who sees it
        rules = _rules(perms.parent)
        return Audience(channel_id=perms.channel_id, guild_id=perms.guild_id,
                        parent_id=perms.parent.channel_id,
                        private_thread=perms.private_thread, **rules)
    return Audience(channel_id=perms.channel_id, guild_id=perms.guild_id, **_rules(perms))


# --------------------------------------------------------------------------- #
# Comparisons (pure)
# --------------------------------------------------------------------------- #

def is_included(dest: Optional[Audience], origin: Optional[Audience]) -> bool:
    """True only when every reader of ``dest`` can provably read ``origin``."""
    if dest is None or origin is None or not dest.known or not origin.known:
        return False
    if dest.guild_id != origin.guild_id:
        return False
    if dest.channel_id == origin.channel_id:
        return True
    if dest.parent_id is not None and dest.parent_id == origin.channel_id:
        return True  # a thread's readers all read its parent
    if origin.private_thread:
        return False  # its members are not known well enough: nothing leaves it
    if origin.parent_id is not None and origin.parent_id == dest.channel_id:
        return True  # a public thread is visible to everyone reading its parent
    if origin.public:
        return True
    if dest.grants_everyone:
        return False
    for role_id in dest.grant_roles:
        if role_id not in origin.admin_roles and role_id not in origin.guaranteed_roles:
            return False
    for member_id in dest.grant_members:
        if member_id != origin.owner_id and member_id not in origin.guaranteed_members:
            return False
    # Someone denied in the origin might read dest through a role: prove they cannot.
    for member_id in origin.denied_members:
        if member_id not in dest.denied_members:
            return False
    return True


def permission_bit(name: str) -> int:
    """The bit of a ``discord.Permissions`` flag name (``moderate_members``…)."""
    import discord

    if name not in discord.Permissions.VALID_FLAGS:
        raise ValueError(f"unknown permission {name!r}")
    return discord.Permissions(**{name: True}).value


def result_visible_in(dest: Optional[Audience], sensitivity: Optional[str]) -> bool:
    """Whether a read action's result may be shown in ``dest`` (PLAN §8.8).

    ``sensitivity`` is the permission an action declares (``ActionSpec``,
    P1-08), e.g. ``moderate_members``. True only when every reader of
    ``dest`` provably holds it; ``None`` = not sensitive.
    """
    if sensitivity is None:
        return True
    if dest is None or not dest.known:
        return False
    try:
        bit = permission_bit(sensitivity)
    except ValueError:
        return False
    if dest.deny_union & bit:
        return False  # an overwrite takes it away from someone here
    granted = bit | ADMINISTRATOR
    if dest.grants_everyone and not dest.role_values.get(dest.guild_id, 0) & granted:
        return False
    if dest.grant_members:
        return False  # their roles are unknown
    for role_id in dest.grant_roles:
        if role_id in dest.admin_roles:
            continue
        if not dest.role_values.get(role_id, 0) & granted:
            return False
    return True


# --------------------------------------------------------------------------- #
# Filtering the context (pure)
# --------------------------------------------------------------------------- #

@dataclass
class FilterResult:
    kept: List[Any] = field(default_factory=list)
    withheld: List[Any] = field(default_factory=list)
    reasons: Dict[str, int] = field(default_factory=dict)

    def _out(self, chunk, reason: str) -> None:
        self.withheld.append(chunk)
        self.reasons[reason] = self.reasons.get(reason, 0) + 1


def filter_chunks(chunks: Iterable[Any], *, dest: Optional[Audience],
                  audience_of: Callable[[int], Optional[Audience]],
                  requester_can_view: Callable[[int], bool],
                  is_confidential: Callable[[int, Optional[int]], bool],
                  is_blind: Callable[[int, Optional[int]], bool],
                  private: bool = False) -> FilterResult:
    """Keep the chunks whose origin the destination may see.

    ``dest`` is the channel the answer goes to; with ``private=True`` the
    answer goes to the requester alone (a DM): only the requester's own
    access, blind and confidential channels count. A chunk without an origin
    channel is kept only when Moddy wrote it (``trusted``).
    """
    result = FilterResult()
    dest_id = dest.channel_id if dest is not None else None
    for chunk in chunks:
        origin_id = getattr(chunk, "origin_channel_id", None)
        if origin_id is None:
            if getattr(chunk, "trusted", False):
                result.kept.append(chunk)
            else:
                result._out(chunk, "no_origin")
            continue
        if not private and origin_id == dest_id:
            result.kept.append(chunk)
            continue
        origin = audience_of(origin_id)
        if origin is None or not origin.known:
            result._out(chunk, "unknown")
            continue
        parent_id = origin.parent_id
        if is_blind(origin_id, parent_id):
            result._out(chunk, "blind")
            continue
        if is_confidential(origin_id, parent_id):
            result._out(chunk, "confidential")
            continue
        if not requester_can_view(origin_id):
            result._out(chunk, "requester")
            continue
        if not private and not is_included(dest, origin):
            result._out(chunk, "audience")
            continue
        result.kept.append(chunk)
    return result


# --------------------------------------------------------------------------- #
# Discord adapter (duck-typed) + cache
# --------------------------------------------------------------------------- #

_PRIVATE_THREAD = "private_thread"
_THREADS = {"public_thread", "private_thread", "news_thread"}


def _type_name(channel: Any) -> Optional[str]:
    return getattr(getattr(channel, "type", None), "name", None)


def _overwrites_of(channel: Any, role_ids: Set[int]) -> Tuple[Overwrite, ...]:
    out = []
    for target, overwrite in (getattr(channel, "overwrites", None) or {}).items():
        target_id = getattr(target, "id", None)
        if target_id is None:
            continue
        allow, deny = overwrite.pair()
        out.append(Overwrite(int(target_id), int(target_id) in role_ids,
                             int(allow.value), int(deny.value)))
    return tuple(out)


def snapshot(channel: Any) -> Optional[ChannelPerms]:
    """Read a channel's permission rules; None when they cannot be known."""
    try:
        from utils.bot_permissions import is_obfuscated
        if channel is None or is_obfuscated(channel):
            return None
        guild = getattr(channel, "guild", None)
        if guild is None:
            return None
        role_values = {int(r.id): int(r.permissions.value) for r in getattr(guild, "roles", ())}
        if int(guild.id) not in role_values:
            return None  # no @everyone role known: the cache is not ready
        owner_id = getattr(guild, "owner_id", None)
        if _type_name(channel) in _THREADS:
            parent = getattr(channel, "parent", None)
            if parent is None or is_obfuscated(parent):
                return None
            parent_perms = ChannelPerms(int(parent.id), int(guild.id), role_values,
                                        _overwrites_of(parent, set(role_values)), owner_id)
            members = frozenset(int(m.id) for m in (getattr(channel, "members", None) or ()))
            return ChannelPerms(int(channel.id), int(guild.id), role_values, (), owner_id,
                                parent=parent_perms,
                                private_thread=_type_name(channel) == _PRIVATE_THREAD,
                                thread_member_ids=members)
        return ChannelPerms(int(channel.id), int(guild.id), role_values,
                            _overwrites_of(channel, set(role_values)), owner_id)
    except Exception as exc:  # noqa: BLE001 - doubt means "not included"
        logger.debug("audience snapshot failed for %s: %s", getattr(channel, "id", "?"), exc)
        return None


class AudienceCache:
    """Per-channel audiences, bounded, invalidated by gateway events.

    In-process only (no Redis): only Moddy's process needs it, and the
    invalidation happens on its own events.
    """

    def __init__(self, max_entries: int = CACHE_MAX_CHANNELS, ttl_s: float = CACHE_TTL_S,
                 *, clock: Optional[Callable[[], float]] = None):
        kwargs = {"clock": clock} if clock is not None else {}
        self._cache: LruTtlCache[int, Audience] = LruTtlCache(max_entries, ttl_s, **kwargs)
        self._guild_of: Dict[int, int] = {}
        self.computed = 0

    def get(self, channel: Any) -> Audience:
        channel_id = int(getattr(channel, "id", 0) or 0)
        cached = self._cache.get(channel_id)
        if cached is not MISS:
            return cached
        aud = audience(snapshot(channel))
        guild_id = int(getattr(getattr(channel, "guild", None), "id", 0) or 0)
        result = aud if aud is not None else unknown(channel_id, guild_id)
        self.computed += 1
        self._cache.set(channel_id, result)
        if len(self._guild_of) > 4 * CACHE_MAX_CHANNELS:  # keep the side index bounded
            self._guild_of = {c: g for c, g in self._guild_of.items() if c in self._cache}
        self._guild_of[channel_id] = guild_id
        return result

    def invalidate_channel(self, channel_id: int) -> None:
        self._cache.discard(int(channel_id))
        # A thread's audience comes from its parent: drop the threads too.
        guild_id = self._guild_of.get(int(channel_id))
        if guild_id is not None:
            self.invalidate_guild(guild_id)

    def invalidate_guild(self, guild_id: int) -> None:
        gone = [c for c, g in self._guild_of.items() if g == int(guild_id)]
        for channel_id in gone:
            self._cache.discard(channel_id)
            self._guild_of.pop(channel_id, None)

    def clear(self) -> None:
        self._cache.clear()
        self._guild_of.clear()

    def __len__(self) -> int:
        return len(self._cache)


#: The process-wide cache (Moddy's main process).
audiences = AudienceCache()


def member_can_view(channel: Any, member: Any) -> bool:
    """Discord's own answer for one member (``permissions_for``); False on doubt.

    A private thread also needs the member to be in it, or to manage threads.
    """
    if channel is None or member is None:
        return False
    try:
        perms = channel.permissions_for(member)
        if not perms.view_channel:
            return False
        if _type_name(channel) == _PRIVATE_THREAD:
            members = {int(m.id) for m in (getattr(channel, "members", None) or ())}
            return int(member.id) in members or bool(perms.manage_threads)
        return True
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- #
# /config: "staff" channels everyone can read (PLAN §8.8 "Réglages du serveur")
# --------------------------------------------------------------------------- #

def _staff_words() -> Tuple[str, ...]:
    import json
    from pathlib import Path

    path = Path(__file__).with_name("data") / "staff_channel_names.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    words: List[str] = []
    for values in data.get("words", {}).values():
        words.extend(str(v).lower() for v in values)
    return tuple(sorted(set(words)))


_STAFF_WORDS: Optional[Tuple[str, ...]] = None


def looks_like_staff(name: Optional[str]) -> bool:
    """A channel name made of a "staff" word (``staff``, ``mod-chat``, ``admins``…)."""
    global _STAFF_WORDS
    if _STAFF_WORDS is None:
        _STAFF_WORDS = _staff_words()
    import re

    parts = [p for p in re.split(r"[^0-9a-zà-ÿ]+", (name or "").lower()) if p]
    return any(p in _STAFF_WORDS or (p.endswith("s") and p[:-1] in _STAFF_WORDS) for p in parts)


def staff_channels_visible_to_everyone(channels: Sequence[Any]) -> List[int]:
    """Ids of channels named like staff channels that ``@everyone`` can read."""
    out: List[int] = []
    for channel in channels:
        if not looks_like_staff(getattr(channel, "name", None)):
            continue
        aud = audience(snapshot(channel))
        if aud is not None and aud.grants_everyone:
            out.append(int(channel.id))
    return out
