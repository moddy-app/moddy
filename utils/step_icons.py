"""The checklist icons of a long task: done, running, failed, to do.

One set, round and of the same size, in soft colours that read on both Discord
themes (the ones Brocoli uses). Uploaded to the app from ``assets/emojis/steps``;
until then, or if Discord refuses, Moddy's usual icons are used.
"""

from __future__ import annotations

from utils.app_emojis import AppEmojis
from utils.emojis import DONE, ERROR, LOADING, PENDING

FALLBACK = {"done": DONE, "active": LOADING, "failed": ERROR, "todo": PENDING}
NAMES = {"done": "soft_done", "active": "soft_loading", "failed": "soft_failed", "todo": "soft_todo"}

_markup = dict(FALLBACK)


async def load(bot) -> None:
    """Upload the missing ones. Never raises; free once they are all known."""
    if getattr(bot, "step_emojis", None) is None:
        bot.step_emojis = AppEmojis(bot, "steps", tuple(NAMES.values()))
    for state, name in NAMES.items():
        if _markup[state] == FALLBACK[state]:
            emoji = await bot.step_emojis.get(name)
            if emoji is not None:
                _markup[state] = str(emoji)


def step_line(state: str, label: str) -> str:
    return f"{_markup[state]} {label}"
