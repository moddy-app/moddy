"""
Configuration UI for the Shades module (P1-02: minimal panel).

Three channel lists (ignored, blind, confidential — see shades/config.py for
the exact difference) plus the generic Manage panel for the state (paused /
simulation / active). The module only exists on the test servers, which the
panel says in one line.

Persistent (rule 8): stable ``moddy:shades:config:<action>`` custom ids,
registered in utils/persistent_views.py.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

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
    show,
    state_accent,
)
from shades.config import CHANNEL_LISTS, MAX_CHANNELS_PER_LIST, STATE_PAUSED, default_config
from utils.emojis import BACK, BLACKLIST, INFO, MODDY_SQUARE_MIN, SAVE, UNDONE, WARNING
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.shades_config")

_MODULE_ID = "shades"
_CID_PREFIX = "moddy:shades:config"
_CID_CHANNELS = {name: f"{_CID_PREFIX}:{name}" for name in CHANNEL_LISTS}
_CID_BACK = f"{_CID_PREFIX}:back"
_CID_SAVE = f"{_CID_PREFIX}:save"
_CID_CANCEL = f"{_CID_PREFIX}:cancel"
_CID_BLOCKS = f"{_CID_PREFIX}:blocks"

_CHANNEL_TYPES = [
    discord.ChannelType.text, discord.ChannelType.news, discord.ChannelType.forum,
    discord.ChannelType.voice, discord.ChannelType.stage_voice,
]


def _merge(saved: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Defaults + the stored config (unknown keys kept, nested ``channels`` merged)."""
    config = default_config()
    if saved:
        config.update({k: v for k, v in saved.items() if k != "channels"})
        channels = dict(config["channels"])
        if isinstance(saved.get("channels"), dict):
            channels.update(saved["channels"])
        config["channels"] = channels
    return config


