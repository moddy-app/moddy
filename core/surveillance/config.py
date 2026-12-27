"""The stored config of the module (``guilds.data.modules.surveillance``). Pure."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

MAX_STAFF_ROLES = 10
MAX_PING_ROLES = 5

DEFAULT_MAX_DAYS = 30
MAX_DAYS = 90
DEFAULT_RETENTION_DAYS = 30
MAX_RETENTION_DAYS = 90

#: Surveillances running (or paused) at once on one server.
MAX_ACTIVE = 25
REASON_MAX = 500

MODE_PING = "ping"
MODE_FORUM = "forum"


def _id(value: Any):
    return int(value) if str(value or "").isdigit() and int(value) > 0 else None


def _days(value: Any, default: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(number, 1), maximum)


def default_config() -> Dict[str, Any]:
    return {
        "forum_channel_id": None,
        "ping_role_ids": [],
        "staff_role_ids": [],
        "max_duration_days": DEFAULT_MAX_DAYS,
        "retention_days": DEFAULT_RETENTION_DAYS,
    }


def _ids(values: Any, maximum: int) -> List[int]:
    found: List[int] = []
    for value in values if isinstance(values, (list, tuple)) else []:
        number = _id(value)
        if number and number not in found:
            found.append(number)
    return found[:maximum]


def normalize(raw: Any) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    return {
        "forum_channel_id": _id(raw.get("forum_channel_id")),
        "ping_role_ids": _ids(raw.get("ping_role_ids"), MAX_PING_ROLES),
        "staff_role_ids": _ids(raw.get("staff_role_ids"), MAX_STAFF_ROLES),
        "max_duration_days": _days(raw.get("max_duration_days"), DEFAULT_MAX_DAYS, MAX_DAYS),
        "retention_days": _days(raw.get("retention_days"), DEFAULT_RETENTION_DAYS,
                                MAX_RETENTION_DAYS),
    }


def parse_days(text: Optional[str]) -> Optional[int]:
    """``"7"``, ``"7d"``, ``"2w"``, ``"1w3d"`` -> days. Blank -> ``None``.

    Raises ``ValueError`` for anything else, shorter units included: a
    surveillance is counted in days.
    """
    raw = (text or "").strip().lower().replace(" ", "")
    if not raw:
        return None
    if raw.isdigit():
        raw += "d"
    pieces = re.findall(r"(\d+)([dw])", raw)
    if not pieces or "".join(n + u for n, u in pieces) != raw:
        raise ValueError(f"invalid duration: {text!r}")
    days = sum(int(n) * (7 if u == "w" else 1) for n, u in pieces)
    if days < 1:
        raise ValueError(f"invalid duration: {text!r}")
    return days
