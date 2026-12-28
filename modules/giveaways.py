"""
Giveaways module — who may run them and whether winners are told by DM.

The pieces:

- ``core/giveaways/rules.py``        — duration, conditions, chances, draw
- ``db/repositories/giveaways.py``   — giveaways, entries, messages sent
- ``services/giveaway_service.py``   — create, join, draw, announce, reroll
- ``services/giveaway_actions.py``   — what a person can do
- ``cogs/giveaways.py``              — ``/giveaway``, the sweeper, message counting
- ``utils/giveaway_views.py``        — the cards
- ``modules/configs/giveaways_config.py`` — the /config panel

A giveaway already posted goes on to its draw whatever happens to the module:
pausing it only stops new ones. See docs/features/GIVEAWAYS.md.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from modules.config_schema import Snowflake
from modules.module_manager import APP_KEY, STATE_KEY, ModuleBase
from utils.emojis import GIFT
from utils.i18n import t

MODULE_ID = "giveaways"

MAX_MANAGER_ROLES = 3

#: What a giveaway channel needs: post the card, edit it, announce the winners.
CHANNEL_PERMISSIONS = ["view_channel", "send_messages", "read_message_history"]


def default_config() -> Dict[str, Any]:
    return {"manager_role_ids": [], "dm_winners": True}


def normalize(stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    stored = stored or {}
    roles = stored.get("manager_role_ids")
    roles = [r for r in roles if isinstance(r, int)] if isinstance(roles, list) else []
    return {"manager_role_ids": list(dict.fromkeys(roles))[:MAX_MANAGER_ROLES],
            "dm_winners": bool(stored.get("dm_winners", True))}


class GiveawaysSchema(BaseModel):
    """The stored config, for the dashboard and the shades."""

    model_config = ConfigDict(extra="allow")

    manager_role_ids: List[Snowflake] = Field(
        default_factory=list, max_length=MAX_MANAGER_ROLES,
        description="Roles that may run giveaways, besides Manage Server.")
    dm_winners: bool = Field(True, description="Send every winner a private message.")


class GiveawaysModule(ModuleBase):
    MODULE_ID = MODULE_ID
    MODULE_NAME = "Giveaways"
    MODULE_DESCRIPTION = "Prizes drawn among the members who entered"
    MODULE_EMOJI = GIFT
    MODULE_ORDER = 92
    CONFIG_SCHEMA = GiveawaysSchema
    CONFIG_DELETABLE = True
    # Channel permissions are checked in the channel each giveaway is posted in.
    REQUIRED_BOT_PERMISSIONS: List[str] = []

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.settings: Dict[str, Any] = default_config()

    def get_default_config(self) -> Dict[str, Any]:
        return default_config()

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        merged = dict(stored or {})
        merged.pop(STATE_KEY, None)
        merged.pop(APP_KEY, None)
        merged.update(normalize(stored))
        return merged

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        self.config = config_data or {}
        self.settings = normalize(self.config)
        self.enabled = bool(set(self.config) - {STATE_KEY, APP_KEY})
        return True

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        from utils.guild_language import guild_locale

        raw = config_data.get("manager_role_ids") or []
        if not isinstance(raw, list) or len(raw) > MAX_MANAGER_ROLES:
            locale = await guild_locale(self.bot, self.guild_id)
            return False, t("modules.giveaways.errors.invalid", locale=locale)
        return True, None

    def can_manage(self, member: Any) -> bool:
        """Who may create, end, reroll, pause and delete giveaways."""
        perms = getattr(member, "guild_permissions", None)
        if perms is None:   # not a member of this server
            return False
        if perms.manage_guild:
            return True
        allowed = set(self.settings["manager_role_ids"])
        return any(role.id in allowed for role in getattr(member, "roles", ()))
