"""Shades: Moddy as a conversational character (docs/features/shades/PLAN.md).

The package core stays pure and light (PLAN §14.1, §14 bis): importing it must
not pull Discord, the database or any provider SDK. Discord wiring lives in
``modules/shades.py`` (the module) and, later, ``cogs/shades.py``.

:func:`is_available` is the ONE place that decides whether Shades exists in a
guild. Every caller (module manager, /config, perception, staff tools) goes
through it, so the condition is never duplicated.
"""

from __future__ import annotations

from typing import Any, Optional

__all__ = ["is_available"]


def is_available(guild_id: Any) -> bool:
    """True when Shades may exist in ``guild_id``.

    Both switches must agree: the global kill switch ``SHADES_ENABLED`` and the
    test-server list ``SHADES_GUILD_IDS``. Read at call time (not at import), so
    a test or a hot config change is honoured. Never raises: an unreadable id
    or config simply means "not available".
    """
    try:
        import config  # noqa: PLC0415 - read at call time on purpose
        if not getattr(config, "SHADES_ENABLED", False):
            return False
        gid: Optional[int] = int(guild_id) if guild_id is not None else None
        if gid is None:
            return False
        return gid in set(getattr(config, "SHADES_GUILD_IDS", ()) or ())
    except Exception:
        return False
