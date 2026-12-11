"""Automatic deletion of Shades records (PLAN §9.6, part 1).

Part 1 **deletes**: turns are kept a few days (``SHADES_TURN_RETENTION_DAYS``,
default 5, set on each row as ``expires_at``), flagged turns until the team
handles them but at most ``SHADES_FLAGGED_RETENTION_DAYS`` (default 30), and
attempts until their own ``expires_at``.

P2-20: when an archive webhook is configured (``SHADES_ARCHIVE_WEBHOOK_*``),
expired and stale flagged turns are archived to the team's Discord channels
first, then deleted (``shades/archive.py``, imported only then); without one,
they are deleted as before.

:func:`sweep` runs from ``cogs/shades.py`` every hour, in bounded batches;
every step is guarded so one failure never stops the others nor the loop.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict

logger = logging.getLogger("moddy.shades.retention")

BATCH = 1000
MAX_BATCHES = 20


def archive_configured() -> bool:
    """Cheap env check: is any ``SHADES_ARCHIVE_WEBHOOK_*`` set?"""
    return any(k.startswith("SHADES_ARCHIVE_WEBHOOK_") and v.strip()
               for k, v in os.environ.items())


def _days(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        return default
    return value if value > 0 else default


def turn_retention_days() -> float:
    """Days a turn is kept (3 to 7 in the plan; 5 by default)."""
    return min(max(_days("SHADES_TURN_RETENTION_DAYS", 5.0), 1.0), 30.0)


def flagged_retention_days() -> float:
    return _days("SHADES_FLAGGED_RETENTION_DAYS", 30.0)


@dataclass
class SweepResult:
    turns: int = 0
    flagged: int = 0
    attempts: int = 0
    errors: int = 0
    archive: Dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, int]:
        return dict(turns=self.turns, flagged=self.flagged, attempts=self.attempts,
                    errors=self.errors)


async def _drain(fn, *args) -> int:
    total = 0
    for _ in range(MAX_BATCHES):
        deleted = int(await fn(*args) or 0)
        total += deleted
        if deleted < BATCH:
            break
    return total


async def _archive(bot: Any, repo: Any, result: SweepResult) -> int:
    from shades import archive

    outcome = await archive.archive_due(bot, repo, flagged_age_days=flagged_retention_days())
    result.archive = outcome.as_dict()
    if outcome.errors:
        result.errors += 1
    return outcome.removed


async def sweep(repo: Any, bot: Any = None) -> SweepResult:
    """One pass: expired turns, stale flagged turns, expired attempts.

    With ``bot`` and an archive webhook configured, the turns are archived
    before being deleted (P2-20); ``result.turns`` then counts every turn
    removed from the database by the archive step."""
    result = SweepResult()
    if repo is None:
        return result
    if bot is not None and archive_configured():
        steps = (("turns", lambda: _archive(bot, repo, result)),)
    else:
        steps = (
            ("turns", lambda: _drain(repo.delete_expired_turns, BATCH)),
            ("flagged", lambda: _drain(repo.delete_stale_flagged_turns,
                                       flagged_retention_days(), BATCH)),
        )
    steps += (("attempts", lambda: _drain(repo.delete_expired_attempts, BATCH)),)
    for name, step in steps:
        try:
            setattr(result, name, await step())
        except Exception as exc:  # noqa: BLE001 - each step is independent (rule 13)
            result.errors += 1
            logger.warning("Shades retention step %s failed: %s", name, exc)
    if result.turns or result.flagged or result.attempts:
        logger.info("Shades retention: %s%s", result.as_dict(),
                    f" archive={result.archive}" if result.archive else "")
    return result
