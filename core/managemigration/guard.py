"""Two facts every part of Moddy may ask about a transfer (no Discord, no DB).

* Which servers are being imported right now: nothing is announced, logged or
  sent about what the import itself does (``is_importing``).
* Until when a transfer can be cancelled.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterator, Optional

#: 15 January 2027 included, Paris time (CET, UTC+1 in January).
CANCEL_UNTIL = datetime(2027, 1, 15, 23, 59, 59, tzinfo=timezone(timedelta(hours=1)))

_importing: Dict[int, int] = {}


def is_importing(guild_id: Optional[int]) -> bool:
    return guild_id in _importing


@contextmanager
def importing(guild_id: int) -> Iterator[None]:
    _importing[guild_id] = _importing.get(guild_id, 0) + 1
    try:
        yield
    finally:
        _importing[guild_id] -= 1
        if not _importing[guild_id]:
            del _importing[guild_id]


def cancel_deadline() -> datetime:
    """:data:`CANCEL_UNTIL`, or ``MANAGE_MIGRATION_CANCEL_UNTIL`` (ISO date)."""
    raw = (os.getenv("MANAGE_MIGRATION_CANCEL_UNTIL") or "").strip()
    if raw:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=CANCEL_UNTIL.tzinfo)
        except ValueError:
            pass
    return CANCEL_UNTIL


def cancel_open(now: Optional[datetime] = None) -> bool:
    return (now or datetime.now(timezone.utc)) <= cancel_deadline()
