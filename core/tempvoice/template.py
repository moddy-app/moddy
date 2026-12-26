"""Channel names: the server's template, and what a member types.

A template is plain text with ``{placeholders}``. It is filled in a **single
pass**, so a display name that itself contains ``{count}`` is shown as written
and never expanded. The result is cleaned the way Discord will clean it anyway
(no line breaks, no direction-control characters, at most 100 characters), so
what is stored is what the channel is called.
"""

from __future__ import annotations

import re
from typing import Dict

MAX_CHANNEL_NAME = 100

#: ``{placeholder}`` -> what it stands for, in the order /config lists them.
PLACEHOLDERS = ("user", "username", "count")

_PLACEHOLDER = re.compile(r"\{(user|username|display_name|count|number)\}")
# C0/C1 controls, zero-width characters and the bidirectional overrides that let
# a name display backwards.
_INVISIBLE = re.compile(
    "[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")

_ALIASES = {"display_name": "user", "number": "count"}


def clean_name(text: str, limit: int = MAX_CHANNEL_NAME) -> str:
    """A channel name Discord will accept, or ``""`` when nothing is left."""
    text = _INVISIBLE.sub("", str(text or ""))
    text = " ".join(text.split())
    return text[:limit].strip()


def resolve_name(template: str, *, display_name: str, username: str, count: int,
                 fallback: str = "") -> str:
    """The channel name for one member.

    ``{user}`` is the display name, ``{username}`` the account name and
    ``{count}`` how many temporary channels the server has right now (this one
    included). An empty result falls back to the account name, then to
    ``fallback``.
    """
    values: Dict[str, str] = {
        "user": display_name or username,
        "username": username,
        "count": str(count),
    }

    def fill(match: "re.Match[str]") -> str:
        key = _ALIASES.get(match.group(1), match.group(1))
        return values[key]

    name = clean_name(_PLACEHOLDER.sub(fill, template or "{user}"))
    return name or clean_name(username) or clean_name(fallback) or "voice"


def fit_name(prefix: str, name: str, limit: int = MAX_CHANNEL_NAME) -> str:
    """``prefix + name`` cut to Discord's limit, the prefix kept whole."""
    prefix = clean_name(prefix, limit)
    room = max(0, limit - len(prefix) - 1)
    return clean_name(f"{prefix} {name[:room]}", limit)
