"""The built-in shade: Moddy itself (PLAN §2.1).

In part 1 Moddy is the only shade. Its identity is fixed here (not in the
database): it is global, present wherever Shades is enabled, and its official
personality cannot be edited by a server. The personality sheet itself arrives
with P2-08; part 1 only needs the identity the wake-up detection reads (P1-03).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

#: Id stored in ``guilds.data.modules.shades.shade_id`` for Moddy.
MODDY_SHADE_ID = "moddy"


@dataclass(frozen=True)
class BuiltinShade:
    """Identity of a shade shipped with Moddy."""

    id: str
    name: str
    #: Default aliases the wake-up detection matches (case/accent insensitive,
    #: whole word — PLAN §4.1). The name itself is always matched too.
    aliases: Tuple[str, ...] = ()

    def wake_names(self) -> Tuple[str, ...]:
        """Name + aliases, deduplicated case-insensitively, name first."""
        seen, out = set(), []
        for value in (self.name, *self.aliases):
            key = value.casefold()
            if value and key not in seen:
                seen.add(key)
                out.append(value)
        return tuple(out)


MODDY = BuiltinShade(id=MODDY_SHADE_ID, name="Moddy", aliases=())

#: Every built-in shade by id. Part 1: Moddy only.
BUILTIN_SHADES = {MODDY.id: MODDY}


def get_builtin(shade_id: str) -> BuiltinShade:
    """The built-in shade ``shade_id``; Moddy for anything unknown (part 1)."""
    return BUILTIN_SHADES.get(shade_id, MODDY)
