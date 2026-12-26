"""Words typed in the text moderation commands: case references and links.

Pure functions. The rest of a command line is read by the text adapter
(``actions/adapters/text/parser.py``).
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

_REFERENCE = re.compile(r"^[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{6}$")


def split_first(text: str) -> Tuple[str, str]:
    """``"a  b c"`` -> ``("a", "b c")``. Blank -> ``("", "")``."""
    parts = (text or "").strip().split(None, 1)
    if not parts:
        return "", ""
    return parts[0], parts[1].strip() if len(parts) > 1 else ""


def reference(token: str) -> Optional[str]:
    """A case reference (6 characters), with or without ``#``."""
    raw = (token or "").strip().lstrip("#").strip("`").upper()
    return raw if _REFERENCE.match(raw) else None


def url(token: str) -> Optional[str]:
    raw = (token or "").strip().strip("<>")
    return raw if re.match(r"^https?://\S+$", raw, re.IGNORECASE) and len(raw) <= 500 else None
