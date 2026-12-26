"""The dots next to the button colours in a form: blue, grey, green, red.

The colours of Discord's own buttons, readable on both themes. Uploaded to the app
from ``assets/emojis/buttons``; until then, or if Discord refuses, the options show
their name alone. A redrawn icon needs a new name: an uploaded one is never replaced.
"""

from __future__ import annotations

from typing import Dict, Optional

from utils.app_emojis import AppEmojis

NAMES = {"primary": "button_blue", "secondary": "button_grey",
         "success": "button_green", "danger": "button_red"}

_markup: Dict[str, str] = {}


async def load(bot) -> None:
    """Upload the missing ones. Never raises; free once they are all known."""
    emojis = AppEmojis(bot, "buttons", tuple(NAMES.values()))
    for style, name in NAMES.items():
        if style not in _markup:
            emoji = await emojis.get(name)
            if emoji is not None:
                _markup[style] = str(emoji)


def color_icon(style: str) -> Optional[str]:
    return _markup.get(style)
