"""``/config`` → Shades → Blocked members (PLAN §8.7 a).

Lists the blocks in force posed for this server (by its moderators, or
automatically by the code) with one "Lift" button each. The Moddy team's
global blocks are not listed: a server cannot lift them.

Persistent (rule 8): the screen's back button is a stable custom id
(``moddy:shades:blocks:back``); each lift button is a
:class:`discord.ui.DynamicItem` carrying the member id
(``moddy:shades:block:<user_id>:lift``) and re-checks Manage Server on every
click. Registered in ``utils/persistent_views.py``.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from modules.configs._common import ack, check_guild_perms, crumb, show
from shades import blocks
from utils.emojis import BACK, DONE, MODDY_SQUARE_MIN
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.shades_blocks_config")

_CID_BACK = "moddy:shades:blocks:back"
#: Rows shown (Discord caps a message's components; the rest is counted).
MAX_ROWS = 10


def _tc(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.blocks.{key}", locale=locale, **kwargs)


def _line(row: Dict[str, Any], locale: str) -> str:
    expires = row.get("expires_at")
    until = (f"<t:{int(expires.timestamp())}:R>" if expires is not None
             else _tc("permanent", locale))
    source = _tc(f"source.{row.get('source') or 'guild'}", locale)
    reason = row.get("reason")
    text = f"<@{row['user_id']}> (`{row['user_id']}`) — {source} — {until}"
    if reason:
        text += f"\n-# {discord.utils.escape_markdown(str(reason))[:200]}"
    return text


class ShadesLiftButton(ui.DynamicItem[ui.Button],
                       template=r"moddy:shades:block:(?P<user>\d{1,22}):lift"):
    """Lift this server's blocks of one member (never a team block)."""

    def __init__(self, user_id: int, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=_tc("lift", locale), style=discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(DONE),
            custom_id=f"moddy:shades:block:{user_id}:lift"))
        self.user_id = user_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: "re.Match"):
        return cls(int(match["user"]))

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from cogs.shades_commands import do_unblock

        locale = i18n.get_user_locale(interaction)
        result = await do_unblock(interaction.client, interaction.guild, interaction.user,
                                  user_id=self.user_id)
        if result.error:
            await interaction.followup.send(t("shades.commands.failed", locale=locale),
                                            ephemeral=True)
        await show(interaction, await ShadesBlocksView.build(interaction.client,
                                                             interaction.guild_id, locale))


class ShadesBlocksView(BaseView):
    """Blocked members screen. Persistent: yes (back button + dynamic lifts)."""

    __persistent__ = True

    def __init__(self, rows: Optional[List[Dict[str, Any]]] = None, locale: str = "en-US",
                 *, total: int = 0, shell: bool = True):
        super().__init__()  # timeout=None
        self.locale = locale
        rows = list(rows or [])
        container = ui.Container()
        container.add_item(crumb(locale, "shades"))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_tc('title', locale)}"))
        container.add_item(ui.TextDisplay(_tc("description", locale)))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        if not rows and not shell:
            container.add_item(ui.TextDisplay(f"-# {_tc('empty', locale)}"))
        for row in rows[:MAX_ROWS]:
            container.add_item(ui.Section(ui.TextDisplay(_line(row, locale)),
                                          accessory=ShadesLiftButton(row["user_id"], locale)))
        if total > MAX_ROWS:
            container.add_item(ui.TextDisplay(f"-# {_tc('more', locale, count=total - MAX_ROWS)}"))
        container.add_item(ui.TextDisplay(f"-# {_tc('hint', locale)}"))
        self.add_item(container)

        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=_CID_BACK)
        back.callback = self.on_back
        self.add_item(ui.ActionRow(back))

    @classmethod
    async def build(cls, bot, guild_id: int, locale: str) -> "ShadesBlocksView":
        rows = await blocks.list_guild_blocks(bot, guild_id, limit=50)
        # One line per member (a member can have an automatic and a manual block).
        by_user: Dict[int, Dict[str, Any]] = {}
        for row in rows:
            by_user.setdefault(row["user_id"], row)
        unique = list(by_user.values())
        return cls(unique, locale, total=len(unique), shell=False)

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        from modules.configs.shades_config import ShadesConfigView

        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, "shades")
        await show(interaction, ShadesConfigView(bot, interaction.guild_id, interaction.user.id,
                                                 i18n.get_user_locale(interaction),
                                                 current_config=saved))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())
        bot.add_dynamic_items(ShadesLiftButton)
