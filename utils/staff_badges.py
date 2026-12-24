"""The badge of each internal staff role, uploaded from ``assets/emojis/staff``.

They are Moddy's own application emojis (``utils/app_emojis.py``), so every bot
(production or test) gets its copy without any id to configure.
"""

from __future__ import annotations

import logging
from typing import Dict

from utils.app_emojis import AppEmojis

logger = logging.getLogger("moddy.utils.staff_badges")

# Staff role value -> badge file name. Supervisors wear their department's badge.
ROLE_BADGE_NAMES: Dict[str, str] = {
    "Admin": "badge_nova",
    "Manager": "badge_orion",
    "Supervisor_Mod": "badge_pixel",
    "Moderator": "badge_pixel",
    "Supervisor_Sup": "badge_lune",
    "Support": "badge_lune",
    "Dev": "badge_kernel",
    "Supervisor_Com": "badge_echo",
    "Communication": "badge_echo",
    "Tester": "badge_glitch",
    "Docs": "badge_plume",
    "Compliance": "badge_atlas",
    "Recruit": "badge_recru",
    "Team": "badge_zephyr",
}

# Staff user attributes -> the role whose badge they show (/user).
ATTRIBUTE_ROLES: Dict[str, str] = {
    "TEAM": "Team",
    "SUPPORT": "Support",
    "DEVELOPER": "Dev",
    "MODDYTEAM": "Team",
    "MANAGER": "Manager",
    "SUPERVISOR": "Team",
    "SUPPORT_SUPERVISOR": "Supervisor_Sup",
    "COMMUNICATION_SUPERVISOR": "Supervisor_Com",
    "MOD_SUPERVISOR": "Supervisor_Mod",
    "MODERATOR": "Moderator",
    "COMMUNICATION": "Communication",
    "SUPPORTAGENT": "Support",
}

_loaded: Dict[str, str] = {}


async def load(bot) -> None:
    """Looks every badge up once, uploading the missing ones. Never raises."""
    emojis = AppEmojis(bot, "staff", sorted(set(ROLE_BADGE_NAMES.values())))
    for name in emojis.names:
        emoji = await emojis.get(name)
        if emoji is not None:
            _loaded[name] = str(emoji)


def role_badge(role_value: str) -> str:
    """The badge emoji of a staff role ("" when unknown or not loaded)."""
    return _loaded.get(ROLE_BADGE_NAMES.get(role_value, ""), "")


def team_badge() -> str:
    """The badge of the Moddy team as a whole (staff card titles)."""
    return role_badge("Team")
