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
