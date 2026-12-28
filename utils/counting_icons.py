"""The calendar in front of everything the counting game does by week.

Uploaded to the app from ``assets/emojis/counting``, with its ``_dark`` twin for
the light theme. Until then, or if Discord refuses, the line goes without an
icon. Read it when the message is built, never at import time.
"""

from __future__ import annotations

from typing import Callable

from utils import emojis
from utils.app_emojis import AppEmojis

NAME = "calendar_month"
_found = ""


def use(found: Callable[[str], object]) -> None:
    """Put the uploaded icon in place, ``found`` giving the emoji of a name (or ``None``)."""
    global _found
    white, dark = found(NAME), found(f"{NAME}_dark")
    if white is None:
        return
    _found = str(white)
    if dark is not None:
        emojis.LIGHT_TO_DARK[white.id] = (dark.name, dark.id)


async def load(bot) -> None:
    """Upload it when it is missing. Never raises."""
    names = (NAME, f"{NAME}_dark")
    app = AppEmojis(bot, "counting", names)
    uploaded = {name: await app.get(name) for name in names}
    use(uploaded.get)


def week_icon() -> str:
    """The icon followed by a space, or nothing."""
    return f"{_found} " if _found else ""
