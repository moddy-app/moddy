"""
Configuration UI for the Surveillance module: the forum, the roles that are
pinged, who may use /surveillance, and the durations.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from core.surveillance import config as core
from modules.configs._common import (
    ack,
    check_guild_perms,
    config_state,
    crumb,
    module_manage_button,
    open_main_config,
    show,
    state_accent,
)
from modules.surveillance import MODULE_ID
from utils.emojis import BACK, SAVE, UNDONE, SURVEILLANCE
from utils.i18n import i18n, t

_CID = "moddy:surveillance:config"
_CID_BACK = f"{_CID}:back"
_CID_SAVE = f"{_CID}:save"
_CID_CANCEL = f"{_CID}:cancel"
_P = "modules.surveillance.config"
#: Settings that make a configuration exist.
_KEYS = ("forum_channel_id", "ping_role_ids")
_DAY_CHOICES = (7, 14, 30, 60, 90)


def _default_config(bot, guild_id) -> Dict[str, Any]:
    return core.default_config()


class SurveillanceConfigView(BaseView):
    """Surveillance configuration panel.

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

        default_config = core.default_config()
        if current_config and any(current_config.get(k) for k in _KEYS):
            self.current_config = {**default_config, **current_config}
            self.has_existing_config = True
        else:
            self.current_config = default_config
            self.has_existing_config = False
        self.working_config = dict(self.current_config)
        self.has_changes = False
        self._build_view()

    def _section(self, container, key: str, component) -> None:
        container.add_item(ui.TextDisplay(
            f"**{t(f'{_P}.{key}.title', locale=self.locale)}**\n"
            f"-# {t(f'{_P}.{key}.description', locale=self.locale)}"))
        container.add_item(ui.ActionRow(component))

    def _days_select(self, key: str, cid: str) -> ui.Select:
        current = self.working_config.get(key) or 30
        choices = sorted(set(_DAY_CHOICES) | {int(current)})
        select = ui.Select(custom_id=f"{_CID}:{cid}", options=[
            discord.SelectOption(
                value=str(d), default=d == int(current),
                label=t(f"{_P}.days", locale=self.locale, days=d)) for d in choices])
        return select

    def _build_view(self):
        self.clear_items()
        loc = self.locale
        state = config_state(self.current_config) if self.has_existing_config else None
        container = ui.Container(accent_colour=state_accent(state))
        container.add_item(crumb(loc, MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {SURVEILLANCE} {t(f'{_P}.title', locale=loc)}"))
        container.add_item(ui.TextDisplay(t(f"{_P}.description", locale=loc)))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        forum = ui.ChannelSelect(
            channel_types=[discord.ChannelType.forum], min_values=0, max_values=1,
            placeholder=t(f"{_P}.forum.placeholder", locale=loc), custom_id=f"{_CID}:forum")
        if self.working_config.get("forum_channel_id"):
            forum.default_values = [discord.Object(id=int(self.working_config["forum_channel_id"]))]
        forum.callback = self.on_forum
        self._section(container, "forum", forum)

        ping = ui.RoleSelect(min_values=0, max_values=core.MAX_PING_ROLES,
                             placeholder=t(f"{_P}.ping_roles.placeholder", locale=loc),
                             custom_id=f"{_CID}:ping_roles")
        pinged = self.working_config.get("ping_role_ids") or []
        if pinged:
            ping.default_values = [discord.Object(id=int(r)) for r in pinged]
        ping.callback = self.on_ping_roles
        self._section(container, "ping_roles", ping)

        staff = ui.RoleSelect(min_values=0, max_values=core.MAX_STAFF_ROLES,
                              placeholder=t(f"{_P}.staff_roles.placeholder", locale=loc),
                              custom_id=f"{_CID}:staff_roles")
        ids = self.working_config.get("staff_role_ids") or []
        if ids:
            staff.default_values = [discord.Object(id=int(r)) for r in ids]
        staff.callback = self.on_staff_roles
        self._section(container, "staff_roles", staff)

        duration = self._days_select("max_duration_days", "max_duration")
        duration.callback = self.on_max_duration
        self._section(container, "max_duration", duration)

        retention = self._days_select("retention_days", "retention")
        retention.callback = self.on_retention
        self._section(container, "retention", retention)

        container.add_item(ui.TextDisplay(f"-# {t(f'{_P}.privacy_notice', locale=loc)}"))
        self.add_item(container)
        self._add_action_buttons()

    def _add_action_buttons(self):
        loc = self.locale
        button_row = ui.ActionRow()

        back_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(BACK),
            label=t("modules.config.buttons.back", locale=loc),
            style=discord.ButtonStyle.secondary,
            custom_id=_CID_BACK,
            disabled=self.has_changes,
        )
        back_btn.callback = self.on_back
        button_row.add_item(back_btn)

        # Registration shell (self.bot is None): render every conditional
        # button so discord.py learns each custom_id — see
        # docs/guides/PERSISTENT_VIEWS.md, gotcha 2.
        is_shell = self.bot is None

        if self.has_changes or is_shell:
            save_btn = ui.Button(
                emoji=discord.PartialEmoji.from_str(SAVE),
                label=t("modules.config.buttons.save", locale=loc),
                style=discord.ButtonStyle.success,
                custom_id=_CID_SAVE,
            )
            save_btn.callback = self.on_save
            button_row.add_item(save_btn)

            cancel_btn = ui.Button(
                emoji=discord.PartialEmoji.from_str(UNDONE),
                label=t("modules.config.buttons.cancel", locale=loc),
                style=discord.ButtonStyle.danger,
                custom_id=_CID_CANCEL,
            )
            cancel_btn.callback = self.on_cancel
            button_row.add_item(cancel_btn)

        if not self.has_changes and self.has_existing_config:
            button_row.add_item(module_manage_button(MODULE_ID, self.locale, state=config_state(self.current_config)))

        self.add_item(button_row)

    # ----------------------------------------------------------------- #
    # Persistence helpers
    # ----------------------------------------------------------------- #

    def _is_live_for(self, interaction: discord.Interaction) -> bool:
        return self.bot is not None and self.guild_id == interaction.guild_id

    async def _fresh_working_config(self, interaction: discord.Interaction) -> Dict[str, Any]:
        """Working copy to mutate — from memory when live, from the DB otherwise."""
        if self._is_live_for(interaction):
            return dict(self.working_config)

        bot = interaction.client
        config = _default_config(bot, interaction.guild_id)
        saved = await bot.module_manager.get_module_config(interaction.guild_id, MODULE_ID)
        if saved and any(saved.get(k) for k in _KEYS):
            config.update(saved)
        return config

    async def _rebuild(self, interaction: discord.Interaction,
                       working_config: Dict[str, Any],
                       has_changes: bool) -> "SurveillanceConfigView":
        """Always build a NEW instance: `self` may be the shared shell."""
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        saved = await bot.module_manager.get_module_config(interaction.guild_id, MODULE_ID)
        view = SurveillanceConfigView(
            bot, interaction.guild_id, interaction.user.id, locale, current_config=saved,
        )
        view.working_config = working_config
        view.has_changes = has_changes
        view._build_view()
        return view

    async def _update(self, interaction: discord.Interaction, key: str, value: Any):
        await ack(interaction)
        working_config = await self._fresh_working_config(interaction)
        working_config[key] = value
        view = await self._rebuild(interaction, working_config, has_changes=True)
        await show(interaction, view)

    # ----------------------------------------------------------------- #
    # Callbacks
    # ----------------------------------------------------------------- #

    async def on_forum(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get("values") or []
        await self._update(interaction, "forum_channel_id", int(values[0]) if values else None)

    async def on_ping_roles(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get("values") or []
        await self._update(interaction, "ping_role_ids",
                           [int(v) for v in values][:core.MAX_PING_ROLES])

    async def on_staff_roles(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get("values") or []
        await self._update(interaction, "staff_role_ids",
                           [int(v) for v in values][:core.MAX_STAFF_ROLES])

    async def _set_days(self, interaction: discord.Interaction, key: str):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get("values") or []
        if values:
            await self._update(interaction, key, int(values[0]))

    async def on_max_duration(self, interaction: discord.Interaction):
        await self._set_days(interaction, "max_duration_days")

    async def on_retention(self, interaction: discord.Interaction):
        await self._set_days(interaction, "retention_days")

    # --- action buttons ------------------------------------------------ #

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await open_main_config(interaction)

    async def on_save(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)

        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        working_config = await self._fresh_working_config(interaction)

        success, error_msg = await bot.module_manager.save_module_config(
            interaction.guild_id, MODULE_ID, working_config, actor_id=interaction.user.id,
        )
        if success:
            view = SurveillanceConfigView(
                bot, interaction.guild_id, interaction.user.id, locale,
                current_config=working_config,
            )
            await interaction.followup.send(
                t("modules.config.save.success", locale=locale), ephemeral=True)
            await interaction.edit_original_response(view=view)
        else:
            await interaction.followup.send(
                t("modules.config.save.error", locale=locale, error=error_msg), ephemeral=True)

    async def on_cancel(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, MODULE_ID)
        view = SurveillanceConfigView(
            bot, interaction.guild_id, interaction.user.id,
            i18n.get_user_locale(interaction), current_config=saved,
        )
        await show(interaction, view)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())
