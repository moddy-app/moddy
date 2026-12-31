"""Words typed in the text moderation commands: case references and links, and
the user field of ``/untempban`` (text, for its autocomplete).

Pure functions. The rest of a command line is read by the text adapter
(``actions/adapters/text/parser.py``).
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

_USER = re.compile(r"^<@!?(\d{15,20})>$|^(\d{15,20})$")
_REFERENCE = re.compile(r"^[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{6}$")


def split_first(text: str) -> Tuple[str, str]:
    """``"a  b c"`` -> ``("a", "b c")``. Blank -> ``("", "")``."""
    parts = (text or "").strip().split(None, 1)
    if not parts:
        return "", ""
    return parts[0], parts[1].strip() if len(parts) > 1 else ""


def user_id(token: str) -> Optional[int]:
    """A member mention or a bare id."""
    found = _USER.match((token or "").strip())
    return int(found.group(1) or found.group(2)) if found else None


def reference(token: str) -> Optional[str]:
    """A case reference (6 characters), with or without ``#``."""
    raw = (token or "").strip().lstrip("#").strip("`").upper()
    return raw if _REFERENCE.match(raw) else None


def url(token: str) -> Optional[str]:
    raw = (token or "").strip().strip("<>")
    return raw if re.match(r"^https?://\S+$", raw, re.IGNORECASE) and len(raw) <= 500 else None
