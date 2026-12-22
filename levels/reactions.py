"""The level-up reactions: four playful emojis, higher levels getting rarer ones."""

from __future__ import annotations

from utils.app_emojis import ASSETS, AppEmojis

FOLDER = ASSETS / "levels"
NAMES = ("level_up", "level_up_star", "level_up_rocket", "level_up_crown")


def name_for(level: int, last: int) -> str:
    """The crown for the last level, the rocket for the last quarter, the star
    from halfway, the arrow before."""
    if level >= last:
        return "level_up_crown"
    if level * 4 >= last * 3:
        return "level_up_rocket"
    return "level_up_star" if level * 2 >= last else "level_up"


class LevelUpReactions(AppEmojis):
    def __init__(self, bot):
        super().__init__(bot, "levels", NAMES)
