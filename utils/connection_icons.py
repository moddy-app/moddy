"""The signal bars of ``/ping``: three green, two amber or a single red one.

Coloured, readable on both themes: no ``_dark`` twin. Uploaded to the app from
``assets/emojis/connection``; until then, or if Discord refuses, the usual ping icon is
shown. A redrawn icon needs a new name: an uploaded one is never replaced.
"""

from __future__ import annotations

from typing import Dict

from utils.app_emojis import AppEmojis
from utils.emojis import NETWORK_PING

NAMES = {"good": "connection_good", "fair": "connection_fair", "poor": "connection_poor"}

_markup: Dict[str, str] = {}


async def load(bot) -> None:
    """Upload the missing ones. Never raises."""
    app = AppEmojis(bot, "connection", tuple(NAMES.values()))
    for level, name in NAMES.items():
        emoji = await app.get(name)
        if emoji is not None:
            _markup[level] = str(emoji)


def icon(level: str) -> str:
    return _markup.get(level, NETWORK_PING)
