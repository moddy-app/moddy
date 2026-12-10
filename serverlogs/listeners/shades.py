"""Shades: a member blocked from the shade, or given it back (PLAN §8.7 a).

Not driven by a gateway event: called by ``cogs/shades_commands.py``
(``/shades block|unblock``, the ``/config`` lift button) and by
``shades/abuse.py`` for automatic blocks. Never raises.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

import discord

from serverlogs.renderer import escape, fmt_time, fmt_user, truncate

logger = logging.getLogger("moddy.serverlogs.shades")


async def log_block_event(bot, guild: Optional[discord.Guild], *, blocked: bool,
                          user: Optional[discord.abc.User] = None,
                          user_id: Optional[int] = None,
                          moderator: Optional[discord.abc.User] = None,
                          reason: Optional[str] = None,
                          expires_at: Optional[datetime] = None,
                          note: Optional[str] = None) -> None:
    event = "member_blocked" if blocked else "member_unblocked"
    try:
        cog = bot.get_cog("ServerLogs") if bot is not None and guild is not None else None
        service = getattr(cog, "service", None)
        if service is None:
            return
        entry = await service.open(guild, event, subject=user, actor=moderator)
        if entry is None:
            return
        if user is None and user_id:
            entry.line("user", f"<@{user_id}>")
            entry.line("id", f"`{user_id}`")
            entry.subject_id = int(user_id)
        if moderator is not None:
            entry.line("moderator", fmt_user(moderator))
        if expires_at is not None:
            entry.line("expires", fmt_time(expires_at, "F"))
        if note:
            entry.block("note", escape(truncate(note, 900)))
        entry.actor(moderator, reason)
        await service.submit(guild, entry)
    except Exception as exc:  # noqa: BLE001 - a log never breaks the action
        logger.debug("[Logs] Could not log shades event %s: %s", event, exc)


def _summary(done: dict) -> str:
    parts = []
    for key, value in list((done or {}).items())[:8]:
        parts.append(f"{key}: `{escape(truncate(str(value), 80))}`")
    return "\n".join(parts)


async def log_action_run(bot, guild: Optional[discord.Guild], *, action_id: str, shade: str,
                         requester_id: Optional[int], channel_id: Optional[int] = None,
                         done: Optional[dict] = None) -> None:
    """A write action a shade really did (``actions/runner.py``, P1-08). Never raises."""
    try:
        cog = bot.get_cog("ServerLogs") if bot is not None and guild is not None else None
        service = getattr(cog, "service", None)
        if service is None:
            return
        entry = await service.open(guild, "action_run")
        if entry is None:
            return
        entry.line("action", f"`{escape(action_id)}`")
        entry.line("shade", f"`{escape(shade)}`")
        if requester_id:
            entry.line("requester", f"<@{requester_id}> (`{requester_id}`)")
            entry.subject_id = int(requester_id)
        if channel_id:
            entry.line("channel", f"<#{channel_id}>")
        summary = _summary(done or {})
        if summary:
            entry.block("result", summary)
        await service.submit(guild, entry)
    except Exception as exc:  # noqa: BLE001 - a log never breaks the action
        logger.debug("[Logs] Could not log shades action %s: %s", action_id, exc)


async def log_approval_event(bot, guild: Optional[discord.Guild], *, event: str, action_id: str,
                             shade: str, requester_id: Optional[int],
                             approver_id: Optional[int] = None,
                             channel_id: Optional[int] = None, done: Optional[dict] = None,
                             missing: Optional[list] = None) -> None:
    """A confirmation or an approval request of a shade's action (P2-01). Never raises.

    ``event``: ``action_confirmed`` (the requester confirmed, the action ran),
    ``approval_requested``, ``approval_granted`` (it ran on the approver's
    behalf), ``approval_denied``.
    """
    try:
        cog = bot.get_cog("ServerLogs") if bot is not None and guild is not None else None
        service = getattr(cog, "service", None)
        if service is None:
            return
        entry = await service.open(guild, event)
        if entry is None:
            return
        entry.line("action", f"`{escape(action_id)}`")
        entry.line("shade", f"`{escape(shade)}`")
        if requester_id:
            entry.line("requester", f"<@{requester_id}> (`{requester_id}`)")
            entry.subject_id = int(requester_id)
        if approver_id:
            entry.line("approver", f"<@{approver_id}> (`{approver_id}`)")
        if channel_id:
            entry.line("channel", f"<#{channel_id}>")
        if missing:
            entry.line("permissions", ", ".join(f"`{escape(str(p))}`" for p in missing[:8]))
        summary = _summary(done or {})
        if summary:
            entry.block("result", summary)
        await service.submit(guild, entry)
    except Exception as exc:  # noqa: BLE001 - a log never breaks the action
        logger.debug("[Logs] Could not log shades event %s: %s", event, exc)


async def log_module_configured(bot, guild: Optional[discord.Guild], *, module_id: str,
                                shade: str, requester_id: Optional[int],
                                channel_id: Optional[int] = None,
                                changes: Optional[list] = None) -> None:
    """A module a shade configured, with the detailed diff (P2-03). Never raises.

    ``changes``: the English lines of ``modules.config_schema.change_lines``.
    """
    try:
        cog = bot.get_cog("ServerLogs") if bot is not None and guild is not None else None
        service = getattr(cog, "service", None)
        if service is None:
            return
        entry = await service.open(guild, "module_configured")
        if entry is None:
            return
        entry.line("module", f"`{escape(module_id)}`")
        entry.line("shade", f"`{escape(shade)}`")
        if requester_id:
            entry.line("requester", f"<@{requester_id}> (`{requester_id}`)")
            entry.subject_id = int(requester_id)
        if channel_id:
            entry.line("channel", f"<#{channel_id}>")
        lines = [f"`{escape(truncate(str(line), 180))}`" for line in (changes or [])[:12]]
        if lines:
            entry.block("changes", "\n".join(lines))
        await service.submit(guild, entry)
    except Exception as exc:  # noqa: BLE001 - a log never breaks the action
        logger.debug("[Logs] Could not log shades module config %s: %s", module_id, exc)
