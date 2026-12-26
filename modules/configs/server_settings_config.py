"""
Server settings — the settings that belong to the *server*, not to a module.

Today that is the **language** Moddy speaks in this server. It used to be a
dropdown inside AltGuard (panel language), inside Automod AI
(``langue_serveur``), inside the logs (``locale``) and on every ticket
category, so the same server could be greeted in English and warned in
French. There is now one setting here, read by every module through
``utils.guild_language``.

The panel itself is rendered in the *admin's* Discord language, like every
other ``/config`` screen — only the setting decides what members read.

Persistence note: the language select carries its own state (``default=True``
on the chosen option), so no "current value" line is printed under it
(CLAUDE.md rule #9). The automatic option is the one exception: what it
*resolves to* is invisible, so that resolved language is spelled out in the
section description.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from config import COLORS, DEFAULT_PREFIX
from modules.configs._common import ack, breadcrumb, check_guild_perms, open_main_config, say, show
from utils.emojis import BACK, COMMANDS, EDIT, SETTINGS, TRANSLATE
from utils.guild_language import (
    AUTO,
    SUPPORTED_LOCALES,
    auto_locale,
    get_language_setting,
    set_language_setting,
)
from utils.i18n import i18n, t
from utils.prefix import (
    CUSTOM, MAX_PREFIX_LENGTH, MENTION, MODES, SETTINGS_PATH, TextSetting, is_valid_prefix,
    read_setting,
)

logger = logging.getLogger('moddy.modules.server_settings_config')

_CID_LANGUAGE = "moddy:config:settings:language"
_CID_BACK = "moddy:config:settings:back"
_CID_TEXT_MODE = "moddy:config:settings:text_mode"
_CID_TEXT_PREFIX = "moddy:config:settings:text_prefix"
_TEXT = "modules.config.settings.commands"


async def _stored_text_setting(bot, guild_id: int) -> TextSetting:
    db = getattr(bot, "db", None)
    if db is None:
        return TextSetting()
    try:
        row = await db.get_guild(guild_id)
    except Exception as e:  # noqa: BLE001 - the rest of the screen still works
        logger.warning("Could not read the prefix of guild %s: %s", guild_id, e)
        return TextSetting()
    return read_setting((row or {}).get('data'))


async def save_text_setting(interaction: discord.Interaction, setting: TextSetting) -> None:
    """Store it and redraw the panel (``interaction`` already acknowledged)."""
    bot, guild_id = interaction.client, interaction.guild_id
    locale = i18n.get_user_locale(interaction)
    try:
        await bot.db.update_guild_data(
            guild_id, SETTINGS_PATH, {"mode": setting.mode, "prefix": setting.prefix})
    except Exception as e:  # noqa: BLE001 - said to the admin, never confirmed
        logger.error("Could not save the prefix of guild %s: %s", guild_id, e, exc_info=True)
        await say(interaction, t('modules.config.save.error', locale=locale, error=str(e)))
        return
    bot.prefix_cache.pop(guild_id, None)
    await show(interaction, ServerSettingsConfigView(
        bot, guild_id, interaction.user.id, locale,
        await get_language_setting(bot, guild_id), setting))
    await interaction.followup.send(
        t('modules.config.save.success', locale=locale), ephemeral=True)


class PrefixModal(BaseModal):
    def __init__(self, locale: str = "en-US", current: str = DEFAULT_PREFIX):
        super().__init__(title=t(f'{_TEXT}.modal_title', locale=locale)[:45])
        self.prefix = ui.TextInput(default=current, min_length=1,
                                   max_length=MAX_PREFIX_LENGTH)
        self.add_item(ui.Label(
            text=t(f'{_TEXT}.modal_label', locale=locale)[:45],
            description=t(f'{_TEXT}.modal_hint', locale=locale)[:100],
            component=self.prefix))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        value = self.prefix.value.strip()
        if not is_valid_prefix(value):
            await say(interaction, t(f'{_TEXT}.invalid',
                                     locale=i18n.get_user_locale(interaction)))
            return
        await ack(interaction)
        await save_text_setting(interaction, TextSetting(CUSTOM, value))


class ServerSettingsConfigView(BaseView):
    """``/config`` → *Server settings*.

    Persistent: yes. Auth: Manage Server in the guild, re-checked on every
    click via check_guild_perms (never a stored user_id — a restarted shell
    has none). Every callback re-reads the setting from the interaction's
    guild, so the shared shell answers correctly for any server.
    """

    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None,
                 user_id: Optional[int] = None, locale: str = "en-US",
                 language_setting: str = AUTO,
                 text_setting: Optional[TextSetting] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.locale = locale
        self.language_setting = language_setting or AUTO
        self.text_setting = text_setting or TextSetting()

        self._build_view()

    @classmethod
    async def create(cls, bot, guild_id: int, user_id: int,
                     locale: str) -> "ServerSettingsConfigView":
        return cls(bot, guild_id, user_id, locale,
                   await get_language_setting(bot, guild_id),
                   await _stored_text_setting(bot, guild_id))

    # ----------------------------------------------------------------- #
    # Rendering
    # ----------------------------------------------------------------- #

    def _guild(self) -> Optional[discord.Guild]:
        if self.bot is None or not self.guild_id:
            return None
        try:
            return self.bot.get_guild(self.guild_id)
        except Exception:
            return None

    def _build_view(self) -> None:
        self.clear_items()

        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
        container.add_item(breadcrumb(
            self.locale, None, t('modules.config.settings.title', locale=self.locale)))

        container.add_item(ui.TextDisplay(
            f"### {SETTINGS} {t('modules.config.settings.title', locale=self.locale)}"
        ))
        container.add_item(ui.TextDisplay(
            t('modules.config.settings.description', locale=self.locale)
        ))

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # --- Language ---------------------------------------------------- #
        section = (
            f"**{TRANSLATE} {t('modules.config.settings.language.section_title', locale=self.locale)}**\n"
            f"-# {t('modules.config.settings.language.section_description', locale=self.locale)}"
        )
        if self.language_setting == AUTO:
            # The only value the control cannot show: what "automatic" *is*
            # right now (CLAUDE.md rule #9).
            resolved = t(f'languages.{auto_locale(self._guild())}', locale=self.locale)
            section += (
                f"\n-# {t('modules.config.settings.language.auto_resolves_to', locale=self.locale, language=resolved)}"
            )
        container.add_item(ui.TextDisplay(section))

        options = [
            discord.SelectOption(
                label=t('modules.config.settings.language.auto', locale=self.locale),
                value=AUTO,
                description=t('modules.config.settings.language.auto_description',
                              locale=self.locale)[:100],
                default=(self.language_setting == AUTO),
            )
        ]
        options += [
            discord.SelectOption(
                label=t(f'languages.{code}', locale=self.locale),
                value=code,
                default=(self.language_setting == code),
            )
            for code in SUPPORTED_LOCALES
        ]

        language_row = ui.ActionRow()
        language_select = ui.Select(
            placeholder=t('modules.config.settings.language.placeholder', locale=self.locale),
            options=options,
            min_values=1, max_values=1,
            custom_id=_CID_LANGUAGE,
        )
        language_select.callback = self.on_language_select
        language_row.add_item(language_select)
        container.add_item(language_row)

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(
            f"-# {t('modules.config.settings.language.applies_to', locale=self.locale)}"
        ))

        self._add_text_commands(container)

        self.add_item(container)

        button_row = ui.ActionRow()
        back_btn = ui.Button(
            emoji=discord.PartialEmoji.from_str(BACK),
            label=t('modules.config.buttons.back', locale=self.locale),
            style=discord.ButtonStyle.secondary,
            custom_id=_CID_BACK,
        )
        back_btn.callback = self.on_back
        button_row.add_item(back_btn)
        self.add_item(button_row)

    def _add_text_commands(self, container: ui.Container) -> None:
        setting, locale = self.text_setting, self.locale
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        section = (f"**{COMMANDS} {t(f'{_TEXT}.section_title', locale=locale)}**\n"
                   f"-# {t(f'{_TEXT}.section_description', locale=locale)}")
        if setting.mode == CUSTOM:
            # Edited through a form: nothing else shows it.
            section += (f"\n{t(f'{_TEXT}.current', locale=locale)} "
                        f"`{setting.prefix.replace('`', chr(39))}`")
        container.add_item(ui.TextDisplay(section))

        select = ui.Select(
            custom_id=_CID_TEXT_MODE, min_values=1, max_values=1,
            options=[discord.SelectOption(
                label=t(f'{_TEXT}.modes.{mode}', locale=locale), value=mode,
                description=t(f'{_TEXT}.modes.{mode}_description', locale=locale)[:100],
                default=(setting.mode == mode)) for mode in MODES])
        select.callback = self.on_text_mode
        container.add_item(ui.ActionRow(select))

        # The shell registered at startup holds every control.
        if setting.mode == CUSTOM or self.bot is None:
            button = ui.Button(
                emoji=discord.PartialEmoji.from_str(EDIT), custom_id=_CID_TEXT_PREFIX,
                label=t(f'{_TEXT}.edit', locale=locale), style=discord.ButtonStyle.secondary)
            button.callback = self.on_edit_prefix
            container.add_item(ui.ActionRow(button))

    # ----------------------------------------------------------------- #
    # Callbacks
    # ----------------------------------------------------------------- #

    async def on_language_select(self, interaction: discord.Interaction):
        """Store the picked language. A single setting saves on the spot —
        there is nothing to stage, and no half-saved state to explain."""
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)

        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        value = (interaction.data.get('values') or [AUTO])[0]

        try:
            stored = await set_language_setting(bot, interaction.guild_id, value)
        except Exception as e:
            logger.error(f"Could not save the language of guild {interaction.guild_id}: {e}",
                         exc_info=True)
            await say(interaction, t('modules.config.save.error', locale=locale, error=str(e)))
            return

        view = ServerSettingsConfigView(bot, interaction.guild_id, interaction.user.id,
                                        locale, stored,
                                        await _stored_text_setting(bot, interaction.guild_id))
        await show(interaction, view)
        await interaction.followup.send(
            t('modules.config.save.success', locale=locale), ephemeral=True)

        # Moddy and the mini-bots each cache the language: tell the other side.
        from utils.guild_language import broadcast_language_change
        await broadcast_language_change(bot, interaction.guild_id)

        # Panels are messages already written in the previous language: only a
        # re-post brings them in line (AltGuard's gate, the ticket panels).
        manager = getattr(bot, "module_manager", None)
        if manager is not None:
            try:
                await manager.apply_language_change(interaction.guild_id)
            except Exception as e:
                logger.error(
                    f"Could not refresh the panels of guild {interaction.guild_id} "
                    f"after a language change: {e}", exc_info=True)

    async def on_text_mode(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        mode = (interaction.data.get('values') or [MENTION])[0]
        current = await _stored_text_setting(interaction.client, interaction.guild_id)
        prefix = current.prefix or (DEFAULT_PREFIX if mode == CUSTOM else None)
        await save_text_setting(interaction, TextSetting(mode, prefix))

    async def on_edit_prefix(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        current = await _stored_text_setting(interaction.client, interaction.guild_id)
        await interaction.response.send_modal(PrefixModal(
            i18n.get_user_locale(interaction), current.prefix or DEFAULT_PREFIX))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return

        await open_main_config(interaction)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())
