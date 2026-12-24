"""Emojis Moddy uploads to its own application, by name.

The pictures live in ``assets/emojis/<folder>``. The first time one is needed
it is looked up among the application emojis and uploaded when it is not there:
nothing to do by hand, and a redrawn one is replaced by deleting it from the
developer portal.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Dict, Optional, Sequence

import discord

logger = logging.getLogger("moddy.utils.app_emojis")

ASSETS = Path(__file__).resolve().parents[1] / "assets" / "emojis"
RETRY_S = 3600


class AppEmojis:
    """Name -> application emoji, looked up once per process."""

    def __init__(self, bot, folder: str, names: Sequence[str]):
        self.bot, self.folder, self.names = bot, ASSETS / folder, tuple(names)
        self._found: Dict[str, discord.Emoji] = {}
        self._lock = asyncio.Lock()
        self._not_before = 0.0

    async def get(self, name: str) -> Optional[discord.Emoji]:
        """``None`` when Discord refuses: done without, tried again in an hour."""
        if name in self._found:
            return self._found[name]
        async with self._lock:
            if name not in self._found and time.monotonic() >= self._not_before:
                try:
                    await self._load(name)
                except (discord.DiscordException, OSError) as exc:
                    self._not_before = time.monotonic() + RETRY_S
                    logger.warning("Emoji %s unavailable: %s", name, exc)
        return self._found.get(name)

    async def _load(self, name: str) -> None:
        if not self._found:
            for emoji in await self.bot.fetch_application_emojis():
                if emoji.name in self.names:
                    self._found[emoji.name] = emoji
        if name not in self._found:
            path = self.folder / f"{name}.gif"          # animated
            if not path.exists():
                path = path.with_suffix(".png")
            image = await asyncio.to_thread(path.read_bytes)
            self._found[name] = await self.bot.create_application_emoji(name=name, image=image)
