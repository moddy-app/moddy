"""Splitting the text of a prefix command into typed values.

Pure functions. Each one takes a single token and answers ``None`` when the
token is not of that kind, so a command can decide whether the word is its
optional argument or already the start of the reason.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import List, Optional, Tuple

_USER = re.compile(r"^<@!?(\d{15,20})>$|^(\d{15,20})$")
_CHANNEL = re.compile(r"^<#(\d{15,20})>$|^(\d{15,20})$")
#: Longest units first: "mo" (month) must win over "m" (minute).
_PIECE = re.compile(r"(\d+)(mois|mo|min|sem|s|m|h|d|j|w|y|a)")
_UNIT_SECONDS = {
    "s": 1, "m": 60, "min": 60, "h": 3600, "d": 86400, "j": 86400,
    "w": 604800, "sem": 604800, "mo": 2592000, "mois": 2592000,
    "y": 31536000, "a": 31536000,
}
_PERMANENT = {"perm", "permanent", "def", "definitif", "définitif"}
#: A sanction never lasts longer than this: beyond, it is permanent in practice.
MAX_SECONDS = 10 * 31536000

_REFERENCE = re.compile(r"^[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{6}$")


def split_first(text: str) -> Tuple[str, str]:
    """``"a  b c"`` -> ``("a", "b c")``. Blank -> ``("", "")``."""
    parts = (text or "").strip().split(None, 1)
    if not parts:
        return "", ""
    return parts[0], parts[1].strip() if len(parts) > 1 else ""


def tokens(text: str) -> List[str]:
    return (text or "").split()


def user_id(token: str) -> Optional[int]:
    """A member mention or a bare id."""
    found = _USER.match((token or "").strip())
    return int(found.group(1) or found.group(2)) if found else None


def channel_id(token: str) -> Optional[int]:
    """A channel mention or a bare id."""
    found = _CHANNEL.match((token or "").strip())
    return int(found.group(1) or found.group(2)) if found else None


def channel_mention(token: str) -> Optional[int]:
    """A channel mention only (where a bare number means something else)."""
    token = (token or "").strip()
    return channel_id(token) if token.startswith("<#") else None


def is_permanent(token: str) -> bool:
    return (token or "").strip().lower() in _PERMANENT


def duration(token: str) -> Optional[timedelta]:
    """``"30m"``, ``"7j"``, ``"1d12h"``, ``"2mo"`` -> a timedelta, else ``None``.

    A unit is required: a bare number stays part of the reason
    (``!ban @x 2 fois le même spam`` must not ban for two hours).
    """
    raw = (token or "").strip().lower()
    if not raw:
        return None
    total, end = 0, 0
    for piece in _PIECE.finditer(raw):
        if piece.start() != end:
            return None
        total += int(piece.group(1)) * _UNIT_SECONDS[piece.group(2)]
        end = piece.end()
    if end != len(raw) or total <= 0:
        return None
    return timedelta(seconds=min(total, MAX_SECONDS))


def reference(token: str) -> Optional[str]:
    """A case reference (6 characters), with or without ``#``."""
    raw = (token or "").strip().lstrip("#").strip("`").upper()
    return raw if _REFERENCE.match(raw) else None


def url(token: str) -> Optional[str]:
    raw = (token or "").strip().strip("<>")
    return raw if re.match(r"^https?://\S+$", raw, re.IGNORECASE) and len(raw) <= 500 else None
