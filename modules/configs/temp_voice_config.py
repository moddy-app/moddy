"""
Configuration UI for the Temporary voice channels module.

Two screens, because Discord caps a message at 40 components and the module has
about twenty settings:

- **Main** — what a member sees: the creator channels, where the new channels go,
  how they are named, the limits, the panel actions an owner may use and the
  moderator roles.
- **Advanced** — how they live: when an empty channel goes away, how many a
  member may own, what happens when the owner leaves, the waiting room,
  the activity log.

Both edit one *working copy*; Save writes it, Cancel throws it away. Moving
between the two screens is disabled while there are unsaved changes, so the
working copy never has to travel in a custom_id.

A server with a stored configuration is a server using the module (the creator
channel is required to save); deleting the configuration is how it is turned off.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from modules.configs._common import (
    ack,
    check_guild_perms,
    config_state,
    crumb,
    load_before_modal,
    module_manage_button,
    open_main_config,
    show,
    state_accent,
)
from core.tempvoice import template
from core.tempvoice.config import (
    ACTIONS, EMPTY_DELAYS, MAX_CREATORS, MAX_MANAGER_ROLES, MAX_NAME_TEMPLATE,
    MAX_PER_USER_CHOICES, MAX_USER_LIMIT, MODULE_ID, OWNER_LEFT_CHOICES,
    WAITING_ROOM_CHOICES, normalize_config,
)
from utils.emojis import BACK, SAVE, TEMP_VOICE, TOGGLE_OFF, TOGGLE_ON, UNDONE, EDIT, SETTINGS
from utils.i18n import i18n, t
from utils.temp_voice_views import ACTION_ICONS

logger = logging.getLogger("moddy.modules.temp_voice_config")

CID = "moddy:tempvoice"
_P = "modules.temp_voice.config"

#: A name made from this stands in for the member in the template preview.
PREVIEW_NAME = "Alex"


def _default_config(bot, guild_id) -> Dict[str, Any]:
    from modules.temp_voice import TempVoiceModule
    return TempVoiceModule(bot, guild_id).get_default_config()


def _has_config(config: Optional[Dict[str, Any]]) -> bool:
    return bool(config and config.get("creator_channel_ids"))


def _title(text: str) -> str:
    return f"### {TEMP_VOICE} {text}" if TEMP_VOICE else f"### {text}"


def _pe(value: str) -> Optional[discord.PartialEmoji]:
    return discord.PartialEmoji.from_str(value) if value else None


def _ids(values) -> List[int]:
    return [int(v) for v in values if str(v).isdigit()]


# =========================================================================== #
# Modals V2
# =========================================================================== #

class NameTemplateModal(BaseModal):
    """The name of a created channel, with the placeholders it understands."""

    def __init__(self, locale: str, current: str, callback_func):
        super().__init__(title=t(f"{_P}.modals.template.title", locale=locale)[:45], timeout=None)
        self.callback_func = callback_func
        self.add_item(ui.TextDisplay(t(f"{_P}.modals.template.help", locale=locale)))
        self.template_input = ui.TextInput(
            style=discord.TextStyle.short, default=current or None,
            placeholder="{user}", max_length=MAX_NAME_TEMPLATE, required=True)
        self.add_item(ui.Label(
            text=t(f"{_P}.modals.template.label", locale=locale)[:45],
            description=t(f"{_P}.modals.template.hint", locale=locale)[:100],
            component=self.template_input))

    async def on_submit(self, interaction: discord.Interaction):
        await self.callback_func(interaction, (self.template_input.value or "").strip())


class LimitsModal(BaseModal):
    """The user limit a new channel starts with, and the one owners may not exceed."""

    def __init__(self, locale: str, default_limit: int, max_limit: int, callback_func):
        super().__init__(title=t(f"{_P}.modals.limits.title", locale=locale)[:45], timeout=None)
        self.callback_func = callback_func
        self.default_input = ui.TextInput(
            style=discord.TextStyle.short, default=str(default_limit), max_length=2,
            required=True)
        self.max_input = ui.TextInput(
            style=discord.TextStyle.short, default=str(max_limit), max_length=2, required=True)
        self.add_item(ui.Label(
            text=t(f"{_P}.modals.limits.default_label", locale=locale)[:45],
            description=t(f"{_P}.modals.limits.default_hint", locale=locale)[:100],
            component=self.default_input))
        self.add_item(ui.Label(
            text=t(f"{_P}.modals.limits.max_label", locale=locale)[:45],
            description=t(f"{_P}.modals.limits.max_hint", locale=locale, max=MAX_USER_LIMIT)[:100],
            component=self.max_input))

    async def on_submit(self, interaction: discord.Interaction):
        await self.callback_func(interaction, self.default_input.value or "",
                                 self.max_input.value or "")


def _bounded(text: str, low: int, high: int, fallback: int) -> int:
    try:
        return max(low, min(high, int(text.strip())))
    except ValueError:
        return fallback


# =========================================================================== #
# Shared behaviour of the two screens
# =========================================================================== #

class _TempVoiceConfigBase(BaseView):
    """Working copy, rebuild, Save / Cancel — everything the two screens share.

    Persistent: yes. Auth: Manage Server in the guild, re-checked on every
    click (``check_guild_perms``) — never a stored user id, which cannot
    survive a restarted shell.
    """

    __persistent__ = True
    #: ids of the Save / Cancel / Back buttons; the subclass sets its own.
    _ID = "config"

    def __init__(self, bot=None, guild_id: Optional[int] = None,
                 user_id: Optional[int] = None, locale: str = "en-US",
                 current_config: Optional[Dict[str, Any]] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.locale = locale
        default = normalize_config(_default_config(bot, guild_id)) if bot else normalize_config({})
        if _has_config(current_config):
            self.current_config = {**default, **normalize_config(current_config)}
            self.has_existing_config = True
        else:
            self.current_config = default
            self.has_existing_config = False
        self.working_config = dict(self.current_config)
        self.has_changes = False
        self._build_view()

    def _build_view(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    # -- persistence helpers ------------------------------------------------- #

    def _is_live_for(self, interaction: discord.Interaction) -> bool:
        return self.bot is not None and self.guild_id == interaction.guild_id

    async def _fresh_working_config(self, interaction: discord.Interaction) -> Dict[str, Any]:
        """Working copy to mutate — from memory when live, from the DB otherwise."""
        if self._is_live_for(interaction):
            return dict(self.working_config)
        bot = interaction.client
        config = normalize_config(_default_config(bot, interaction.guild_id))
        saved = await bot.module_manager.get_module_config(interaction.guild_id, MODULE_ID)
        if _has_config(saved):
            config.update(normalize_config(saved))
        return config

    async def _rebuild(self, interaction: discord.Interaction, working_config: Dict[str, Any],
                       has_changes: bool):
        """Always build a NEW instance: ``self`` may be the shared shell."""
        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, MODULE_ID)
        view = type(self)(bot, interaction.guild_id, interaction.user.id,
                          i18n.get_user_locale(interaction), current_config=saved)
        view.working_config = working_config
        view.has_changes = has_changes
        view._build_view()
        return view

    async def _update(self, interaction: discord.Interaction, **changes: Any):
        await ack(interaction)
        working_config = await self._fresh_working_config(interaction)
        working_config.update(changes)
        await show(interaction, await self._rebuild(interaction, working_config, has_changes=True))

    # -- rendering pieces ------------------------------------------------------ #

    def _container(self) -> ui.Container:
        state = config_state(self.current_config) if self.has_existing_config else None
        container = ui.Container(accent_colour=state_accent(state))
        container.add_item(crumb(self.locale, MODULE_ID))
        return container

    def _section(self, container: ui.Container, key: str, **fmt) -> None:
        container.add_item(ui.TextDisplay(
            f"**{t(f'{_P}.{key}.section_title', locale=self.locale)}**\n"
            f"-# {t(f'{_P}.{key}.section_description', locale=self.locale, **fmt)}"))

    def _toggle(self, label_key: str, on: bool, custom_id: str, callback) -> ui.Button:
        button = ui.Button(
            label=t(label_key, locale=self.locale)[:80],
            style=discord.ButtonStyle.success if on else discord.ButtonStyle.secondary,
            emoji=_pe(TOGGLE_ON if on else TOGGLE_OFF), custom_id=custom_id)
        button.callback = callback
        return button

    def _nav_row(self, *, first: ui.Button, extra: Optional[ui.Button] = None) -> None:
        """``first`` (Back), Save / Cancel while there are changes, ``extra``, and
        the "…" menu, always last."""
        row = ui.ActionRow()
        row.add_item(first)
        # Registration shell (self.bot is None): render every conditional button
        # so discord.py learns each custom_id — docs/guides/PERSISTENT_VIEWS.md.
        is_shell = self.bot is None
        if self.has_changes or is_shell:
            save = ui.Button(
                emoji=_pe(SAVE), label=t("modules.config.buttons.save", locale=self.locale),
                style=discord.ButtonStyle.success, custom_id=f"{CID}:{self._ID}:save")
            save.callback = self.on_save
            row.add_item(save)
            cancel = ui.Button(
                emoji=_pe(UNDONE), label=t("modules.config.buttons.cancel", locale=self.locale),
                style=discord.ButtonStyle.danger, custom_id=f"{CID}:{self._ID}:cancel")
            cancel.callback = self.on_cancel
            row.add_item(cancel)
        if extra is not None:
            row.add_item(extra)
        if not self.has_changes and self.has_existing_config:
            row.add_item(module_manage_button(
                MODULE_ID, self.locale, state=config_state(self.current_config)))
        self.add_item(row)

    # -- save / cancel --------------------------------------------------------- #

    async def on_save(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        working_config = await self._fresh_working_config(interaction)
        success, error_msg = await bot.module_manager.save_module_config(
            interaction.guild_id, MODULE_ID, working_config, actor_id=interaction.user.id)
        if success:
            view = type(self)(bot, interaction.guild_id, interaction.user.id, locale,
                              current_config=working_config)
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
        await show(interaction, type(self)(
            bot, interaction.guild_id, interaction.user.id,
            i18n.get_user_locale(interaction), current_config=saved))

    async def _switch(self, interaction: discord.Interaction, target) -> None:
        """Open the other screen on the *saved* configuration."""
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, MODULE_ID)
        await show(interaction, target(
            bot, interaction.guild_id, interaction.user.id,
            i18n.get_user_locale(interaction), current_config=saved))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_view(cls())


# =========================================================================== #
# Main screen
# =========================================================================== #

class TempVoiceConfigView(_TempVoiceConfigBase):
    """Creator channels, destination, naming, limits, panel actions, moderators."""

    _ID = "config"

    def _build_view(self) -> None:
        self.clear_items()
        loc = self.locale
        config = self.working_config
        container = self._container()
        container.add_item(ui.TextDisplay(_title(t(f"{_P}.title", locale=loc))))
        container.add_item(ui.TextDisplay(t(f"{_P}.description", locale=loc)))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # --- Creator channels ---------------------------------------------- #
        self._section(container, "creators", max=MAX_CREATORS)
        creators = ui.ChannelSelect(
            placeholder=t(f"{_P}.creators.placeholder", locale=loc),
            channel_types=[discord.ChannelType.voice], min_values=0, max_values=MAX_CREATORS,
            custom_id=f"{CID}:config:creators")
        if config.get("creator_channel_ids"):
            creators.default_values = [discord.Object(id=i) for i in config["creator_channel_ids"]]
        creators.callback = self.on_creators
        container.add_item(ui.ActionRow(creators))

        # --- Category ------------------------------------------------------- #
        self._section(container, "category")
        category = ui.ChannelSelect(
            placeholder=t(f"{_P}.category.placeholder", locale=loc),
            channel_types=[discord.ChannelType.category], min_values=0, max_values=1,
            custom_id=f"{CID}:config:category")
        if config.get("category_id"):
            category.default_values = [discord.Object(id=config["category_id"])]
        category.callback = self.on_category
        container.add_item(ui.ActionRow(category))

        # --- Naming and limits (edited in modals: the values are listed here) #
        example = template.resolve_name(
            config["name_template"], display_name=PREVIEW_NAME, username=PREVIEW_NAME.lower(),
            count=3)
        unlimited = t(f"{_P}.naming.unlimited", locale=loc)
        container.add_item(ui.TextDisplay(
            f"**{t(f'{_P}.naming.section_title', locale=loc)}**\n"
            f"-# {t(f'{_P}.naming.section_description', locale=loc)}\n"
            + t(f"{_P}.naming.template_line", locale=loc,
                template=config["name_template"], example=example) + "\n"
            + t(f"{_P}.naming.limits_line", locale=loc,
                default=config["default_limit"] or unlimited, max=config["max_limit"])))
        edit_template = ui.Button(
            label=t(f"{_P}.naming.edit_template", locale=loc), style=discord.ButtonStyle.secondary,
            emoji=_pe(EDIT), custom_id=f"{CID}:config:template")
        edit_template.callback = self.on_edit_template
        edit_limits = ui.Button(
            label=t(f"{_P}.naming.edit_limits", locale=loc), style=discord.ButtonStyle.secondary,
            emoji=_pe(EDIT), custom_id=f"{CID}:config:limits")
        edit_limits.callback = self.on_edit_limits
        row = ui.ActionRow()
        row.add_item(edit_template)
        row.add_item(edit_limits)
        row.add_item(self._toggle(f"{_P}.naming.locked", bool(config["default_locked"]),
                                  f"{CID}:config:locked", self.on_locked))
        container.add_item(row)

        # --- Panel actions -------------------------------------------------- #
        self._section(container, "actions")
        enabled = set(config["actions"])
        actions = ui.Select(
            placeholder=t(f"{_P}.actions.placeholder", locale=loc),
            min_values=0, max_values=len(ACTIONS), custom_id=f"{CID}:config:actions",
            options=[discord.SelectOption(
                label=t(f"{_P}.actions.names.{name}", locale=loc)[:100], value=name,
                # Same wording as the panel; the short label is not cut in the closed select.
                description=(t("modules.temp_voice.menu.settings", locale=loc)[:100]
                             if name == "settings" else None),
                emoji=_pe(ACTION_ICONS[name]), default=name in enabled) for name in ACTIONS])
        actions.callback = self.on_actions
        container.add_item(ui.ActionRow(actions))

        # --- Moderator roles ------------------------------------------------ #
        self._section(container, "moderators", max=MAX_MANAGER_ROLES)
        moderators = ui.RoleSelect(
            placeholder=t(f"{_P}.moderators.placeholder", locale=loc),
            min_values=0, max_values=MAX_MANAGER_ROLES, custom_id=f"{CID}:config:moderators")
        if config["manager_role_ids"]:
            moderators.default_values = [discord.Object(id=i) for i in config["manager_role_ids"]]
        moderators.callback = self.on_moderators
        container.add_item(ui.ActionRow(moderators))

        self.add_item(container)

        advanced = ui.Button(
            label=t(f"{_P}.buttons.advanced", locale=loc), style=discord.ButtonStyle.primary,
            emoji=_pe(SETTINGS), custom_id=f"{CID}:config:advanced",
            disabled=self.has_changes)
        advanced.callback = self.on_advanced
        back = ui.Button(
            label=t("modules.config.buttons.back", locale=loc), style=discord.ButtonStyle.secondary,
            emoji=_pe(BACK), custom_id=f"{CID}:config:back", disabled=self.has_changes)
        back.callback = self.on_back
        # Disabled, not hidden, while there are unsaved changes.
        self._nav_row(first=back, extra=advanced)

    # -- callbacks ------------------------------------------------------------- #

    async def on_creators(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = _ids((interaction.data or {}).get("values") or [])[:MAX_CREATORS]
        await self._update(interaction, creator_channel_ids=values)

    async def on_category(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = _ids((interaction.data or {}).get("values") or [])
        await self._update(interaction, category_id=values[0] if values else None)

    async def on_locked(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        working = await self._fresh_working_config(interaction)
        await self._update(interaction, default_locked=not working.get("default_locked"))

    async def on_actions(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        chosen = set((interaction.data or {}).get("values") or [])
        await self._update(interaction, actions=[a for a in ACTIONS if a in chosen])

    async def on_moderators(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        # @everyone (its id is the server's) would open every private channel.
        values = [i for i in _ids((interaction.data or {}).get("values") or [])
                  if i != interaction.guild_id][:MAX_MANAGER_ROLES]
        await self._update(interaction, manager_role_ids=values)

    async def on_edit_template(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        ok, working = await load_before_modal(interaction, self._fresh_working_config(interaction))
        if not ok:
            return
        locale = i18n.get_user_locale(interaction)

        async def submitted(modal_interaction: discord.Interaction, value: str):
            if not await check_guild_perms(modal_interaction):
                return
            working["name_template"] = value or "{user}"
            await ack(modal_interaction)
            await show(modal_interaction,
                       await self._rebuild(modal_interaction, working, has_changes=True))

        await interaction.response.send_modal(
            NameTemplateModal(locale, working["name_template"], submitted))

    async def on_edit_limits(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        ok, working = await load_before_modal(interaction, self._fresh_working_config(interaction))
        if not ok:
            return
        locale = i18n.get_user_locale(interaction)

        async def submitted(modal_interaction: discord.Interaction, default_text: str,
                            max_text: str):
            if not await check_guild_perms(modal_interaction):
                return
            maximum = _bounded(max_text, 2, MAX_USER_LIMIT, working["max_limit"])
            working["max_limit"] = maximum
            # A starting limit above the ceiling would be refused at save time;
            # bring it down instead of sending the admin back to the form.
            working["default_limit"] = min(
                _bounded(default_text, 0, MAX_USER_LIMIT, working["default_limit"]), maximum)
            await ack(modal_interaction)
            await show(modal_interaction,
                       await self._rebuild(modal_interaction, working, has_changes=True))

        await interaction.response.send_modal(
            LimitsModal(locale, working["default_limit"], working["max_limit"], submitted))

    async def on_advanced(self, interaction: discord.Interaction):
        await self._switch(interaction, TempVoiceAdvancedConfigView)

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await open_main_config(interaction)


# =========================================================================== #
# Advanced screen
# =========================================================================== #

class TempVoiceAdvancedConfigView(_TempVoiceConfigBase):
    """Lifetime, ownership, waiting room, log."""

    _ID = "advanced"

    def _single_select(self, container: ui.Container, key: str, choices, current,
                       label_for, callback, **fmt) -> None:
        self._section(container, f"advanced.{key}", **fmt)
        select = ui.Select(
            placeholder=t(f"{_P}.advanced.{key}.placeholder", locale=self.locale),
            min_values=1, max_values=1, custom_id=f"{CID}:advanced:{key}",
            options=[discord.SelectOption(
                label=label_for(choice)[:100], value=str(choice),
                description=self._option_description(key, choice),
                default=str(choice) == str(current)) for choice in choices])
        select.callback = callback
        container.add_item(ui.ActionRow(select))

    def _option_description(self, key: str, choice) -> Optional[str]:
        path = f"{_P}.advanced.{key}.descriptions.{choice}"
        text = t(path, locale=self.locale)
        return None if text == path or text.startswith("[") else text[:100]

    def _build_view(self) -> None:
        self.clear_items()
        loc = self.locale
        config = self.working_config
        container = self._container()
        container.add_item(ui.TextDisplay(_title(t(f"{_P}.advanced.title", locale=loc))))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        self._single_select(
            container, "delay", EMPTY_DELAYS, config["empty_delay"],
            lambda s: t(f"{_P}.advanced.delay.options.{s}", locale=loc), self.on_delay)
        self._single_select(
            container, "per_user", MAX_PER_USER_CHOICES, config["max_per_user"],
            lambda n: t(f"{_P}.advanced.per_user.option", locale=loc, count=n), self.on_per_user)
        self._single_select(
            container, "owner_left", OWNER_LEFT_CHOICES, config["owner_left"],
            lambda c: t(f"{_P}.advanced.owner_left.options.{c}", locale=loc), self.on_owner_left)
        self._single_select(
            container, "waiting", WAITING_ROOM_CHOICES, config["waiting_room"],
            lambda c: t(f"{_P}.advanced.waiting.options.{c}", locale=loc), self.on_waiting)

        self._section(container, "advanced.logs")
        logs = ui.ChannelSelect(
            placeholder=t(f"{_P}.advanced.logs.placeholder", locale=loc),
            channel_types=[discord.ChannelType.text], min_values=0, max_values=1,
            custom_id=f"{CID}:advanced:logs")
        if config["logs_channel_id"]:
            logs.default_values = [discord.Object(id=config["logs_channel_id"])]
        logs.callback = self.on_logs
        container.add_item(ui.ActionRow(logs))
        toggles = ui.ActionRow()
        for kind in ("lifecycle", "settings", "members"):
            toggles.add_item(self._toggle(
                f"{_P}.advanced.logs.{kind}", bool(config[f"log_{kind}"]),
                f"{CID}:advanced:log_{kind}", self._log_toggle(kind)))
        container.add_item(toggles)

        self.add_item(container)

        back = ui.Button(
            label=t("modules.config.buttons.back", locale=loc), style=discord.ButtonStyle.secondary,
            emoji=_pe(BACK), custom_id=f"{CID}:advanced:back", disabled=self.has_changes)
        back.callback = self.on_back
        self._nav_row(first=back)

    # -- callbacks ------------------------------------------------------------- #

    def _log_toggle(self, kind: str):
        async def callback(interaction: discord.Interaction):
            if not await check_guild_perms(interaction):
                return
            working = await self._fresh_working_config(interaction)
            await self._update(interaction, **{f"log_{kind}": not working.get(f"log_{kind}", True)})
        return callback

    @staticmethod
    def _chosen(interaction: discord.Interaction) -> Optional[str]:
        values = (interaction.data or {}).get("values") or []
        return values[0] if values else None

    async def on_delay(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        value = self._chosen(interaction)
        if value is not None and value.isdigit() and int(value) in EMPTY_DELAYS:
            await self._update(interaction, empty_delay=int(value))

    async def on_per_user(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        value = self._chosen(interaction)
        if value is not None and value.isdigit() and int(value) in MAX_PER_USER_CHOICES:
            await self._update(interaction, max_per_user=int(value))

    async def on_owner_left(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        value = self._chosen(interaction)
        if value in OWNER_LEFT_CHOICES:
            await self._update(interaction, owner_left=value)

    async def on_waiting(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        value = self._chosen(interaction)
        if value in WAITING_ROOM_CHOICES:
            await self._update(interaction, waiting_room=value)

    async def on_logs(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = _ids((interaction.data or {}).get("values") or [])
        await self._update(interaction, logs_channel_id=values[0] if values else None)

    async def on_back(self, interaction: discord.Interaction):
        await self._switch(interaction, TempVoiceConfigView)
