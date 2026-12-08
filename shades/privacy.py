"""Members' privacy rights (PLAN §9.7) — hook only in P1-03.

:func:`is_opted_out` is called by the perception for every message, BEFORE
anything is stored: an opted-out member's message is not perceived at all.
P1-07 implements it (``shade_privacy`` + a Redis cache, no SQL per message);
until then it answers False. ``bot`` is passed so the implementation can reach
Redis / the database without a global.
"""

from __future__ import annotations

from typing import Any, Optional


async def is_opted_out(user_id: int, guild_id: Optional[int], *, bot: Any = None) -> bool:
    """True when ``user_id`` asked not to be read here (or everywhere)."""
    return False
