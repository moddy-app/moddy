"""The level-up reactions: four playful emojis, bigger levels getting rarer ones."""

from __future__ import annotations

from utils.app_emojis import ASSETS, AppEmojis

FOLDER = ASSETS / "levels"
NAMES = ("level_up", "level_up_star", "level_up_rocket", "level_up_crown")


def name_for(level: int, max_level: int = 0) -> str:
    """The crown for hundreds and the last level, the rocket for fifties, the
    star for tens, the arrow otherwise."""
    if level % 100 == 0 or (max_level and level >= max_level):
        return "level_up_crown"
    if level % 50 == 0:
        return "level_up_rocket"
    return "level_up_star" if level % 10 == 0 else "level_up"


class LevelUpReactions(AppEmojis):
    def __init__(self, bot):
        super().__init__(bot, "levels", NAMES)
