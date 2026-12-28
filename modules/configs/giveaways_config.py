"""
Configuration UI for the Giveaways module: who may run them, and whether the
winners are told by private message.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from modules.configs._common import (
    ack,
    check_guild_perms,
    config_state,
    crumb,
    module_manage_button,
    open_main_config,
    say,
    show,
    state_accent,
)
from modules.giveaways import MAX_MANAGER_ROLES, MODULE_ID, default_config, normalize
from utils.emojis import BACK, GIFT, SAVE, UNDONE
from utils.i18n import i18n, t

_CID = "moddy:giveaways:config"
_P = "modules.giveaways.config"


class GiveawaysConfigView(BaseView):
    """Giveaways configuration panel. Nothing saved yet: Save turns the module on.

    Persistent: yes. Auth: Manage Server, re-checked on every click.
    """

    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None,
                 user_id: Optional[int] = None, locale: str = "en-US",
                 current_config: Optional[Dict[str, Any]] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.locale = locale
        self.has_existing_config = bool(current_config)
        self.current_config = {**default_config(), **(current_config or {})}
        self.working_config = dict(self.current_config)
        self.has_changes = False
        self._build_view()

    def _text(self, key: str, **values) -> str:
        return t(f"{_P}.{key}", locale=self.locale, **values)

    def _heading(self, key: str) -> ui.TextDisplay:
        return ui.TextDisplay(
            f"**{self._text(f'{key}.title')}**\n-# {self._text(f'{key}.description')}")

    def _build_view(self):
        self.clear_items()
        is_shell = self.bot is None
        settings = normalize(self.working_config)
        state = config_state(self.current_config) if self.has_existing_config else None

        container = ui.Container(accent_colour=state_accent(state))
        container.add_item(crumb(self.locale, MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {GIFT} {self._text('title')}"))
        container.add_item(ui.TextDisplay(self._text("description")))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        roles = ui.RoleSelect(
            min_values=0, max_values=MAX_MANAGER_ROLES,
            placeholder=self._text("managers.placeholder"), custom_id=f"{_CID}:managers")
        roles.default_values = [discord.Object(id=r) for r in settings["manager_role_ids"]]
        roles.callback = self.on_managers
        container.add_item(self._heading("managers"))
        container.add_item(ui.ActionRow(roles))

        dm = ui.Select(custom_id=f"{_CID}:dm", options=[
            discord.SelectOption(
                value=value, default=(value == "yes") == settings["dm_winners"],
                label=self._text(f"dm.{value}"))
            for value in ("yes", "no")])
        dm.callback = self.on_dm
        container.add_item(self._heading("dm"))
        container.add_item(ui.ActionRow(dm))

        self.add_item(container)
        self._add_action_buttons(is_shell)

    def _add_action_buttons(self, is_shell: bool):
        row = ui.ActionRow()

        back = ui.Button(
            emoji=discord.PartialEmoji.from_str(BACK),
            label=t("modules.config.buttons.back", locale=self.locale),
            style=discord.ButtonStyle.secondary, custom_id=f"{_CID}:back",
            disabled=self.has_changes)
        back.callback = self.on_back
        row.add_item(back)

        if self.has_changes or not self.has_existing_config or is_shell:
            save = ui.Button(
                emoji=discord.PartialEmoji.from_str(SAVE),
                label=t("modules.config.buttons.save", locale=self.locale),
                style=discord.ButtonStyle.success, custom_id=f"{_CID}:save")
            save.callback = self.on_save
            row.add_item(save)
        if self.has_changes or is_shell:
            cancel = ui.Button(
                emoji=discord.PartialEmoji.from_str(UNDONE),
                label=t("modules.config.buttons.cancel", locale=self.locale),
                style=discord.ButtonStyle.danger, custom_id=f"{_CID}:cancel")
            cancel.callback = self.on_cancel
            row.add_item(cancel)

        if not self.has_changes and self.has_existing_config:
            row.add_item(module_manage_button(
                MODULE_ID, self.locale, state=config_state(self.current_config)))
        self.add_item(row)

    # ----------------------------------------------------------------- #
    # Persistence helpers
    # ----------------------------------------------------------------- #

    async def draft(self, interaction: discord.Interaction) -> Dict[str, Any]:
        """Working copy to change — from memory when live, from the DB otherwise."""
        if self.bot is not None and self.guild_id == interaction.guild_id:
            return dict(self.working_config)
        saved = await interaction.client.module_manager.get_module_config(
            interaction.guild_id, MODULE_ID)
        return {**default_config(), **(saved or {})}

    async def redraw(self, interaction: discord.Interaction,
                     working_config: Optional[Dict[str, Any]] = None) -> None:
        """Always a NEW instance: ``self`` may be the shared shell."""
        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, MODULE_ID)
        view = GiveawaysConfigView(bot, interaction.guild_id, interaction.user.id,
                                   i18n.get_user_locale(interaction), saved)
        if working_config is not None:
            view.working_config = working_config
            view.has_changes = True
            view._build_view()
        await show(interaction, view)

    async def _set(self, interaction: discord.Interaction, key: str, value: Any) -> None:
        await ack(interaction)
        draft = await self.draft(interaction)
        draft[key] = value
        await self.redraw(interaction, draft)

    # ----------------------------------------------------------------- #
    # Callbacks
    # ----------------------------------------------------------------- #

    async def on_managers(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get("values") or []
        await self._set(interaction, "manager_role_ids", [int(v) for v in values])

    async def on_dm(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get("values") or []
        if values:
            await self._set(interaction, "dm_winners", values[0] == "yes")

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await open_main_config(interaction)

    async def on_save(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        locale = i18n.get_user_locale(interaction)
        success, error = await interaction.client.module_manager.save_module_config(
            interaction.guild_id, MODULE_ID, await self.draft(interaction),
            actor_id=interaction.user.id)
        if success:
            await self.redraw(interaction)
            await say(interaction, t("modules.config.save.success", locale=locale))
        else:
            await say(interaction, t("modules.config.save.error", locale=locale, error=error))

    async def on_cancel(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        await self.redraw(interaction)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())
