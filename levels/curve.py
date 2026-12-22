"""The level curve.

Going from level ``n`` to ``n + 1`` costs ``100 + 60 * n`` XP: every level
asks a little more than the previous one, always by the same step, so the
first levels come fast and the high ones stay reachable. The total is a plain
quadratic (``30 n² + 70 n``), which makes both directions exact and instant.

Only the XP is stored; a level is always computed from it. In SQL::

    floor((-70 + sqrt(4900 + 120 * xp)) / 60)
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isqrt

BASE = 100
STEP = 60

#: Highest level a server can set as its limit, reward or staff edit.
LEVEL_CEILING = 1000


def total_xp(level: int) -> int:
    """XP needed to reach ``level`` from zero."""
    if level <= 0:
        return 0
    return BASE * level + STEP * level * (level - 1) // 2


def level_for(xp: int) -> int:
    """The level a member with ``xp`` has."""
    if xp <= 0:
        return 0
    linear = BASE - STEP // 2
    # Integer square root: no float, so no wrong level at a boundary.
    level = (isqrt(linear * linear + 2 * STEP * xp) - linear) // STEP
    while total_xp(level + 1) <= xp:
        level += 1
    while level > 0 and total_xp(level) > xp:
        level -= 1
    return level


#: Nobody goes above the ceiling: the last XP before the level after it.
XP_CEILING = total_xp(LEVEL_CEILING + 1) - 1


def xp_cap(max_level: int = 0) -> int:
    """Most XP a member can hold when levels stop at ``max_level`` (0 = no limit)."""
    if max_level and max_level > 0:
        return min(total_xp(max_level), XP_CEILING)
    return XP_CEILING


@dataclass(frozen=True)
class Progress:
    """Where a member stands inside their level."""

    level: int
    current: int      # XP gained since the level started
    needed: int       # XP the whole level asks for

    @property
    def ratio(self) -> float:
        return self.current / self.needed if self.needed else 0.0


def progress(xp: int) -> Progress:
    level = level_for(xp)
    start = total_xp(level)
    return Progress(level, max(0, xp) - start, total_xp(level + 1) - start)

