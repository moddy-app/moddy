"""Automatic deletion of Shades records (PLAN §9.6, part 1).

Part 1 **deletes**: turns are kept a few days (``SHADES_TURN_RETENTION_DAYS``,
default 5, set on each row as ``expires_at``), flagged turns until the team
handles them but at most ``SHADES_FLAGGED_RETENTION_DAYS`` (default 30), and
attempts until their own ``expires_at``. The Discord archive before deletion
is P2-20.

:func:`sweep` runs from ``cogs/shades.py`` every hour, in bounded batches;
every step is guarded so one failure never stops the others nor the loop.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Dict

logger = logging.getLogger("moddy.shades.retention")

BATCH = 1000
MAX_BATCHES = 20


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


async def sweep(repo: Any) -> SweepResult:
    """One pass: expired turns, stale flagged turns, expired attempts."""
    result = SweepResult()
    if repo is None:
        return result
    steps = (
        ("turns", lambda: _drain(repo.delete_expired_turns, BATCH)),
        ("flagged", lambda: _drain(repo.delete_stale_flagged_turns, flagged_retention_days(),
                                   BATCH)),
        ("attempts", lambda: _drain(repo.delete_expired_attempts, BATCH)),
    )
    for name, step in steps:
        try:
            setattr(result, name, await step())
        except Exception as exc:  # noqa: BLE001 - each step is independent (rule 13)
            result.errors += 1
            logger.warning("Shades retention step %s failed: %s", name, exc)
    if result.turns or result.flagged or result.attempts:
        logger.info("Shades retention: %s", result.as_dict())
    return result
