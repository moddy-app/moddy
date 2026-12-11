"""Shades technical problems → the ``shades_errors`` tech-log channel (P1-09 §5.3).

Three kinds, all without message content (ids, counts, error class names):

- ``crash``: a turn raised (``run_turn`` caught it);
- ``loop``: the same request again and again (``abuse.observe`` repeated);
- ``provider``: :data:`PROVIDER_FAILURES` failed model turns in one server
  within :data:`PROVIDER_WINDOW_S`.

Deduplicated in memory per (kind, server) for :data:`DEDUP_S`; the maps are
bounded. Sending is spawned: a broken webhook costs the card only.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict, deque
from typing import Any, Deque, Dict, Optional, Tuple

logger = logging.getLogger("moddy.shades.errors")

DEDUP_S = 600.0
PROVIDER_FAILURES = 3
PROVIDER_WINDOW_S = 600.0
MAX_KEYS = 1000

_last: "OrderedDict[Tuple[str, int], float]" = OrderedDict()
_failures: "OrderedDict[int, Deque[float]]" = OrderedDict()

TITLES = {
    "crash": "Shades turn crashed",
    "loop": "Shades loop detected",
    "provider": "Shades provider failing",
}


def reset() -> None:
    _last.clear()
    _failures.clear()


def _due(kind: str, guild_id: int, now: float) -> bool:
    key = (kind, guild_id)
    seen = _last.get(key)
    if seen is not None and now - seen < DEDUP_S:
        return False
    _last[key] = now
    _last.move_to_end(key)
    while len(_last) > MAX_KEYS:
        _last.popitem(last=False)
    return True


def report(bot, kind: str, guild_id: Optional[int], *, now: Optional[float] = None,
           **fields: Any) -> bool:
    """Post one card unless the same (kind, server) was posted recently."""
    tech = getattr(bot, "tech_logger", None)
    if tech is None or not hasattr(tech, "log_shades_error") or guild_id is None:
        return False
    now = time.monotonic() if now is None else now
    if not _due(kind, guild_id, now):
        return False
    _watch(bot, kind, guild_id)
    lines = [f"**Server:** `{guild_id}`"]
    lines += [f"**{k.replace('_', ' ').capitalize()}:** `{v}`" for k, v in fields.items()
              if v is not None]
    coro = tech.log_shades_error(TITLES.get(kind, "Shades error"), lines)
    spawn = getattr(bot, "spawn", None)
    try:
        if spawn is not None:
            spawn(coro, name=f"shades-error-{kind}")
        else:
            from utils import background

            background.spawn(coro, name=f"shades-error-{kind}")
    except Exception as exc:  # noqa: BLE001
        coro.close()
        logger.debug("shades error report failed: %s", exc)
        return False
    return True


def _watch(bot, kind: str, guild_id: int) -> None:
    """The watcher counts technical failures per server (P2-16, §8.7 c)."""
    async def run():
        from shades import watch
        await watch.signal(bot, "technical", guild_id=guild_id, detail=kind)

    try:
        spawn = getattr(bot, "spawn", None)
        if spawn is None:
            from utils import background
            spawn = background.spawn
        spawn(run(), name=f"shades-watch-tech-{guild_id}")
    except Exception as exc:  # noqa: BLE001
        logger.debug("watch technical signal failed: %s", exc)


def provider_failure(bot, guild_id: int, error: Optional[str], *,
                     now: Optional[float] = None) -> bool:
    """Count a failed model turn; report when it repeats."""
    now = time.monotonic() if now is None else now
    window = _failures.setdefault(guild_id, deque(maxlen=PROVIDER_FAILURES * 4))
    _failures.move_to_end(guild_id)
    while len(_failures) > MAX_KEYS:
        _failures.popitem(last=False)
    window.append(now)
    recent = [t for t in window if now - t <= PROVIDER_WINDOW_S]
    if len(recent) < PROVIDER_FAILURES:
        return False
    return report(bot, "provider", guild_id, now=now, failures=len(recent),
                  window=f"{int(PROVIDER_WINDOW_S // 60)} min", last_error=error)
