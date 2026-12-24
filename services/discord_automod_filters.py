"""Applies the rules Discord cannot express: Moddy reads the message, removes
it and sanctions the member.

The detection is pure (``core/nativeautomod/filters.py``); sanctions and escalation
counts are shared with the Discord rules (``services/discord_automod_service.py``).

A message taken here never reaches the other message listeners of the module
cog, ``automod_ai`` included: one message, one sanction. See
docs/features/DISCORD_AUTOMOD.md.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import replace
from typing import Any, Deque, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import discord

from core.nativeautomod import filters
from utils import global_sanctions
from utils.bot_permissions import can_act_in
from utils.i18n import t

logger = logging.getLogger("moddy.discord_automod.filters")

_P = "modules.discord_automod"
_HISTORY_LENGTH = 50
_TRACKED_MAX = 5000
#: The "your message was removed" note: how long it stays, how often.
_NOTICE_SECONDS = 8
_NOTICE_COOLDOWN = 15.0

_Member = Tuple[int, int]


def _bounded_set(store: Dict, key: Any, value: Any) -> None:
    if key not in store and len(store) >= _TRACKED_MAX:
        store.pop(next(iter(store)))
    store[key] = value


def channel_ids(channel: Any) -> Set[int]:
    """The channel and what contains it: exempting a category exempts it all."""
    ids = {getattr(channel, "id", None), getattr(channel, "category_id", None),
           getattr(channel, "parent_id", None)}
    parent = getattr(channel, "parent", None)
    ids.add(getattr(parent, "category_id", None))
    return {i for i in ids if i}


def is_exempt(message: discord.Message, config: Mapping[str, Any],
              rule: Mapping[str, Any]) -> bool:
    """The module's exemptions, then the rule's own."""
    channels = set(config["exempt_channel_ids"]) | set(rule["exempt_channel_ids"])
    if channels & channel_ids(message.channel):
        return True
    roles = set(config["exempt_role_ids"]) | set(rule["exempt_role_ids"])
    return any(role.id in roles for role in getattr(message.author, "roles", ()))


def is_staff(member: discord.Member) -> bool:
    """Never filtered, as Discord's AutoMod never blocks them."""
    permissions = member.guild_permissions
    return (member.guild.owner_id == member.id or permissions.manage_guild
            or permissions.manage_messages)