class ShadesConfigView(BaseView):
    """Shades configuration panel.

    Persistent: yes. Auth: Manage Server in the guild (re-checked on every
    click via check_guild_perms — never a stored user_id).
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
        self.current_config = _merge(current_config)
        self.working_config = _merge(self.current_config)
        self.has_changes = False

        self._build_view()

    # ----------------------------------------------------------------- #
    # Rendering
    # ----------------------------------------------------------------- #

    def _tc(self, key: str, **kwargs) -> str:
        return t(f"modules.shades.config.{key}", locale=self.locale, **kwargs)

    def _build_view(self):
        self.clear_items()

        state = (config_state(self.current_config, supports_simulation=True)
                 if self.has_existing_config else None)
        container = ui.Container(accent_colour=state_accent(state))
        container.add_item(crumb(self.locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {self._tc('title')}"))
        container.add_item(ui.TextDisplay(self._tc("description")))
        container.add_item(ui.TextDisplay(f"-# {INFO} {self._tc('testing_notice')}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        channels = self.working_config.get("channels") or {}
        for name in CHANNEL_LISTS:
            container.add_item(ui.TextDisplay(
                f"**{self._tc(f'channels.{name}.section_title')}**\n"
                f"-# {self._tc(f'channels.{name}.section_description')}"
            ))
            select = ui.ChannelSelect(
                placeholder=self._tc(f"channels.{name}.placeholder"),
                channel_types=_CHANNEL_TYPES,
                min_values=0,
                max_values=MAX_CHANNELS_PER_LIST,
                custom_id=_CID_CHANNELS[name],
            )
            ids = channels.get(name) or []
            if ids and self.bot is not None:
                defaults = [c for c in (self.bot.get_channel(int(i)) for i in ids)
                            if c is not None]
                if defaults:
                    select.default_values = defaults[:MAX_CHANNELS_PER_LIST]
            select.callback = self._channel_callback(name)
            container.add_item(ui.ActionRow(select))

        warning = self._staff_warning()
        if warning:
            container.add_item(ui.TextDisplay(warning))

        if not self.has_existing_config:
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(ui.TextDisplay(f"-# {self._tc('first_save_hint')}"))

        self.add_item(container)
        self._add_action_buttons()

    #: Staff-looking channels listed at most (the rest is counted).
    MAX_STAFF_WARNINGS = 5

    def _staff_warning(self) -> Optional[str]:
        """Channels named like staff channels that @everyone can read (PLAN §8.8).

        Mentions only (``<#id>``): never the name of a channel (rule 12).
        """
        if self.bot is None or self.guild_id is None:
            return None
        try:
            from shades.confidentiality import staff_channels_visible_to_everyone

            guild = self.bot.get_guild(self.guild_id)
            if guild is None:
                return None
            channels = [c for c in getattr(guild, "channels", ())
                        if getattr(getattr(c, "type", None), "name", None) != "category"]
            ids = staff_channels_visible_to_everyone(channels)
        except Exception:  # noqa: BLE001 - a warning never breaks the panel
            logger.debug("staff channel scan failed", exc_info=True)
            return None
        if not ids:
            return None
        shown = " ".join(f"<#{i}>" for i in ids[: self.MAX_STAFF_WARNINGS])
        more = len(ids) - self.MAX_STAFF_WARNINGS
        text = f"{WARNING} {self._tc('staff_warning', channels=shown)}"
        if more > 0:
            text += " " + self._tc("staff_warning_more", count=more)
        return f"-# {text}"

    def _add_action_buttons(self):
        row = ui.ActionRow()
        is_shell = self.bot is None

        back_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(BACK),
            label=t("modules.config.buttons.back", locale=self.locale),
            style=discord.ButtonStyle.secondary,
            custom_id=_CID_BACK,
            disabled=self.has_changes,
        )
        back_btn.callback = self.on_back
        row.add_item(back_btn)

        # Save is offered on a first visit too: an empty configuration (no
        # channel excluded) is a valid one, and saving it is what makes the
        # module manageable (state). The registration shell renders every
        # conditional button (docs/guides/PERSISTENT_VIEWS.md, gotcha 2).
        if self.has_changes or not self.has_existing_config or is_shell:
            save_btn = ui.Button(
                emoji=discord.PartialEmoji.from_str(SAVE),
                label=t("modules.config.buttons.save", locale=self.locale),
                style=discord.ButtonStyle.success,
                custom_id=_CID_SAVE,
            )
            save_btn.callback = self.on_save
            row.add_item(save_btn)

        if self.has_changes or is_shell:
            cancel_btn = ui.Button(
                emoji=discord.PartialEmoji.from_str(UNDONE),
                label=t("modules.config.buttons.cancel", locale=self.locale),
                style=discord.ButtonStyle.danger,
                custom_id=_CID_CANCEL,
            )
            cancel_btn.callback = self.on_cancel
            row.add_item(cancel_btn)

        if (not self.has_changes and self.has_existing_config) or is_shell:
            blocks_btn = ui.Button(
                emoji=discord.PartialEmoji.from_str(BLACKLIST),
                label=self._tc("blocks.button"),
                style=discord.ButtonStyle.secondary,
                custom_id=_CID_BLOCKS,
            )
            blocks_btn.callback = self.on_blocks
            row.add_item(blocks_btn)

        if not self.has_changes and self.has_existing_config:
            row.add_item(module_manage_button(_MODULE_ID, self.locale))

        self.add_item(row)

    # ----------------------------------------------------------------- #
    # Persistence helpers
    # ----------------------------------------------------------------- #

    def _is_live_for(self, interaction: discord.Interaction) -> bool:
        return self.bot is not None and self.guild_id == interaction.guild_id

    async def _fresh_working_config(self, interaction: discord.Interaction) -> Dict[str, Any]:
        """Working copy to mutate — from memory when live, from the DB otherwise."""
        if self._is_live_for(interaction):
            return _merge(self.working_config)
        saved = await interaction.client.module_manager.get_module_config(
            interaction.guild_id, _MODULE_ID)
        return _merge(saved)

    async def _rebuild(self, interaction: discord.Interaction,
                       working_config: Dict[str, Any], has_changes: bool) -> "ShadesConfigView":
        """Always build a NEW instance: `self` may be the shared shell."""
        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
        view = ShadesConfigView(bot, interaction.guild_id, interaction.user.id,
                                i18n.get_user_locale(interaction), current_config=saved)
        view.working_config = working_config
        view.has_changes = has_changes
        view._build_view()
        return view

    # ----------------------------------------------------------------- #
    # Callbacks
    # ----------------------------------------------------------------- #

    def _channel_callback(self, name: str):
        async def callback(interaction: discord.Interaction):
            await self.on_channels_select(interaction, name)
        return callback

    async def on_channels_select(self, interaction: discord.Interaction, name: str):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)

        values: List[str] = interaction.data.get("values") or []
        working_config = await self._fresh_working_config(interaction)
        channels = dict(working_config.get("channels") or {})
        channels[name] = [int(v) for v in values if str(v).isdigit()]
        working_config["channels"] = channels

        view = await self._rebuild(interaction, working_config, has_changes=True)
        await show(interaction, view)

    async def on_blocks(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_blocks_config import ShadesBlocksView

        view = await ShadesBlocksView.build(interaction.client, interaction.guild_id,
                                            i18n.get_user_locale(interaction))
        await show(interaction, view)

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
        # The state belongs to the Manage panel: never write it from here (a
        # panel left open would revert a state changed meanwhile) — the
        # manager carries the stored one over. A first save stores "paused"
        # explicitly: the shade starts silent until someone activates it.
        previous = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
        if previous:
            working_config.pop("state", None)
        else:
            working_config["state"] = STATE_PAUSED

        success, error_msg = await bot.module_manager.save_module_config(
            interaction.guild_id, _MODULE_ID, working_config,
            actor_id=interaction.user.id, locale=locale,
        )
        if success:
            saved = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
            view = ShadesConfigView(bot, interaction.guild_id, interaction.user.id, locale,
                                    current_config=saved or working_config)
            await interaction.followup.send(t("modules.config.save.success", locale=locale),
                                            ephemeral=True)
            await interaction.edit_original_response(view=view)
        else:
            await interaction.followup.send(
                t("modules.config.save.error", locale=locale, error=error_msg), ephemeral=True)

    async def on_cancel(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)

        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
        view = ShadesConfigView(bot, interaction.guild_id, interaction.user.id,
                                i18n.get_user_locale(interaction), current_config=saved)
        await show(interaction, view)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())
