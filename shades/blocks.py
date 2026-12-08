"""Blocks and AI suspensions (PLAN §8.7 a / a bis) — hooks only in P1-03.

Called by the perception for every message, before any wake-up: a blocked
member's message still goes to the channel buffer (it is context for the
others) but can never wake the shade; a suspended guild never wakes it.
P1-06 implements both (``shade_blocks`` / ``shade_guild_suspensions`` + Redis
caches ``shades:blocked:*`` / ``shades:suspended:*``, no SQL per message);
until then they answer False.
"""

from __future__ import annotations

from typing import Any, Optional


async def is_blocked(user_id: int, guild_id: Optional[int], *, bot: Any = None) -> bool:
    """True when ``user_id`` may not use the shade in ``guild_id``."""
    return False


async def is_guild_suspended(guild_id: Optional[int], *, bot: Any = None) -> bool:
    """True when the guild is suspended from AI features by the Moddy team."""
    return False