class DiscordAutomodFilters:
    def __init__(self, bot):
        self.bot = bot
        #: (guild, user) -> what they sent lately, for flood and duplicates.
        self._history: Dict[_Member, Deque[filters.Sent]] = {}
        #: (guild, user) -> end of a flood: what follows is removed quietly.
        self._muffled: Dict[_Member, float] = {}
        self._noticed: Dict[_Member, float] = {}

    # -- Reading -------------------------------------------------------------- #

    def _remember(self, key: _Member, sent: filters.Sent) -> Deque[filters.Sent]:
        history = self._history.get(key)
        if history is None:
            history = deque(maxlen=_HISTORY_LENGTH)
            _bounded_set(self._history, key, history)
        while history and sent.at - history[0].at > filters.MAX_WINDOW:
            history.popleft()
        history.append(sent)
        return history

    async def handle_message(self, message: discord.Message, config: Mapping[str, Any], *,
                             edited: bool = False, now: Optional[float] = None) -> bool:
        """True when a rule took the message: nothing else should handle it."""
        guild, member = message.guild, message.author
        if (guild is None or member.bot or message.webhook_id is not None
                or not isinstance(member, discord.Member) or message.is_system()
                or is_staff(member)):
            return False
        settings = config["filters"]
        candidates = filters.CONTENT_FILTERS if edited else filters.FILTERS
        rules = [r for r in candidates
                 if settings[r]["enabled"] and not is_exempt(message, config, settings[r])]
        if not rules:
            return False
        # A server Moddy has itself sanctioned gets no moderation.
        if await global_sanctions.is_limited(self.bot, guild_id=guild.id):
            return False

        now = time.monotonic() if now is None else now
        key = (guild.id, member.id)
        current = filters.Sent(now, message.id, message.channel.id,
                               filters.fingerprint(message.content))
        if not edited and filters.FLOOD in rules and now < self._muffled.get(key, 0):
            await self._remove(guild, [(current.channel_id, current.message_id)])
            return True
        history: Sequence[filters.Sent] = ()
        if not edited and {filters.FLOOD, filters.DUPLICATE} & set(rules):
            history = self._remember(key, current)

        hits = filters.evaluate(
            settings, text=message.content or "",
            filenames=[a.filename for a in message.attachments],
            history=list(history), current=current, rules=rules)
        hit = filters.strongest(hits, settings)
        if hit is None:
            return False

        if any(h.rule == filters.FLOOD for h in hits):
            _bounded_set(self._muffled, key, now + settings[filters.FLOOD]["seconds"])
            self._history.pop(key, None)
        elif self._history.get(key):
            # Kept for the count, never deleted twice.
            removed = {message_id for _, message_id in hit.messages}
            self._history[key] = deque(
                (replace(s, message_id=0) if s.message_id in removed else s
                 for s in self._history[key]), maxlen=_HISTORY_LENGTH)

        await self._enforce(message, config, hit, now)
        return True

    # -- Acting ---------------------------------------------------------------- #

    async def _remove(self, guild: discord.Guild,
                      targets: Sequence[Tuple[int, int]]) -> bool:
        """Delete the messages; False when Discord would not let some go."""
        by_channel: Dict[int, List[int]] = {}
        for channel_id, message_id in targets:
            if message_id:
                by_channel.setdefault(channel_id, []).append(message_id)
        removed = True
        for channel_id, ids in by_channel.items():
            channel = guild.get_channel_or_thread(channel_id)
            if channel is None or guild.me is None \
                    or not can_act_in(channel, guild.me, ["manage_messages"]):
                removed = False
                continue
            try:
                if len(ids) > 1:
                    await channel.delete_messages(
                        [discord.Object(id=i) for i in ids[:100]], reason="Moddy: AutoMod")
                else:
                    await channel.get_partial_message(ids[0]).delete()
            except discord.NotFound:
                pass
            except discord.HTTPException as exc:
                logger.info("Cannot remove messages in channel %s: %s", channel_id, exc)
                removed = False
        return removed

    async def _enforce(self, message: discord.Message, config: Mapping[str, Any],
                       hit: filters.Hit, now: float) -> None:
        from services.discord_automod_service import get_service
        from utils.guild_language import guild_locale

        guild, member = message.guild, message.author
        removed = await self._remove(guild, hit.messages)

        service = get_service(self.bot)
        escalation = config["escalation"]
        action, seconds, count, from_step = service.decide(
            guild.id, member.id, config["filters"][hit.rule], escalation, now)
        locale = await guild_locale(self.bot, guild)
        name = t(f"{_P}.filters.{hit.rule}.name", locale=locale)

        refused = False
        if action is not None:
            outcome = await service.sanction(
                guild, member, rule_name=name, action=action, seconds=seconds, count=count,
                window=escalation["window_minutes"], from_step=from_step)
            refused = outcome is None or not outcome.discord_ok
        elif removed:
            await self._notice(message, hit.rule, locale, now)

        await self._report(message, config, hit.rule, name=name, locale=locale,
                           action=action, seconds=seconds, removed=removed, refused=refused)

    async def _notice(self, message: discord.Message, rule: str, locale: str,
                      now: float) -> None:
        """A removed message with no sanction: say why, briefly, in place."""
        key = (message.guild.id, message.author.id)
        if now - self._noticed.get(key, -_NOTICE_COOLDOWN) < _NOTICE_COOLDOWN:
            return
        channel = message.channel
        send = ("send_messages_in_threads" if isinstance(channel, discord.Thread)
                else "send_messages")
        if message.guild.me is None or not can_act_in(channel, message.guild.me, [send]):
            return
        _bounded_set(self._noticed, key, now)

        from utils.discord_automod_views import build_notice

        try:
            await channel.send(
                view=build_notice(locale, rule=rule, user_id=message.author.id),
                delete_after=_NOTICE_SECONDS,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=[message.author]))
        except discord.HTTPException as exc:
            logger.debug("AutoMod notice not sent in channel %s: %s", channel.id, exc)

    async def _report(self, message: discord.Message, config: Mapping[str, Any], rule: str, *,
                      name: str, locale: str, action: Optional[str], seconds: int,
                      removed: bool, refused: bool) -> None:
        """The alert channel, then the server logs. A token is never repeated."""
        content = None if rule == filters.TOKENS else (message.content or "")
        if rule == filters.FILES:
            content = ", ".join(a.filename for a in message.attachments)
        await self._alert(message, config, name=name, locale=locale, action=action,
                          seconds=seconds, content=content, removed=removed, refused=refused)
        await self._log(message, name=name, content=content, action=action)

    async def _alert(self, message, config, *, name, locale, action, seconds, content,
                     removed, refused) -> None:
        channel_id = config.get("alert_channel_id")
        channel = message.guild.get_channel(int(channel_id)) if channel_id else None
        if channel is None or message.guild.me is None \
                or not can_act_in(channel, message.guild.me, ["send_messages"]):
            return

        from utils.discord_automod_views import build_alert

        try:
            await channel.send(
                view=build_alert(
                    locale, rule_name=name, user_id=message.author.id,
                    channel_id=message.channel.id, action=action, seconds=seconds,
                    content=content, removed=removed, refused=refused),
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.info("AutoMod alert not posted in guild %s: %s", message.guild.id, exc)

    async def _log(self, message, *, name: str, content: Optional[str],
                   action: Optional[str]) -> None:
        cog = self.bot.get_cog("ServerLogs")
        if cog is None:
            return
        from core.serverlogs.renderer import fmt_channel, fmt_code

        try:
            entry = await cog.service.open(
                message.guild, "auto_moderation", channel=message.channel,
                subject=message.author)
            if entry is None:
                return
            entry.line("rule", fmt_code(name))
            entry.line("channel", fmt_channel(message.channel))
            entry.line("action", fmt_code(action or filters.DELETE))
            entry.block("message", content or None, filename=f"automod-{message.id}.txt")
            await cog.service.submit(message.guild, entry)
        except Exception:
            logger.warning("Could not log an AutoMod rule in guild %s", message.guild.id,
                           exc_info=True)


def get_service(bot) -> DiscordAutomodFilters:
    """One per bot: it holds the recent messages the counting rules need."""
    service = getattr(bot, "_discord_automod_filters", None)
    if service is None:
        service = bot._discord_automod_filters = DiscordAutomodFilters(bot)
    return service
