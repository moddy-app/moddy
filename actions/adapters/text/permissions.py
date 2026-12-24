"""What Discord enforces before ``/ban`` runs, enforced here for ``!ban``.

Discord checks, before the bot hears about a slash command: the command's
``default_permissions``, the server's own rules (Server Settings >
Integrations), the "Use Application Commands" permission, and where the command
exists. A message goes through none of that: this module is the only thing
between a member and the callback, so every rule is applied again.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

import discord

from actions.adapters.text.catalogue import Entry
from utils.bot_permissions import is_channel_scoped
from utils.errors import GuildOnly, MissingPermissions, NotAllowed

logger = logging.getLogger("moddy.text_commands.permissions")

#: The rules are pushed by the gateway; this only bounds a missed event.
CACHE_TTL = 3600.0
#: After a failed read, how long before asking Discord again.
RETRY_TTL = 60.0

Rule = Tuple[int, str, bool]  # (target id, "role" | "user" | "channel", allowed)


def missing_default(entry: Entry, member, channel) -> List[str]:
    """The default permissions of the command ``member`` does not hold here."""
    needed = entry.root.default_permissions
    if needed is None:
        return []
    here, guild = channel.permissions_for(member), member.guild_permissions
    if guild.administrator:
        return []
    if needed.value == 0:
        return ["administrator"]  # "nobody but the administrators"
    return [name for name, wanted in needed if wanted and not getattr(
        here if is_channel_scoped(name) else guild, name)]


def decide(rules: Iterable[Rule], *, guild_id: int, user_id: int,
           role_ids: Iterable[int], channel_ids: Iterable[int]) -> Optional[bool]:
    """What a set of Integrations rules says. ``None``: nothing about this member.

    Discord's own order: the channel rules must let the command in; then the
    member's own rule, then their roles (one that allows is enough), then
    @everyone (whose id is the server's; "all channels" is that id minus one).
    """
    rules = list(rules)
    channels = {target: ok for target, kind, ok in rules if kind == "channel"}
    allowed_here = next((channels[i] for i in channel_ids if i in channels),
                        channels.get(guild_id - 1, True))
    if not allowed_here:
        return False
    for target, kind, ok in rules:
        if kind == "user" and target == user_id:
            return ok
    roles = set(role_ids) - {guild_id}
    verdicts = [ok for target, kind, ok in rules if kind == "role" and target in roles]
    if verdicts:
        return any(verdicts)
    return next((ok for target, kind, ok in rules if kind == "role" and target == guild_id), None)


class CommandRules:
    """The Integrations rules of each server, read once then kept fresh."""

    def __init__(self, bot):
        self.bot = bot
        #: guild id -> (rules by "app" or command name, expiry)
        self._cache: Dict[int, Tuple[Dict[str, List[Rule]], float]] = {}

    def forget(self, guild_id: int) -> None:
        self._cache.pop(guild_id, None)

    async def of(self, guild_id: int) -> Dict[str, List[Rule]]:
        hit = self._cache.get(guild_id)
        if hit is not None and hit[1] > time.monotonic():
            return hit[0]
        try:
            rules, ttl = await self._fetch(guild_id), CACHE_TTL
        except Exception as exc:  # noqa: BLE001 - Discord down: last known rules
            logger.warning("Could not read the command permissions of guild %s: %s", guild_id, exc)
            rules, ttl = (hit[0] if hit else {}), RETRY_TTL
        self._cache[guild_id] = (rules, time.monotonic() + ttl)
        return rules

    async def _fetch(self, guild_id: int) -> Dict[str, List[Rule]]:
        app_id = self.bot.application_id
        raw = await self.bot.http.get_guild_application_command_permissions(app_id, guild_id)
        if not raw:
            return {}  # nearly every server
        # Rules are keyed by command id; only Discord knows which is which.
        names: Dict[int, str] = {app_id: "app"}
        commands = [*await self.bot.http.get_global_commands(app_id),
                    *await self.bot.http.get_guild_commands(app_id, guild_id)]
        for command in commands:
            if command.get("type", 1) == discord.AppCommandType.chat_input.value:
                names[int(command["id"])] = command["name"]
        kinds = {1: "role", 2: "user", 3: "channel"}
        return {
            names[int(item["id"])]: [
                (int(rule["id"]), kinds.get(rule["type"], "?"), bool(rule["permission"]))
                for rule in item["permissions"]]
            for item in raw if int(item["id"]) in names}

    async def verdict(self, entry: Entry, member, channel) -> Optional[bool]:
        """``False``: refused by the server. ``True``: explicitly allowed, which
        replaces the default permissions. ``None``: the server said nothing."""
        rules = await self.of(member.guild.id)
        own = rules.get(entry.root.name)
        whole_app = rules.get("app")
        if not own and not whole_app:
            return None
        parent = getattr(channel, "parent_id", None) if isinstance(channel, discord.Thread) else None
        said = decide(own or whole_app, guild_id=member.guild.id, user_id=member.id,
                      role_ids=[r.id for r in member.roles],
                      channel_ids=[i for i in (channel.id, parent) if i])
        # A rule on the whole app opens nothing: the command keeps its own
        # default permissions.
        return said if own or said is False else None


def check_context(entry: Entry, guild) -> None:
    """Server-only commands stay out of DMs."""
    if guild is not None:
        return
    contexts = entry.root.allowed_contexts
    if entry.root.guild_only or entry.command.guild_only or entry.modules or (
            contexts is not None and contexts.dm_channel is False):
        raise GuildOnly()


async def check(rules: CommandRules, entry: Entry, member: Any, channel: Any) -> None:
    """Raise unless Discord would let ``member`` run the slash command here."""
    guild = getattr(member, "guild", None)
    check_context(entry, guild)
    if guild is None or member.guild_permissions.administrator:
        return
    said = await rules.verdict(entry, member, channel)
    if said is False:
        raise NotAllowed()
    if said is None:
        missing = missing_default(entry, member, channel)
        if missing:
            raise MissingPermissions(missing)


async def can_use(rules: CommandRules, entry: Entry, member: Any, channel: Any) -> bool:
    """:func:`check` as a yes / no, for ``/help``."""
    try:
        await check(rules, entry, member, channel)
    except (GuildOnly, MissingPermissions, NotAllowed):
        return False
    return True
