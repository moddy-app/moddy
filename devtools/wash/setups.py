"""How each module is configured before a wash, and which commands are its own.

A module without an entry starts unconfigured: the washers set it up themselves
from ``/config``, which already covers its screens. Adding an entry makes the
wash reach what the module does once it runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Tuple

from devtools.fakediscord import world as w


@dataclass(frozen=True)
class Setup:
    config: Callable[[], Dict[str, Any]] = dict
    #: First word of the module's commands.
    commands: Tuple[str, ...] = ()
    #: What people write in the channels, on top of ordinary talk.
    messages: Tuple[str, ...] = ()


def _tickets() -> Dict[str, Any]:
    support = {str(w.ROLE_SUPPORT): ["view", "close", "claim", "staff_thread", "participants",
                                     "rename", "move", "stats"],
               str(w.ROLE_MOD): ["admin"]}

    def category(ident: str, name: str, **more: Any) -> Dict[str, Any]:
        return {"id": ident, "name": name, "discord_category_id": int(w.OPEN_CAT),
                "permissions": support, "ping_role_ids": [int(w.ROLE_SUPPORT)],
                "max_open_per_user": 3, "enabled": True, **more}

    return {
        "panels": [
            {"id": "p_buttons", "name": "Accueil", "channel_id": int(w.WELCOME), "style": "buttons",
             "enabled": True, "categories": [
                 category("c_help", "Aide", description="Une question"),
                 category("c_vip", "VIP", allowed_role_ids=[int(w.ROLE_VIP)], claim_lock=True,
                          buttons=["close", "claim", "escalate", "staff_thread", "participants",
                                   "nudge", "close_request"])]},
            {"id": "p_menu", "name": "Menu", "channel_id": int(w.GENERAL), "style": "select",
             "enabled": True, "categories": [
                 category("c_shop", "Boutique", discord_category_id=int(w.ARCHIVE_CAT)),
                 category("c_bare", "Sans bouton", buttons=[], permissions={})]}],
        "modmail": {"enabled": True, "channel_id": int(w.GENERAL), "categories": [
            category("c_mail", "Par message")]},
        "settings": {"log_channel_id": int(w.LOGS), "transcripts_enabled": True,
                     "rating_enabled": True, "closure_detection_enabled": True},
    }


SETUPS: Dict[str, Setup] = {
    "tickets": Setup(_tickets, ("ticket",), ("merci c'est bon !", "Bonjour, il y a quelqu'un ?")),
    # Unconfigured at first: only their commands are declared.
    "adaptive_slowmode": Setup(commands=("slowmode",)),
    "altguard": Setup(commands=("altguard",)),
    "economy": Setup(commands=("balance", "daily", "shop", "economy", "economy-staff", "leaderboard")),
    "levels": Setup(commands=("level", "levels", "leaderboard")),
    "music_links": Setup(commands=("music",)),
    "recruitment": Setup(commands=("recruitment",)),
    "sanction_appeals": Setup(commands=("ban", "kick", "mute", "warn")),
    "staff": Setup(commands=("staff", "rank", "derank", "absence")),
    "surveillance": Setup(commands=("surveillance",)),
}


def setup_of(module_id: str) -> Setup:
    return SETUPS.get(module_id) or Setup()
