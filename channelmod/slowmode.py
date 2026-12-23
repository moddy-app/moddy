"""``/slowmode`` — the pure rules.

No Discord, no database. The Discord side is ``services/channel_slowmode_service.py``.

A slowmode is a number of seconds between 0 (off) and 6 hours, the range
Discord's ``rate_limit_per_user`` accepts. Any integer in that range is valid,
not only the presets of the Discord UI.
"""

from __future__ import annotations

import re
from typing import Optional

MAX_SLOWMODE = 21600  # 6 hours, Discord's limit

_PIECE_RE = re.compile(r"(\d+)\s*([smhdw])", re.IGNORECASE)
# d / w are understood only to be refused with the right message (> 6 h).
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_OFF_WORDS = {"off", "none", "no", "non", "aucun", "stop"}


class SlowmodeError(ValueError):
    """A refused value. ``code`` is ``invalid`` or ``too_long``."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def parse_delay(text: Optional[str]) -> int:
    """``"30"``, ``"30s"``, ``"5m"``, ``"1h30m"``, ``"0"`` / ``"off"`` -> seconds.

    A bare number is **seconds** (what the Discord UI shows). Raises
    :class:`SlowmodeError`: ``too_long`` above 6 hours, ``invalid`` for anything
    that is not a duration (including a negative number).
    """
    raw = (text or "").strip().lower()
    if not raw:
        raise SlowmodeError("invalid")
    if raw in _OFF_WORDS:
        return 0
    if raw.isdigit():
        seconds = int(raw)
    else:
        matches = list(_PIECE_RE.finditer(raw))
        if not matches or _PIECE_RE.sub("", raw).strip():
            raise SlowmodeError("invalid")
        seconds = sum(int(m.group(1)) * _UNIT_SECONDS[m.group(2).lower()] for m in matches)
    if seconds > MAX_SLOWMODE:
        raise SlowmodeError("too_long")
    return seconds


def format_delay(seconds: int) -> str:
    """``5400`` -> ``"1h 30m"``, ``45`` -> ``"45s"``, ``0`` -> ``"0s"``."""
    seconds = max(0, int(seconds))
    if seconds == 0:
        return "0s"
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts = []
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if secs:
        parts.append(f"{secs}s")
    return " ".join(parts)
