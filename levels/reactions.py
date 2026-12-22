"""The level-up reactions: four playful emojis, bigger levels getting rarer ones.

The pictures live in ``assets/emojis/levels`` and belong to Moddy's
application. The first time one is needed Moddy looks it up by name among its
application emojis and uploads it when it is not there: nothing to do by hand,
and a redrawn one is replaced by deleting it from the developer portal.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Dict, Optional

import discord

logger = logging.getLogger("moddy.levels.reactions")

FOLDER = Path(__file__).resolve().parents[1] / "assets" / "emojis" / "levels"
NAMES = ("level_up", "level_up_star", "level_up_rocket", "level_up_crown")
RETRY_S = 3600


def name_for(level: int, max_level: int = 0) -> str:
    """The crown for hundreds and the last level, the rocket for fifties, the
    star for tens, the arrow otherwise."""
    if level % 100 == 0 or (max_level and level >= max_level):
        return "level_up_crown"
    if level % 50 == 0:
        return "level_up_rocket"
    return "level_up_star" if level % 10 == 0 else "level_up"


class LevelUpReactions:
    """Name -> application emoji, looked up once per process."""

    def __init__(self, bot):
        self.bot = bot
        self._found: Dict[str, discord.Emoji] = {}
        self._lock = asyncio.Lock()
        self._not_before = 0.0

    async def get(self, name: str) -> Optional[discord.Emoji]:
        """``None`` when Discord refuses: no reaction, tried again in an hour."""
        if name in self._found:
            return self._found[name]
        async with self._lock:
            if name not in self._found and time.monotonic() >= self._not_before:
                try:
                    await self._load(name)
                except (discord.DiscordException, OSError) as exc:
                    self._not_before = time.monotonic() + RETRY_S
                    logger.warning("Level-up emoji %s unavailable: %s", name, exc)
        return self._found.get(name)

    async def _load(self, name: str) -> None:
        if not self._found:
            for emoji in await self.bot.fetch_application_emojis():
                if emoji.name in NAMES:
                    self._found[emoji.name] = emoji
        if name not in self._found:
            image = await asyncio.to_thread((FOLDER / f"{name}.png").read_bytes)
            self._found[name] = await self.bot.create_application_emoji(name=name, image=image)
