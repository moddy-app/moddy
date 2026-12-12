"""Shades technical problems → the ``shades_errors`` tech-log channel (P1-09 §5.3).

Three kinds, all without message content (ids, counts, error class names):

- ``crash``: a turn raised (``run_turn`` caught it);
- ``loop``: the same request again and again (``abuse.observe`` repeated);
- ``provider``: :data:`PROVIDER_FAILURES` failed model turns in one server
  within :data:`PROVIDER_WINDOW_S`;
- ``provider_config``: the provider refused the call itself (401 / 403 /
  404: a refused key, a model not enabled) — reported at the FIRST failure,
  with the status and the start of the provider's answer: it never fixes
  itself (:func:`classify`).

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
    "provider_config": "Shades provider refuses access",
}

#: Statuses that mean "configuration": the same call will fail until someone
#: fixes a key, a permission or the model access. Everything else (timeout,
#: 429, 5xx, a malformed request) is treated as passing.
CONFIG_STATUSES = frozenset({401, 403, 404})
#: After a configuration failure, an open circuit on the same provider is
#: still that failure (the breaker opened because of it).
CONFIG_MEMORY_S = 600.0
#: How long a configuration failure is "current" (no typing indicator: the
#: next call fails too). Short: the provider is tried again right after.
CONFIG_HOLD_S = 60.0
TRANSIENT, CONFIG = "transient", "config"

_config_failures: Dict[str, Tuple[float, int, str]] = {}


def classify(exc: BaseException, *, now: Optional[float] = None) -> Tuple[str, str]:
    """``(kind, detail)`` of a failed model call: :data:`CONFIG` or :data:`TRANSIENT`.

    ``detail`` = the status and the start of the provider's answer, for the
    team only (it may name the cloud account; never shown to members). A
    provider body never holds our key.
    """
    from gateway.errors import APIUnavailableError, ConfigurationError, ProviderError

    now = time.monotonic() if now is None else now
    status = getattr(exc, "status", None)
    body = str(getattr(exc, "body", "") or exc)[:300].replace("\n", " ")
    detail = f"HTTP {status}: {body}" if status else f"{type(exc).__name__}: {body}"
    if isinstance(exc, ProviderError) and status in CONFIG_STATUSES:
        _config_failures[exc.provider] = (now, status, detail)
        return CONFIG, detail
    if isinstance(exc, ConfigurationError):
        return CONFIG, detail
    if isinstance(exc, APIUnavailableError):
        seen = _config_failures.get(getattr(exc, "provider", "") or "")
        if seen is not None and now - seen[0] <= CONFIG_MEMORY_S:
            return CONFIG, f"circuit open after {seen[2]}"
    return TRANSIENT, detail


def config_failure_active(*, now: Optional[float] = None) -> bool:
    """A provider refused access less than :data:`CONFIG_HOLD_S` ago."""
    now = time.monotonic() if now is None else now
    return any(now - seen[0] <= CONFIG_HOLD_S for seen in _config_failures.values())


def config_failure(bot, guild_id: int, error: Optional[str], detail: str, *,
                   now: Optional[float] = None) -> bool:
    """Report a configuration failure now (deduplicated per server)."""
    return report(bot, "provider_config", guild_id, now=now, error=error, detail=detail)


def reset() -> None:
    _last.clear()
    _failures.clear()
    _config_failures.clear()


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
