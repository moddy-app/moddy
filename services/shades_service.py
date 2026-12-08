"""Shades conversation entry point (PLAN §4.6).

P1-03 only wires the call: :func:`on_wake` is what ``cogs/shades.py`` spawns
when a perceived message wakes the shade. It logs and returns. P1-04
(conversation engine) replaces the body; the signature is the contract.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("moddy.shades.service")


async def on_wake(bot, perceived, signal) -> None:
    """The shade was called by ``perceived`` (a ``PerceivedMessage``).

    ``signal`` is a ``shades.wake.WakeSignal``. Runs in the background
    (``bot.spawn``): the listener never waits for it.
    """
    logger.debug(
        "shades wake: guild=%s channel=%s message=%s kind=%s strength=%s",
        perceived.guild_id, perceived.channel_id, perceived.message_id,
        signal.kind, signal.strength,
    )
