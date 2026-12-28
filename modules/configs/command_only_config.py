"""/config screen of the command-only channels."""

from __future__ import annotations

from typing import Any, Dict, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from core.commandonly import rules
from modules.configs._common import (
    ack, check_guild_perms, config_state, crumb, module_manage_button,
    open_parent_config, show, state_accent,
)
from utils.emojis import BACK, COMMANDS, SAVE, UNDONE
from utils.i18n import i18n, t

_ID = "command_only"
_CID = "moddy:command_only:config:"
_K = "modules.command_only.config"


class CommandOnlyConfigView(BaseView):
    """Persistent. Auth: Manage Server, re-checked on every click. Unsaved
    edits live in memory; after a restart a click starts from the saved config."""

    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None,
                 user_id: Optional[int] = None, locale: str = "en-US",
                 current_config: Optional[Dict[str, Any]] = None,
                 working_config: Optional[Dict[str, Any]] = None):
        super().__init__()
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.locale = locale
        self.current_config = current_config or {}
        self.working_config = rules.normalize_config(
            working_config if working_config is not None else current_config)
        self.has_changes = working_config is not None
        self._build()

    def _text(self, key: str) -> str:
        return (f"**{t(f'{_K}.{key}.title', locale=self.locale)}**\n"
                f"-# {t(f'{_K}.{key}.description', locale=self.locale)}")

    def _build(self):
        config = self.working_config
        state = config_state(self.current_config)
        container = ui.Container(accent_colour=state_accent(state))
        container.add_item(crumb(self.locale, _ID))
        container.add_item(ui.TextDisplay(
            f"### {COMMANDS} {t(f'{_K}.title', locale=self.locale)}\n"
            f"{t(f'{_K}.description', locale=self.locale)}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        container.add_item(ui.TextDisplay(self._text("channels")))
        channels = ui.ChannelSelect(
            custom_id=_CID + "channels", min_values=0, max_values=rules.MAX_CHANNELS,
            placeholder=t(f"{_K}.channels.placeholder", locale=self.locale),
            channel_types=[discord.ChannelType.text, discord.ChannelType.news,
                           discord.ChannelType.voice],
            default_values=[discord.SelectDefaultValue(
                id=i, type=discord.SelectDefaultValueType.channel)
                for i in config["channel_ids"]])
        channels.callback = self.on_channels
        container.add_item(ui.ActionRow(channels))

        container.add_item(ui.TextDisplay(self._text("roles")))
        roles = ui.RoleSelect(
            custom_id=_CID + "roles", min_values=0, max_values=rules.MAX_EXEMPT_ROLES,
            placeholder=t(f"{_K}.roles.placeholder", locale=self.locale),
            default_values=[discord.SelectDefaultValue(
                id=i, type=discord.SelectDefaultValueType.role)
                for i in config["exempt_role_ids"]])
        roles.callback = self.on_roles
        container.add_item(ui.ActionRow(roles))

        container.add_item(ui.TextDisplay(self._text("options")))
        options = ui.Select(
            custom_id=_CID + "options", min_values=0, max_values=2,
            placeholder=t(f"{_K}.options.placeholder", locale=self.locale),
            options=[discord.SelectOption(
                value=key, default=config[key],
                label=t(f"{_K}.options.{key}", locale=self.locale)[:100])
                for key in ("warning", "delete_bots")])
        options.callback = self.on_options
        container.add_item(ui.ActionRow(options))
        self.add_item(container)

        row = ui.ActionRow()
        buttons = [("back", BACK, discord.ButtonStyle.secondary, self.on_back)]
        # The shell registers every custom_id (PERSISTENT_VIEWS.md, gotcha 2).
        if self.has_changes or self.bot is None:
            buttons += [("save", SAVE, discord.ButtonStyle.success, self.on_save),
                        ("cancel", UNDONE, discord.ButtonStyle.danger, self.on_cancel)]
        for name, emoji, style, callback in buttons:
            button = ui.Button(
                custom_id=_CID + name, style=style,
                emoji=discord.PartialEmoji.from_str(emoji),
                label=t(f"modules.config.buttons.{name}", locale=self.locale),
                disabled=name == "back" and self.has_changes)
            button.callback = callback
            row.add_item(button)
        if state is not None and not self.has_changes:
            row.add_item(module_manage_button(_ID, self.locale, state=state))
        self.add_item(row)

    # -- helpers --------------------------------------------------------- #
    def _working(self, interaction) -> Optional[Dict[str, Any]]:
        live = self.bot is not None and self.guild_id == interaction.guild_id
        return dict(self.working_config) if live else None

    async def _view(self, interaction, working=None) -> "CommandOnlyConfigView":
        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, _ID)
        return CommandOnlyConfigView(
            bot, interaction.guild_id, interaction.user.id,
            i18n.get_user_locale(interaction), saved, working)

    async def _change(self, interaction, **changes):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        working = self._working(interaction)
        if working is None:
            working = (await self._view(interaction)).working_config
        await show(interaction, await self._view(interaction, {**working, **changes}))

    # -- callbacks ------------------------------------------------------- #
    async def on_channels(self, interaction: discord.Interaction):
        await self._change(interaction, channel_ids=[
            int(v) for v in interaction.data.get("values", [])])

    async def on_roles(self, interaction: discord.Interaction):
        await self._change(interaction, exempt_role_ids=[
            int(v) for v in interaction.data.get("values", [])])

    async def on_options(self, interaction: discord.Interaction):
        chosen = interaction.data.get("values", [])
        await self._change(interaction, warning="warning" in chosen,
                           delete_bots="delete_bots" in chosen)

    async def on_back(self, interaction: discord.Interaction):
        if await check_guild_perms(interaction):
            await open_parent_config(interaction, _ID)

    async def on_cancel(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        await show(interaction, await self._view(interaction))

    async def on_save(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        locale = i18n.get_user_locale(interaction)
        working = self._working(interaction)
        if working is None:  # restarted: nothing unsaved survives
            await show(interaction, await self._view(interaction))
            return
        saved = await interaction.client.module_manager.get_module_config(
            interaction.guild_id, _ID)
        success, error = await interaction.client.module_manager.save_module_config(
            interaction.guild_id, _ID, {**(saved or {}), **working},
            actor_id=interaction.user.id)
        if success:
            await interaction.followup.send(
                t("modules.config.save.success", locale=locale), ephemeral=True)
            await interaction.edit_original_response(view=await self._view(interaction))
        else:
            await interaction.followup.send(
                t("modules.config.save.error", locale=locale, error=error), ephemeral=True)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())