"""Counting game rules: the stored config and what a message is worth.

Pure: no Discord, no database. See docs/features/COUNTING.md.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

MAX_MILESTONES = 10
#: Most numbers one member must have counted to earn a role.
MAX_MILESTONE = 1_000_000
#: Highest count or record that may be set by hand.
MAX_COUNT = 10 ** 12
#: Longer than this is not a count, whatever it is made of.
_MAX_DIGITS = 15


def default_config() -> Dict[str, Any]:
    return {"channel_id": None, "milestones": []}


def _as_id(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _milestones(raw: Any) -> List[Dict[str, int]]:
    """One role per threshold, lowest first. Malformed entries are dropped."""
    found: Dict[int, int] = {}
    for entry in raw if isinstance(raw, list) else ():
        if not isinstance(entry, dict):
            continue
        count, role_id = _as_id(entry.get("count")), _as_id(entry.get("role_id"))
        if count and role_id and count <= MAX_MILESTONE:
            found[count] = role_id
    return [{"count": c, "role_id": r} for c, r in sorted(found.items())][:MAX_MILESTONES]


def normalize(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A stored config of any age or shape -> every setting, with a safe value."""
    config = config or {}
    return {
        "channel_id": _as_id(config.get("channel_id")),
        "milestones": _milestones(config.get("milestones")),
    }


def parse_number(content: Optional[str]) -> Optional[int]:
    """The number a message counts, or None when it is ordinary talk.

    Only plain ASCII digits: ``12``, not ``12!``, ``1 000`` or ``١٢``.
    """
    text = (content or "").strip()
    if not 0 < len(text) <= _MAX_DIGITS or not (text.isascii() and text.isdigit()):
        return None
    return int(text)


def is_next(current: int, last_user_id: Optional[int], user_id: int, number: int) -> bool:
    """Whether this message counts: the next number, written by someone else."""
    return number == current + 1 and last_user_id != user_id
