"""The levels of a server: each one starts at an XP its admins chose.

Only the XP of a member is stored; the level is the number of starts already
reached. So level 1 is the lowest start, and changing the levels never has to
rewrite anybody's XP.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Iterable, Tuple

#: Most XP a member can hold, and highest start of a level.
XP_CEILING = 100_000_000

#: The ready-made levels a server can start from: quick first, then slower.
EXAMPLE = (100, 300, 600, 1_000, 2_000, 3_500, 5_000, 8_000, 12_000, 20_000)


@dataclass(frozen=True)
class Progress:
    """Where a member stands inside their level."""

    level: int
    current: int          # XP gained since the level started
    needed: int           # XP the whole level asks for; 0 = no level after it
    at_max: bool = False  # on the last level (never true without any level)

    @property
    def ratio(self) -> float:
        if self.at_max:
            return 1.0
        return self.current / self.needed if self.needed else 0.0


class Scale:
    def __init__(self, starts: Iterable[int] = ()):
        self.starts: Tuple[int, ...] = tuple(sorted(starts))

    @property
    def last(self) -> int:
        """The highest level, 0 when the server has none."""
        return len(self.starts)

    def level_for(self, xp: int) -> int:
        return bisect_right(self.starts, xp)

    def xp_for(self, level: int) -> int:
        """XP at which ``level`` starts; above the last one, the last one's."""
        level = min(level, self.last)
        return self.starts[level - 1] if level > 0 else 0

    def progress(self, xp: int) -> Progress:
        level = self.level_for(xp)
        start = self.xp_for(level)
        if level >= self.last:
            return Progress(level, max(0, xp) - start, 0, at_max=level > 0)
        return Progress(level, max(0, xp) - start, self.starts[level] - start)
