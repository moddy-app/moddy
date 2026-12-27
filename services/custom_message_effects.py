"""What a click on a custom message does: roles, a message, a ticket.

Two moments, two sets of rules:

- :func:`check`, when the message is posted or edited: its author can only
  hand out what they could give themselves, and Moddy must be able to do it;
- :func:`press`, on every click: everything is checked again (a role may have
  gained permissions since), then done in order. Nothing is reported as done
  that Discord refused.

See docs/features/CUSTOM_MESSAGES.md.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Set, Tuple

import discord

from core.custommessages import model
from core.massactions.core import SENSITIVE
from utils.bot_permissions import channel_missing, role_assignment_problem
from utils.guild_language import guild_locale
from utils.i18n import t
from utils.members import get_or_fetch_member

logger = logging.getLogger("moddy.services.custom_messages")

#: Someone writes in a channel through the same control once in this long.
COOLDOWN = 60
#: Permissions nobody gets from a click, over those a mass action watches.
_SENSITIVE = (*SENSITIVE, "moderate_members", "manage_nicknames", "manage_threads",
              "mention_everyone", "view_audit_log", "manage_expressions", "manage_events")
_PLACEHOLDER = re.compile(r"\{(user|username|server)\}")
_USER_MENTION = re.compile(r"<@!?(\d{17,20})>")
_ROLE_MENTION = re.compile(r"<@&(\d{17,20})>")


class EffectRefused(Exception):
    """An effect that cannot happen; ``code`` is under ``actions.reasons``."""

    def __init__(self, code: str, **info: Any):
        super().__init__(code)
        self.code, self.info = code, info


@dataclass
class Pressed:
    """What one click really did."""

    #: ``(kind, mention)``: role_added, role_removed, role_kept, role_absent,
    #: message, message_hidden, ticket.
    done: List[Tuple[str, str]] = field(default_factory=list)
    #: What stopped it halfway, as an ``ActionResult``.
    problem: Any = None


def is_sensitive(role) -> bool:
    return any(getattr(role.permissions, key, False) for key in _SENSITIVE)


def _targets(effects: Iterable[Any]) -> Set[Tuple[str, str]]:
    out: Set[Tuple[str, str]] = set()
    for effect in effects:
        if effect.type == "role":
            out.update(("role", role_id) for role_id in effect.role_ids)
        else:
            out.add((effect.type, getattr(effect, "channel_id", None) or effect.category))
    return out


# -- when the message is written ------------------------------------------- #

async def check(bot, guild, member, message: model.CustomMessage, previous: Any = None) -> None:
    """Refuse what the author may not hand out, or Moddy cannot do.

    What the stored message (``previous``) already did is left alone: someone
    who only fixes a text does not need the rights of whoever set up its roles.
    """
    known: Set[Tuple[str, str]] = set()
    if previous is not None:
        try:
            known = _targets(e for _, e in model.effects(model.parse(previous)))
        except model.InvalidMessage:
            pass
    for path, effect in model.effects(message):
        if not _targets([effect]) - known:
            continue
        try:
            if effect.type == "role":
                for role_id in effect.role_ids:
                    if ("role", role_id) not in known:
                        _check_role(guild, member, role_id)
            elif effect.type == "message":
                _check_channel(guild, member, effect.channel_id)
            else:
                await _check_ticket(bot, guild, effect.category)
        except EffectRefused as error:
            error.info["field"] = path
            raise


def _check_role(guild, member, role_id: str) -> None:
    role = guild.get_role(int(role_id))
    problem = role_assignment_problem(guild, role)
    if problem in ("missing", "everyone", "managed"):
        raise EffectRefused("role_unknown", role_id=role_id)
    info = {"role": role.name, "role_id": role_id}
    if is_sensitive(role):
        raise EffectRefused("role_sensitive", **info)
    if member.id != guild.owner_id and (
            not member.guild_permissions.manage_roles or role >= member.top_role):
        raise EffectRefused("role_author", **info)
    if problem == "above" or not guild.me.guild_permissions.manage_roles:
        raise EffectRefused("role_bot", **info)


def _check_channel(guild, member, channel_id: str) -> None:
    channel = guild.get_channel_or_thread(int(channel_id))
    if channel is None or not hasattr(channel, "send"):
        raise EffectRefused("effect_channel", channel_id=channel_id)
    for who in (member, guild.me):
        if channel_missing(channel, who, ["view_channel", "send_messages"]):
            raise EffectRefused("effect_channel", channel_id=channel_id)


async def _check_ticket(bot, guild, category: str) -> None:
    from modules.tickets import MODMAIL_PANEL_ID, find_category, find_panel

    tickets = getattr(bot, "tickets", None)
    module = await tickets.get_module(guild.id) if tickets is not None else None
    panel_id, _, category_id = category.partition(":")
    panel = None if module is None or panel_id == MODMAIL_PANEL_ID else \
        find_panel({"panels": module.panels}, panel_id)
    if find_category(panel, category_id) is None:
        raise EffectRefused("effect_ticket", category=category)


# -- when someone clicks --------------------------------------------------- #

class Presser:
    """The clicks of every custom message (one per bot)."""

    def __init__(self, bot):
        self.bot = bot
        self._running: Set[Tuple[int, int]] = set()
        self._last: Dict[Tuple[int, int, str], float] = {}

    async def press(self, ctx, row: Dict[str, Any], key: str, part: Any) -> Pressed:
        """Do every effect of ``part`` for whoever clicked.

        Raises :class:`EffectRefused` when nothing was done. Once something
        was, the rest is reported in :attr:`Pressed.problem` instead.
        """
        member, message_id = ctx.actor.member, row["message_id"]
        running = (message_id, member.id)
        if running in self._running:
            raise EffectRefused("press_busy")
        self._running.add(running)
        try:
            return await self._press(ctx, row, (message_id, member.id, key), part)
        finally:
            self._running.discard(running)

    async def _press(self, ctx, row, click: Tuple[int, int, str], part: Any) -> Pressed:
        guild, member = ctx.guild, ctx.actor.member
        roles = self._plan_roles(guild, member, [e for e in part.effects if e.type == "role"])
        messages = [e for e in part.effects if e.type == "message"]
        if messages:
            self._check_cooldown(click)
        channels = [self._channel(guild, e) for e in messages]
        label = part.label or t("commands.message.effects.no_label",
                                locale=await guild_locale(self.bot, guild))
        pressed = Pressed()
        try:
            await self._apply_roles(member, roles, label, pressed)
            for effect, channel in zip(messages, channels):
                await self._write(row, member, effect, channel, label)
                self._last[click] = time.monotonic()
                seen = channel.permissions_for(member).view_channel
                pressed.done.append(("message", f"<#{channel.id}>") if seen
                                    else ("message_hidden", ""))
            for effect in part.effects:
                if effect.type == "ticket":
                    await self._open_ticket(ctx, effect, pressed)
        except discord.HTTPException as error:
            if not pressed.done:
                raise
            from actions.spec import ActionResult
            logger.info("Custom message effect refused by Discord: %s", error,
                        extra={"guild_id": guild.id, "message_id": click[0]})
            pressed.problem = ActionResult.failed(
                "discord_forbidden" if isinstance(error, discord.Forbidden) else "discord_error")
        return pressed

    # roles

    @staticmethod
    def _plan_roles(guild, member, effects) -> Dict[str, List[Any]]:
        """What to add and remove, or a refusal before anything is touched."""
        held = {role.id for role in member.roles}
        plan: Dict[str, List[Any]] = {k: [] for k in ("add", "remove", "kept", "absent")}
        for effect in effects:
            for role_id in effect.role_ids:
                role = guild.get_role(int(role_id))
                if role_assignment_problem(guild, role) or is_sensitive(role) \
                        or not guild.me.guild_permissions.manage_roles:
                    raise EffectRefused("press_role")
                has = role.id in held
                if effect.mode == "add" or (effect.mode == "toggle" and not has):
                    plan["kept" if has else "add"].append(role)
                    held.add(role.id)
                else:
                    plan["remove" if has else "absent"].append(role)
                    held.discard(role.id)
        return plan

    @staticmethod
    async def _apply_roles(member, plan, label: str, pressed: Pressed) -> None:
        reason = f"Custom message: {label}"[:400]
        # One request per role: a refusal never undoes what is reported as done.
        for kind, done, change in (("add", "role_added", member.add_roles),
                                   ("remove", "role_removed", member.remove_roles)):
            for role in plan[kind]:
                await change(role, reason=reason)
                pressed.done.append((done, role.mention))
        for kind, done in (("kept", "role_kept"), ("absent", "role_absent")):
            pressed.done.extend((done, role.mention) for role in plan[kind])

    # message

    def _check_cooldown(self, click: Tuple[int, int, str]) -> None:
        now = time.monotonic()
        if len(self._last) > 5000:
            self._last = {k: at for k, at in self._last.items() if now - at < COOLDOWN}
        left = COOLDOWN - (now - self._last.get(click, now - COOLDOWN))
        if left > 0:
            raise EffectRefused("press_cooldown", seconds=max(1, round(left)))

    @staticmethod
    def _channel(guild, effect):
        channel = guild.get_channel_or_thread(int(effect.channel_id))
        if channel is None or channel_missing(channel, guild.me,
                                              ["view_channel", "send_messages"]):
            raise EffectRefused("press_channel")
        return channel

    async def _write(self, row, member, effect, channel, label: str) -> None:
        from utils.custom_message_views import effect_message

        guild = channel.guild
        author_id = row.get("updated_by") or row.get("author_id")
        author = await get_or_fetch_member(guild, author_id) if author_id else None
        await channel.send(
            view=effect_message(fill(effect.content, member, guild), member, label,
                                await guild_locale(self.bot, guild)),
            allowed_mentions=effect_mentions(effect.content, member, author, channel))

    # ticket

    async def _open_ticket(self, ctx, effect, pressed: Pressed) -> None:
        from actions import runner

        result = await runner.run("tickets.open", ctx, {"category": effect.category})
        if result.ok:
            pressed.done.append(("ticket", result.native.mention))
        else:
            pressed.problem = result


def fill(content: str, member, guild) -> str:
    """``content`` with its placeholders; names cannot bring markdown or mentions."""
    def plain(value: str) -> str:
        return discord.utils.escape_mentions(discord.utils.escape_markdown(value))

    values = {"user": member.mention, "username": plain(member.display_name),
              "server": plain(guild.name)}
    return _PLACEHOLDER.sub(lambda m: values[m[1]], content)[:3500]


def effect_mentions(content: str, member, author, channel) -> discord.AllowedMentions:
    """Ping who the author named: never everyone, and only roles they could ping."""
    users = [discord.Object(int(i)) for i in dict.fromkeys(_USER_MENTION.findall(content))]
    if "{user}" in content:
        users.append(member)
    roles = []
    if author is not None:
        any_role = channel.permissions_for(author).mention_everyone
        for role_id in dict.fromkeys(_ROLE_MENTION.findall(content)):
            role = channel.guild.get_role(int(role_id))
            if role is not None and (any_role or role.mentionable):
                roles.append(role)
    return discord.AllowedMentions(everyone=False, users=users, roles=roles)
