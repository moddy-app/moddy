"""
/config screens of the Discord AutoMod module.

Home (the protections and where they stand, alert channel), one screen per
protection, the message filters Moddy applies itself, exemptions (module-wide
or per rule), the escalation steps, and the anti-raid (detections, lockdown).
Every change saves at once and is written into Discord's AutoMod before the
screen is redrawn.

Persistent: yes. Auth: Manage Server in the guild, re-checked on every click.
Each rule has its own static custom_ids, so no DynamicItem is needed.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Mapping, Optional

import discord
from discord import ui

from actions.adapters.slash import result_view, run_interaction
from core.automod.actions import format_duration, parse_duration
from cogs.error_handler import BaseModal, BaseView
from modules.configs._common import (
    ack,
    check_guild_perms,
    config_state,
    crumb,
    module_manage_button,
    open_parent_config,
    show,
    state_accent,
)
from modules.module_manager import STATE_PAUSED
from core.nativeautomod import antiraid, filters
from core.nativeautomod import rules as core
from services import antiraid_service
from services import discord_automod_service as service
from utils.antiraid_views import deadline_line
from utils.bot_permissions import missing_guild_permissions
from utils.discord_automod_views import sanction_label
from utils.emojis import (
    ADD, BACK, CHANNEL_UNLOCK, EDIT, INFO, LOCK, SETTINGS, SHIELD, TOGGLE_OFF, TOGGLE_ON,
    WARNING,
)
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.discord_automod_config")

MODULE_ID = "discord_automod"
_P = "modules.discord_automod.config"
_CID = "moddy:discord_automod"
_MODAL_LIMIT = 4000

#: A filter Moddy cannot apply: it may not delete messages.
NO_DELETE = "no_delete"
_PROBLEMS = (service.LIMIT, service.MISSING, service.FORBIDDEN, service.REJECTED, service.EMPTY,
             NO_DELETE)


def _tc(locale: str, key: str, **kwargs) -> str:
    return t(f"{_P}.{key}", locale=locale, **kwargs)


def _rule_label(locale: str, pid: str) -> str:
    return t(f"modules.discord_automod.rules.{pid}.name", locale=locale)


def _filter_label(locale: str, rule: str) -> str:
    return t(f"modules.discord_automod.filters.{rule}.name", locale=locale)


def _filter_description(locale: str, rule: str) -> str:
    return t(f"modules.discord_automod.filters.{rule}.description", locale=locale)


def _name_of(locale: str, rid: str) -> str:
    """A rule of either family."""
    return _rule_label(locale, rid) if rid in core.PROTECTIONS else _filter_label(locale, rid)


def _rule_of(config: Dict[str, Any], rid: str) -> Dict[str, Any]:
    return config["protections" if rid in core.PROTECTIONS else "filters"][rid]


def _filter_status(guild: Optional[discord.Guild], rule: Mapping[str, Any],
                   state: Optional[str]) -> str:
    if not rule["enabled"]:
        return service.OFF
    if state == STATE_PAUSED:
        return service.PAUSED
    if guild is not None and missing_guild_permissions(guild, ["manage_messages"]):
        return NO_DELETE
    return service.ACTIVE


def _status_line(locale: str, name: str, status: str, rule: Mapping[str, Any]) -> str:
    line = f"{_status_icon(status)} **{name}** · {_tc(locale, f'status.{status}')}"
    if rule["enabled"] and rule["action"] != filters.DELETE:
        line += f" · {sanction_label(locale, rule['action'], rule['duration_seconds'])}"
    return line


def _status_icon(status: str) -> str:
    if status == service.ACTIVE:
        return TOGGLE_ON
    return WARNING if status in _PROBLEMS else TOGGLE_OFF


def _button(label: str, cid: str, callback, *, emoji: Optional[str] = None,
            style=discord.ButtonStyle.secondary, disabled: bool = False) -> ui.Button:
    button = ui.Button(
        label=label[:80], custom_id=cid, style=style, disabled=disabled,
        emoji=discord.PartialEmoji.from_str(emoji) if emoji else None)
    button.callback = callback
    return button


def _sanction_controls(container: ui.Container, locale: str, cid: str,
                       rule: Mapping[str, Any], *, blocked: bool, shell: bool,
                       on_action, on_duration) -> None:
    """The action of one rule and, for a mute or a ban, its length."""
    container.add_item(ui.TextDisplay(
        f"**{_tc(locale, 'sanction.title')}**\n-# {_tc(locale, 'sanction.description')}"))
    action = ui.Select(
        custom_id=f"{cid}:action", min_values=1, max_values=1,
        placeholder=_tc(locale, "sanction.title")[:150],
        options=[
            discord.SelectOption(
                label=t(f"modules.discord_automod.sanction."
                        f"{'block' if blocked and a == filters.DELETE else a}",
                        locale=locale)[:100],
                value=a, default=a == rule["action"])
            for a in filters.ACTIONS
        ])
    action.callback = on_action
    container.add_item(ui.ActionRow(action))

    if rule["action"] not in filters.TIMED_ACTIONS and not shell:
        return
    current = rule["duration_seconds"]
    base = filters.BAN_CHOICES if rule["action"] == filters.BAN else filters.MUTE_CHOICES
    # A value set from the dashboard stays selectable; permanent sorts last.
    choices = sorted(set(base) | ({current} if rule["action"] in filters.TIMED_ACTIONS else set()),
                     key=lambda v: v or 10 ** 12)
    duration = ui.Select(
        custom_id=f"{cid}:duration", min_values=1, max_values=1,
        placeholder=_tc(locale, "sanction.duration")[:150],
        options=[
            discord.SelectOption(
                label=(format_duration(v, locale) if v else
                       t("modules.discord_automod.sanction.permanent", locale=locale))[:100],
                value=str(v), default=v == current)
            for v in choices
        ])
    duration.callback = on_duration
    container.add_item(ui.ActionRow(duration))


def _default_channels(bot, ids) -> list:
    if bot is None:
        return []
    return [c for c in (bot.get_channel(int(i)) for i in ids) if c is not None]


# --------------------------------------------------------------------------- #
# Loading and saving
# --------------------------------------------------------------------------- #

async def _load(bot, guild_id: int):
    saved = await bot.module_manager.get_module_config(guild_id, MODULE_ID)
    return core.normalize_config(saved), config_state(saved)


async def _save(interaction: discord.Interaction,
                mutate: Callable[[Dict[str, Any]], None]) -> bool:
    """Change the stored config, then write it into Discord's AutoMod."""
    bot = interaction.client
    guild_id = interaction.guild_id
    locale = i18n.get_user_locale(interaction)
    config, _ = await _load(bot, guild_id)
    mutate(config)
    config = core.normalize_config(config)
    ok, error = await bot.module_manager.save_module_config(
        guild_id, MODULE_ID, config, actor_id=interaction.user.id, locale=locale)
    if not ok:
        await interaction.followup.send(
            t("modules.config.save.error", locale=locale, error=error), ephemeral=True)
        return False
    instance = await bot.module_manager.get_module_instance(guild_id, MODULE_ID)
    if instance is not None:
        await instance.apply_rules()
    return True


class _Screen(BaseView):
    """Shared by every screen of the module."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    async def _start(self, interaction: discord.Interaction) -> bool:
        if not await check_guild_perms(interaction):
            return False
        await ack(interaction)
        return True


# --------------------------------------------------------------------------- #
# Home
# --------------------------------------------------------------------------- #

class DiscordAutomodConfigView(_Screen):
    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None,
                 user_id: Optional[int] = None, locale: str = "en-US",
                 config: Optional[Mapping[str, Any]] = None,
                 statuses: Optional[Mapping[str, str]] = None,
                 state: Optional[str] = None,
                 lockdown: Optional[Mapping[str, Any]] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.locale = locale
        self.current_config = core.normalize_config(config)
        self.statuses = dict(statuses or {})
        self.state = state
        self.lockdown = lockdown
        self._build_view()

    @classmethod
    async def create(cls, bot, guild_id: int, user_id: Optional[int], locale: str):
        config, state = await _load(bot, guild_id)
        guild = bot.get_guild(guild_id)
        statuses = {}
        if guild is not None:
            statuses = await service.get_service(bot).status(
                guild, config, paused=state == STATE_PAUSED)
        lockdown = await antiraid_service.get_service(bot).lockdown(guild_id)
        return cls(bot, guild_id, user_id, locale, config, statuses, state, lockdown)

    def _build_view(self):
        self.clear_items()
        loc = self.locale
        container = ui.Container(accent_colour=state_accent(self.state))
        container.add_item(crumb(loc, MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {SHIELD} {_tc(loc, 'title')}"))
        container.add_item(ui.TextDisplay(_tc(loc, "description")))
        if self.lockdown:
            container.add_item(ui.TextDisplay(
                f"{LOCK} **{_tc(loc, 'raid.active')}** · {deadline_line(loc, self.lockdown)}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        lines, problems = [], []
        for pid in core.PROTECTIONS:
            status = self.statuses.get(pid, service.OFF)
            lines.append(_status_line(loc, _rule_label(loc, pid), status,
                                      self.current_config["protections"][pid]))
            if status in (service.LIMIT, service.FORBIDDEN, service.REJECTED) \
                    and status not in problems:
                problems.append(status)
        container.add_item(ui.TextDisplay("\n".join(lines)))
        for status in problems:
            container.add_item(ui.TextDisplay(f"-# {INFO} {_tc(loc, f'status_help.{status}')}"))

        select = ui.Select(
            placeholder=_tc(loc, "choose")[:150],
            custom_id=f"{_CID}:home:protection",
            options=[
                discord.SelectOption(
                    label=_rule_label(loc, pid)[:100], value=pid,
                    description=t(f"modules.discord_automod.rules.{pid}.description",
                                  locale=loc)[:100])
                for pid in core.PROTECTIONS
            ],
        )
        select.callback = self.on_protection
        container.add_item(ui.ActionRow(select))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        running = sum(self.current_config["filters"][r]["enabled"] for r in filters.FILTERS)
        container.add_item(ui.TextDisplay(
            f"**{_tc(loc, 'filters.title')}** · "
            f"{_tc(loc, 'filters.count', count=running, total=len(filters.FILTERS))}\n"
            f"-# {_tc(loc, 'filters.description')}"))
        container.add_item(ui.ActionRow(_button(
            _tc(loc, "buttons.filters"), f"{_CID}:home:filters", self.on_filters,
            emoji=SETTINGS)))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        container.add_item(ui.TextDisplay(
            f"**{_tc(loc, 'alerts.title')}**\n-# {_tc(loc, 'alerts.description')}"))
        channels = ui.ChannelSelect(
            placeholder=_tc(loc, "alerts.placeholder")[:150],
            channel_types=[discord.ChannelType.text], min_values=0, max_values=1,
            custom_id=f"{_CID}:home:alerts")
        channel_id = self.current_config["alert_channel_id"]
        defaults = _default_channels(self.bot, [channel_id] if channel_id else [])
        if defaults:
            channels.default_values = defaults
        channels.callback = self.on_alerts
        container.add_item(ui.ActionRow(channels))

        container.add_item(ui.ActionRow(
            _button(_tc(loc, "buttons.exemptions"), f"{_CID}:home:exemptions",
                    self.on_exemptions, emoji=SETTINGS),
            _button(_tc(loc, "buttons.escalation"), f"{_CID}:home:escalation",
                    self.on_escalation, emoji=SETTINGS),
            _button(_tc(loc, "buttons.antiraid"), f"{_CID}:home:antiraid",
                    self.on_antiraid, emoji=SHIELD),
        ))
        self.add_item(container)

        footer = ui.ActionRow(_button(
            t("modules.config.buttons.back", locale=loc), f"{_CID}:home:back",
            self.on_back, emoji=BACK))
        # The shell registers the menu too, so its ids survive a restart.
        if self.state is not None or self.bot is None:
            footer.add_item(module_manage_button(MODULE_ID, loc, state=self.state))
        self.add_item(footer)

    async def on_protection(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        pid = (interaction.data.get("values") or [core.WORDS])[0]
        await show(interaction, await ProtectionView.create(interaction, pid))

    async def on_alerts(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        values = interaction.data.get("values") or []

        def mutate(config):
            config["alert_channel_id"] = int(values[0]) if values else None

        await _save(interaction, mutate)
        await _show_home(interaction)

    async def on_filters(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await show(interaction, await FiltersView.create(interaction))

    async def on_exemptions(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await show(interaction, await ExemptionsView.create(interaction))

    async def on_escalation(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await show(interaction, await EscalationView.create(interaction))

    async def on_antiraid(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await show(interaction, await AntiraidView.create(interaction))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await open_parent_config(interaction, MODULE_ID)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())


async def _show_home(interaction: discord.Interaction):
    view = await DiscordAutomodConfigView.create(
        interaction.client, interaction.guild_id, interaction.user.id,
        i18n.get_user_locale(interaction))
    await show(interaction, view)


# --------------------------------------------------------------------------- #
# One protection
# --------------------------------------------------------------------------- #

class ProtectionView(_Screen):
    __persistent__ = True

    def __init__(self, bot=None, guild_id: Optional[int] = None, locale: str = "en-US",
                 pid: str = core.WORDS, config: Optional[Mapping[str, Any]] = None,
                 status: str = service.OFF):
        super().__init__()
        self.bot = bot
        self.guild_id = guild_id
        self.locale = locale
        self.pid = pid
        self.current_config = core.normalize_config(config)
        self.status = status
        self._build_view()

    @classmethod
    async def create(cls, interaction: discord.Interaction, pid: str):
        bot = interaction.client
        pid = pid if pid in core.PROTECTIONS else core.WORDS
        config, state = await _load(bot, interaction.guild_id)
        statuses = await service.get_service(bot).status(
            interaction.guild, config, paused=state == STATE_PAUSED)
        return cls(bot, interaction.guild_id, i18n.get_user_locale(interaction), pid,
                   config, statuses.get(pid, service.OFF))

    def _words(self, words: List[str]) -> str:
        if not words:
            return _tc(self.locale, "values.none")
        shown = ", ".join(f"||`{w.replace('`', '')}`||" for w in words[:8])
        more = f" +{len(words) - 8}" if len(words) > 8 else ""
        return f"`{len(words)}` · {shown}{more}"

    def _plain_list(self, entries: List[str]) -> str:
        if not entries:
            return _tc(self.locale, "values.none")
        shown = ", ".join(f"`{e.replace('`', '')}`" for e in entries[:8])
        more = f" +{len(entries) - 8}" if len(entries) > 8 else ""
        return f"{shown}{more}"

    def _values(self) -> List[str]:
        """Settings edited in a modal: the only place they can be read."""
        loc, pid = self.locale, self.pid
        protection = self.current_config["protections"][pid]
        lines = []

        def line(key: str, value: str):
            lines.append(f"**{_tc(loc, f'values.{key}')}** {value}")

        if pid in (core.WORDS, core.PROFILES):
            line("words", self._words(protection["words"]))
        if pid in (core.WORDS, core.PRESETS, core.PROFILES):
            line("allowed", self._words(protection["allowed"]))
        elif pid == core.INVITES:
            line("allowed_invites", self._plain_list(protection["allowed"]))
        elif pid == core.LINKS:
            line("allowed_domains", self._plain_list(protection["allowed"]))
        if pid == core.WORDS:
            chosen = [_tc(loc, f"options.{name}.label")
                      for name in ("partial", "anti_bypass") if protection[name]]
            line("options", ", ".join(chosen) or _tc(loc, "values.none"))
        if pid == core.MENTIONS:
            line("limit", f"`{protection['limit']}`")
            line("raid", _tc(loc, "values.on" if protection["raid_protection"] else "values.off"))
        if pid == core.SCAMS:
            line("domains", f"`{len(core.SCAM_DOMAINS)}`")
        if pid in core.MESSAGE_PROTECTIONS:
            text = protection["message"]
            line("message", f"`{text.replace('`', '')}`" if text
                 else _tc(loc, "values.default_message"))
        return lines

    def _build_view(self):
        self.clear_items()
        loc, pid = self.locale, self.pid
        protection = self.current_config["protections"][pid]
        cid = f"{_CID}:{pid}"

        container = ui.Container(accent_colour=state_accent(None))
        container.add_item(crumb(loc, MODULE_ID, _rule_label(loc, pid)))
        container.add_item(ui.TextDisplay(f"### {SHIELD} {_rule_label(loc, pid)}"))
        container.add_item(ui.TextDisplay(
            t(f"modules.discord_automod.rules.{pid}.description", locale=loc)))
        container.add_item(ui.TextDisplay(
            f"{_status_icon(self.status)} {_tc(loc, f'status.{self.status}')}"))
        if self.status in (service.LIMIT, service.FORBIDDEN, service.REJECTED, service.EMPTY):
            container.add_item(ui.TextDisplay(
                f"-# {INFO} {_tc(loc, f'status_help.{self.status}')}"))
        values = self._values()
        if values:
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(ui.TextDisplay("\n".join(values)))

        if pid == core.PRESETS:
            categories = ui.Select(
                placeholder=_tc(loc, "categories.placeholder")[:150],
                custom_id=f"{cid}:categories", min_values=0,
                max_values=len(core.PRESET_CATEGORIES),
                options=[
                    discord.SelectOption(
                        label=_tc(loc, f"categories.{c}")[:100], value=c,
                        default=c in protection["categories"])
                    for c in core.PRESET_CATEGORIES
                ])
            categories.callback = self.on_categories
            container.add_item(ui.ActionRow(categories))

        _sanction_controls(container, loc, cid, protection, blocked=True,
                           shell=self.bot is None, on_action=self.on_action,
                           on_duration=self.on_duration)

        enabled = protection["enabled"]
        row = ui.ActionRow(_button(
            _tc(loc, "buttons.disable" if enabled else "buttons.enable"), f"{cid}:toggle",
            self.on_toggle, emoji=TOGGLE_ON if enabled else TOGGLE_OFF,
            style=discord.ButtonStyle.secondary if enabled else discord.ButtonStyle.success))
        if pid not in (core.SCAMS, core.SPAM):
            row.add_item(_button(_tc(loc, "buttons.edit"), f"{cid}:edit", self.on_edit, emoji=EDIT))
        if pid in core.MESSAGE_PROTECTIONS:
            row.add_item(_button(
                _tc(loc, "buttons.message"), f"{cid}:message", self.on_message, emoji=EDIT))
        row.add_item(_button(
            _tc(loc, "buttons.exemptions"), f"{cid}:exempt", self.on_exempt, emoji=SETTINGS))
        container.add_item(row)
        self.add_item(container)

        self.add_item(ui.ActionRow(_button(
            t("modules.config.buttons.back", locale=loc), f"{cid}:back", self.on_back,
            emoji=BACK)))

    async def on_action(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        values = interaction.data.get("values") or [filters.DELETE]
        # The length belongs to the action: a new one starts from its default.
        await self._change(interaction, action=values[0], duration_seconds=0)

    async def on_duration(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        values = interaction.data.get("values") or ["0"]
        await self._change(interaction, duration_seconds=int(values[0]))

    async def on_exempt(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await show(interaction, await ExemptionsView.create(interaction, self.pid))

    async def _redraw(self, interaction: discord.Interaction):
        await show(interaction, await ProtectionView.create(interaction, self.pid))

    async def _change(self, interaction: discord.Interaction, **values):
        pid = self.pid

        def mutate(config):
            config["protections"][pid].update(values)

        await _save(interaction, mutate)
        await self._redraw(interaction)

    async def on_toggle(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        config, _ = await _load(interaction.client, interaction.guild_id)
        protection = config["protections"][self.pid]
        enable = not protection["enabled"]
        # Nothing to block yet: ask for the list first, and switch on with it.
        if enable and self.pid in (core.WORDS, core.PROFILES) and not protection["words"]:
            await interaction.response.send_modal(ProtectionModal(
                self.pid, i18n.get_user_locale(interaction), protection, enable=True))
            return
        await ack(interaction)
        await self._change(interaction, enabled=enable)

    async def on_categories(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await self._change(interaction, categories=list(interaction.data.get("values") or []))

    async def on_edit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        config, _ = await _load(interaction.client, interaction.guild_id)
        await interaction.response.send_modal(ProtectionModal(
            self.pid, i18n.get_user_locale(interaction), config["protections"][self.pid]))

    async def on_message(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        config, _ = await _load(interaction.client, interaction.guild_id)
        await interaction.response.send_modal(BlockMessageModal(
            self.pid, i18n.get_user_locale(interaction), config["protections"][self.pid]))

    async def on_back(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await _show_home(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        for pid in core.PROTECTIONS:
            bot.add_view(cls(pid=pid))


class ProtectionModal(BaseModal):
    """What a protection matches. Fields depend on the protection."""

    def __init__(self, pid: str, locale: str, protection: Mapping[str, Any], *,
                 enable: bool = False):
        super().__init__(title=_rule_label(locale, pid)[:45])
        self.pid = pid
        self.locale = locale
        self.enable = enable
        self.current = dict(protection)
        self.words = self.allowed = self.limit = self.raid = self.options = None

        if pid in (core.WORDS, core.PROFILES):
            self.words = self._list_field("words", protection["words"], required=enable)
        if "allowed" in protection:
            key = {core.INVITES: "allowed_invites",
                   core.LINKS: "allowed_domains"}.get(pid, "allowed")
            self.allowed = self._list_field(key, protection["allowed"])
        if pid == core.MENTIONS:
            self.limit = ui.TextInput(default=str(protection["limit"]), max_length=2)
            self.add_item(ui.Label(
                text=_tc(locale, "modal.limit.label")[:45],
                description=_tc(locale, "modal.limit.description")[:100], component=self.limit))
            self.raid = ui.Select(options=[
                discord.SelectOption(
                    label=_tc(locale, f"values.{value}"), value=value,
                    default=(value == "on") == protection["raid_protection"])
                for value in ("on", "off")])
            self.add_item(ui.Label(
                text=_tc(locale, "modal.raid.label")[:45],
                description=_tc(locale, "modal.raid.description")[:100], component=self.raid))
        if pid == core.WORDS:
            self.options = ui.Select(
                required=False, min_values=0, max_values=2,
                placeholder=_tc(locale, "options.placeholder")[:150],
                options=[
                    discord.SelectOption(
                        label=_tc(locale, f"options.{name}.label")[:100],
                        description=_tc(locale, f"options.{name}.description")[:100],
                        value=name, default=protection[name])
                    for name in ("partial", "anti_bypass")])
            self.add_item(ui.Label(text=_tc(locale, "options.label")[:45], component=self.options))

    def _list_field(self, key: str, entries: List[str], *, required: bool = False) -> ui.TextInput:
        joined = "\n".join(entries)
        # A list too long for a modal (set from the dashboard) is not
        # prefilled; leaving the field empty then keeps it.
        fits = len(joined) <= _MODAL_LIMIT
        field = ui.TextInput(
            style=discord.TextStyle.paragraph, required=required, max_length=_MODAL_LIMIT,
            default=joined if fits else None,
            placeholder=_tc(self.locale, "modal.keep" if not fits else f"modal.{key}.placeholder")[:100])
        self.add_item(ui.Label(
            text=_tc(self.locale, f"modal.{key}.label")[:45],
            description=_tc(self.locale, f"modal.{key}.description")[:100], component=field))
        return field

    def _read_list(self, field: ui.TextInput, key: str) -> Any:
        too_long = len("\n".join(self.current[key])) > _MODAL_LIMIT
        return self.current[key] if too_long and not field.value.strip() else field.value

    def values(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if self.words is not None:
            out["words"] = self._read_list(self.words, "words")
        if self.allowed is not None:
            out["allowed"] = self._read_list(self.allowed, "allowed")
        if self.limit is not None:
            out["limit"] = self.limit.value.strip()
        if self.raid is not None:
            out["raid_protection"] = (self.raid.values or ["on"])[0] == "on"
        if self.options is not None:
            out["partial"] = "partial" in self.options.values
            out["anti_bypass"] = "anti_bypass" in self.options.values
        if self.enable:
            out["enabled"] = True
        return out

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        values, pid = self.values(), self.pid

        def mutate(config):
            config["protections"][pid].update(values)

        await _save(interaction, mutate)
        await show(interaction, await ProtectionView.create(interaction, pid))


class BlockMessageModal(BaseModal):
    def __init__(self, pid: str, locale: str, protection: Mapping[str, Any]):
        super().__init__(title=_tc(locale, "modal.message.title")[:45])
        self.pid = pid
        self.message = ui.TextInput(
            required=False, max_length=core.MAX_MESSAGE_LENGTH,
            default=protection.get("message") or None,
            placeholder=t(f"modules.discord_automod.rules.{pid}.blocked", locale=locale)[:100])
        self.add_item(ui.Label(
            text=_tc(locale, "modal.message.label")[:45],
            description=_tc(locale, "modal.message.description")[:100], component=self.message))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        pid, text = self.pid, self.message.value

        def mutate(config):
            config["protections"][pid]["message"] = text

        await _save(interaction, mutate)
        await show(interaction, await ProtectionView.create(interaction, pid))


# --------------------------------------------------------------------------- #
# Exemptions
# --------------------------------------------------------------------------- #

class ExemptionsView(_Screen):
    """Module-wide without ``rule``; otherwise that rule's own exemptions."""

    __persistent__ = True

    def __init__(self, bot=None, guild: Optional[discord.Guild] = None, locale: str = "en-US",
                 config: Optional[Mapping[str, Any]] = None, rule: Optional[str] = None):
        super().__init__()
        self.bot = bot
        self.guild = guild
        self.locale = locale
        self.current_config = core.normalize_config(config)
        self.rule = rule
        self._build_view()

    @classmethod
    async def create(cls, interaction: discord.Interaction, rule: Optional[str] = None):
        config, _ = await _load(interaction.client, interaction.guild_id)
        return cls(interaction.client, interaction.guild,
                   i18n.get_user_locale(interaction), config, rule)

    def _build_view(self):
        self.clear_items()
        loc, rule = self.locale, self.rule
        scope = _rule_of(self.current_config, rule) if rule else self.current_config
        cid = f"{_CID}:{rule}:exempt" if rule else f"{_CID}:exempt"
        path = [_name_of(loc, rule)] if rule else []

        container = ui.Container(accent_colour=state_accent(None))
        container.add_item(crumb(loc, MODULE_ID, *path, _tc(loc, "buttons.exemptions")))
        container.add_item(ui.TextDisplay(f"### {SETTINGS} {_tc(loc, 'exemptions.title')}"))
        container.add_item(ui.TextDisplay(
            _tc(loc, "exemptions.rule_description" if rule else "exemptions.description")))

        container.add_item(ui.TextDisplay(f"**{_tc(loc, 'exemptions.roles')}**"))
        roles = ui.RoleSelect(
            custom_id=f"{cid}:roles", min_values=0, max_values=core.MAX_EXEMPT_ROLES,
            placeholder=_tc(loc, "exemptions.roles_placeholder")[:150])
        if self.guild is not None:
            defaults = [r for r in map(self.guild.get_role, scope["exempt_role_ids"])
                        if r is not None]
            if defaults:
                roles.default_values = defaults
        roles.callback = self.on_roles
        container.add_item(ui.ActionRow(roles))

        container.add_item(ui.TextDisplay(f"**{_tc(loc, 'exemptions.channels')}**"))
        channels = ui.ChannelSelect(
            custom_id=f"{cid}:channels", min_values=0, max_values=25,
            channel_types=[discord.ChannelType.text, discord.ChannelType.voice,
                           discord.ChannelType.category, discord.ChannelType.forum,
                           discord.ChannelType.news],
            placeholder=_tc(loc, "exemptions.channels_placeholder")[:150])
        defaults = _default_channels(self.bot, scope["exempt_channel_ids"][:25])
        if defaults:
            channels.default_values = defaults
        channels.callback = self.on_channels
        container.add_item(ui.ActionRow(channels))
        self.add_item(container)

        self.add_item(ui.ActionRow(_button(
            t("modules.config.buttons.back", locale=loc), f"{cid}:back", self.on_back,
            emoji=BACK)))

    async def _set(self, interaction: discord.Interaction, key: str):
        if not await self._start(interaction):
            return
        ids = [int(v) for v in interaction.data.get("values") or []]
        rule = self.rule

        def mutate(config):
            (_rule_of(config, rule) if rule else config)[key] = ids

        await _save(interaction, mutate)
        await show(interaction, await ExemptionsView.create(interaction, rule))

    async def on_roles(self, interaction: discord.Interaction):
        await self._set(interaction, "exempt_role_ids")

    async def on_channels(self, interaction: discord.Interaction):
        await self._set(interaction, "exempt_channel_ids")

    async def on_back(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        if self.rule is None:
            await _show_home(interaction)
        elif self.rule in core.PROTECTIONS:
            await show(interaction, await ProtectionView.create(interaction, self.rule))
        else:
            await show(interaction, await FilterView.create(interaction, self.rule))

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())
        for rule in (*core.PROTECTIONS, *filters.FILTERS):
            bot.add_view(cls(rule=rule))


# --------------------------------------------------------------------------- #
# Message filters (applied by Moddy)
# --------------------------------------------------------------------------- #

class FiltersView(_Screen):
    __persistent__ = True

    def __init__(self, bot=None, guild: Optional[discord.Guild] = None, locale: str = "en-US",
                 config: Optional[Mapping[str, Any]] = None, state: Optional[str] = None):
        super().__init__()
        self.bot = bot
        self.guild = guild
        self.locale = locale
        self.current_config = core.normalize_config(config)
        self.state = state
        self._build_view()

    @classmethod
    async def create(cls, interaction: discord.Interaction):
        config, state = await _load(interaction.client, interaction.guild_id)
        return cls(interaction.client, interaction.guild,
                   i18n.get_user_locale(interaction), config, state)

    def _build_view(self):
        self.clear_items()
        loc = self.locale
        container = ui.Container(accent_colour=state_accent(None))
        container.add_item(crumb(loc, MODULE_ID, _tc(loc, "buttons.filters")))
        container.add_item(ui.TextDisplay(f"### {SHIELD} {_tc(loc, 'filters.title')}"))
        container.add_item(ui.TextDisplay(_tc(loc, "filters.description")))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        lines, statuses = [], set()
        for rule in filters.FILTERS:
            settings = self.current_config["filters"][rule]
            status = _filter_status(self.guild, settings, self.state)
            statuses.add(status)
            lines.append(_status_line(loc, _filter_label(loc, rule), status, settings))
        container.add_item(ui.TextDisplay("\n".join(lines)))
        if NO_DELETE in statuses:
            container.add_item(ui.TextDisplay(
                f"-# {INFO} {_tc(loc, f'status_help.{NO_DELETE}')}"))

        select = ui.Select(
            placeholder=_tc(loc, "filters.choose")[:150], custom_id=f"{_CID}:filters:choose",
            options=[
                discord.SelectOption(
                    label=_filter_label(loc, rule)[:100], value=rule,
                    description=_filter_description(loc, rule)[:100])
                for rule in filters.FILTERS
            ])
        select.callback = self.on_choose
        container.add_item(ui.ActionRow(select))
        self.add_item(container)

        self.add_item(ui.ActionRow(_button(
            t("modules.config.buttons.back", locale=loc), f"{_CID}:filters:back", self.on_back,
            emoji=BACK)))

    async def on_choose(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        chosen = (interaction.data.get("values") or [filters.FLOOD])[0]
        await show(interaction, await FilterView.create(interaction, chosen))

    async def on_back(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await _show_home(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())


class FilterView(_Screen):
    __persistent__ = True

    def __init__(self, bot=None, guild: Optional[discord.Guild] = None, locale: str = "en-US",
                 rule: str = filters.FLOOD, config: Optional[Mapping[str, Any]] = None,
                 state: Optional[str] = None):
        super().__init__()
        self.bot = bot
        self.guild = guild
        self.locale = locale
        self.rule = rule
        self.current_config = core.normalize_config(config)
        self.state = state
        self._build_view()

    @classmethod
    async def create(cls, interaction: discord.Interaction, rule: str):
        rule = rule if rule in filters.FILTERS else filters.FLOOD
        config, state = await _load(interaction.client, interaction.guild_id)
        return cls(interaction.client, interaction.guild,
                   i18n.get_user_locale(interaction), rule, config, state)

    def _values(self) -> List[str]:
        """Thresholds are edited in a modal: the only place they can be read."""
        loc, rule = self.locale, self.rule
        settings = self.current_config["filters"][rule]
        lines = [f"**{t(f'modules.discord_automod.filters.{rule}.fields.{name}', locale=loc)}** "
                 f"`{settings[name]}`" for name in filters.THRESHOLDS[rule]]
        if rule == filters.FILES:
            names = " ".join(f"`{e}`" for e in filters.DANGEROUS_EXTENSIONS)
            lines.append(f"**{_tc(loc, 'filters.extensions')}** {names}")
        return lines

    def _build_view(self):
        self.clear_items()
        loc, rule = self.locale, self.rule
        settings = self.current_config["filters"][rule]
        cid = f"{_CID}:{rule}"
        name = _filter_label(loc, rule)
        status = _filter_status(self.guild, settings, self.state)

        container = ui.Container(accent_colour=state_accent(None))
        container.add_item(crumb(loc, MODULE_ID, _tc(loc, "buttons.filters"), name))
        container.add_item(ui.TextDisplay(f"### {SHIELD} {name}"))
        container.add_item(ui.TextDisplay(_filter_description(loc, rule)))
        container.add_item(ui.TextDisplay(
            f"{_status_icon(status)} {_tc(loc, f'status.{status}')}"))
        if status == NO_DELETE:
            container.add_item(ui.TextDisplay(f"-# {INFO} {_tc(loc, f'status_help.{status}')}"))
        values = self._values()
        if values:
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(ui.TextDisplay("\n".join(values)))

        _sanction_controls(container, loc, cid, settings, blocked=False,
                           shell=self.bot is None, on_action=self.on_action,
                           on_duration=self.on_duration)

        enabled = settings["enabled"]
        row = ui.ActionRow(_button(
            _tc(loc, "buttons.disable" if enabled else "buttons.enable"), f"{cid}:toggle",
            self.on_toggle, emoji=TOGGLE_ON if enabled else TOGGLE_OFF,
            style=discord.ButtonStyle.secondary if enabled else discord.ButtonStyle.success))
        if filters.THRESHOLDS[rule]:
            row.add_item(_button(_tc(loc, "buttons.edit"), f"{cid}:edit", self.on_edit,
                                 emoji=EDIT))
        row.add_item(_button(
            _tc(loc, "buttons.exemptions"), f"{cid}:exempt", self.on_exempt, emoji=SETTINGS))
        container.add_item(row)
        self.add_item(container)

        self.add_item(ui.ActionRow(_button(
            t("modules.config.buttons.back", locale=loc), f"{cid}:back", self.on_back,
            emoji=BACK)))

    async def _change(self, interaction: discord.Interaction, **values):
        rule = self.rule

        def mutate(config):
            config["filters"][rule].update(values)

        await _save(interaction, mutate)
        await show(interaction, await FilterView.create(interaction, rule))

    async def on_toggle(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        config, _ = await _load(interaction.client, interaction.guild_id)
        await self._change(interaction, enabled=not config["filters"][self.rule]["enabled"])

    async def on_action(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        values = interaction.data.get("values") or [filters.DELETE]
        await self._change(interaction, action=values[0], duration_seconds=0)

    async def on_duration(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        values = interaction.data.get("values") or ["0"]
        await self._change(interaction, duration_seconds=int(values[0]))

    async def on_edit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        config, _ = await _load(interaction.client, interaction.guild_id)
        await interaction.response.send_modal(FilterModal(
            self.rule, i18n.get_user_locale(interaction), config["filters"][self.rule]))

    async def on_exempt(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await show(interaction, await ExemptionsView.create(interaction, self.rule))

    async def on_back(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await show(interaction, await FiltersView.create(interaction))

    @classmethod
    def register_persistent(cls, bot) -> None:
        for rule in filters.FILTERS:
            bot.add_view(cls(rule=rule))


class FilterModal(BaseModal):
    def __init__(self, rule: str, locale: str, settings: Mapping[str, Any]):
        super().__init__(title=_filter_label(locale, rule)[:45])
        self.rule = rule
        self.locale = locale
        self.fields: Dict[str, ui.TextInput] = {}
        for name, (_, low, high) in filters.THRESHOLDS[rule].items():
            field = ui.TextInput(default=str(settings[name]), max_length=3)
            self.fields[name] = field
            label = t(f"modules.discord_automod.filters.{rule}.fields.{name}", locale=locale)
            self.add_item(ui.Label(
                text=label.rstrip(" :")[:45],
                description=_tc(locale, "raid.modal.range", low=low, high=high)[:100],
                component=field))

    def values(self) -> Optional[Dict[str, int]]:
        """The numbers typed, or None when one is unreadable or out of range."""
        out = {}
        for name, field in self.fields.items():
            text = field.value.strip()
            _, low, high = filters.THRESHOLDS[self.rule][name]
            if not text.isdigit() or not low <= int(text) <= high:
                return None
            out[name] = int(text)
        return out

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = self.values()
        if values is None:
            await interaction.response.send_message(
                f"{WARNING} {_tc(self.locale, 'raid.modal.invalid')}", ephemeral=True)
            return
        await ack(interaction)
        rule = self.rule

        def mutate(config):
            config["filters"][rule].update(values)

        await _save(interaction, mutate)
        await show(interaction, await FilterView.create(interaction, rule))


# --------------------------------------------------------------------------- #
# Escalation
# --------------------------------------------------------------------------- #

def _window_label(locale: str, minutes: int) -> str:
    return format_duration(minutes * 60, locale)


def step_line(locale: str, step: Mapping[str, Any]) -> str:
    action = _tc(locale, f"escalation.actions.{step['action']}")
    length = ""
    if step["action"] in core.TIMED_ACTIONS:
        seconds = step["duration_seconds"]
        length = (f" `{format_duration(seconds, locale)}`" if seconds
                  else f" {_tc(locale, 'escalation.permanent')}")
    return _tc(locale, "escalation.step", count=step["count"], action=action) + length


class EscalationView(_Screen):
    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US",
                 config: Optional[Mapping[str, Any]] = None):
        super().__init__()
        self.bot = bot
        self.locale = locale
        self.current_config = core.normalize_config(config)
        self._build_view()

    @classmethod
    async def create(cls, interaction: discord.Interaction):
        config, _ = await _load(interaction.client, interaction.guild_id)
        return cls(interaction.client, i18n.get_user_locale(interaction), config)

    def _build_view(self):
        self.clear_items()
        loc = self.locale
        escalation = self.current_config["escalation"]
        steps, window = escalation["steps"], escalation["window_minutes"]

        container = ui.Container(accent_colour=state_accent(None))
        container.add_item(crumb(loc, MODULE_ID, _tc(loc, "buttons.escalation")))
        container.add_item(ui.TextDisplay(f"### {SETTINGS} {_tc(loc, 'escalation.title')}"))
        container.add_item(ui.TextDisplay(_tc(loc, "escalation.description")))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(
            "\n".join(step_line(loc, s) for s in steps) if steps
            else _tc(loc, "escalation.empty")))

        container.add_item(ui.TextDisplay(f"**{_tc(loc, 'escalation.window')}**"))
        window_select = ui.Select(
            custom_id=f"{_CID}:escalation:window", min_values=1, max_values=1,
            placeholder=_tc(loc, "escalation.window")[:150],
            options=[
                discord.SelectOption(label=_window_label(loc, m)[:100], value=str(m),
                                     default=m == window)
                for m in sorted(set(core.WINDOW_CHOICES) | {window})
            ])
        window_select.callback = self.on_window
        container.add_item(ui.ActionRow(window_select))

        if steps or self.bot is None:
            remove = ui.Select(
                custom_id=f"{_CID}:escalation:remove", min_values=1, max_values=1,
                placeholder=_tc(loc, "escalation.remove")[:150],
                options=[
                    discord.SelectOption(
                        label=_tc(loc, "escalation.option", count=s["count"],
                                  action=_tc(loc, f"escalation.actions.{s['action']}"))[:100],
                        value=str(s["count"]))
                    for s in steps
                ] or [discord.SelectOption(label="-", value="0")])
            remove.callback = self.on_remove
            container.add_item(ui.ActionRow(remove))

        container.add_item(ui.ActionRow(_button(
            _tc(loc, "buttons.add_step"), f"{_CID}:escalation:add", self.on_add, emoji=ADD,
            style=discord.ButtonStyle.success,
            disabled=len(steps) >= core.MAX_STEPS)))
        self.add_item(container)

        self.add_item(ui.ActionRow(_button(
            t("modules.config.buttons.back", locale=loc), f"{_CID}:escalation:back",
            self.on_back, emoji=BACK)))

    async def _change(self, interaction: discord.Interaction, mutate):
        await _save(interaction, mutate)
        await show(interaction, await EscalationView.create(interaction))

    async def on_window(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        minutes = int((interaction.data.get("values") or [core.DEFAULT_WINDOW])[0])

        def mutate(config):
            config["escalation"]["window_minutes"] = minutes

        await self._change(interaction, mutate)

    async def on_remove(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        count = int((interaction.data.get("values") or ["0"])[0])

        def mutate(config):
            config["escalation"]["steps"] = [
                s for s in config["escalation"]["steps"] if s["count"] != count]

        await self._change(interaction, mutate)

    async def on_add(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await interaction.response.send_modal(StepModal(i18n.get_user_locale(interaction)))

    async def on_back(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await _show_home(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())


class StepModal(BaseModal):
    def __init__(self, locale: str):
        super().__init__(title=_tc(locale, "modal.step.title")[:45])
        self.locale = locale
        self.count = ui.TextInput(max_length=2, placeholder="3")
        self.add_item(ui.Label(
            text=_tc(locale, "modal.step.count")[:45],
            description=_tc(locale, "modal.step.count_description")[:100], component=self.count))
        self.action = ui.Select(options=[
            discord.SelectOption(label=_tc(locale, f"escalation.actions.{a}"), value=a)
            for a in core.ESCALATION_ACTIONS])
        self.add_item(ui.Label(text=_tc(locale, "modal.step.action")[:45], component=self.action))
        self.duration = ui.TextInput(required=False, max_length=20, placeholder="1h, 7d")
        self.add_item(ui.Label(
            text=_tc(locale, "modal.step.duration")[:45],
            description=_tc(locale, "modal.step.duration_description")[:100],
            component=self.duration))

    def step(self) -> Optional[Dict[str, Any]]:
        """The step typed, or None when the count or the duration is unreadable."""
        count = self.count.value.strip()
        if not count.isdigit() or not 1 <= int(count) <= core.MAX_STEP_COUNT:
            return None
        raw = self.duration.value.strip()
        seconds = parse_duration(raw) if raw else 0
        if seconds is None:
            return None
        action = (self.action.values or ["warn"])[0]
        return {"count": int(count), "action": action, "duration_seconds": seconds}

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        step = self.step()
        if step is None:
            await interaction.response.send_message(
                f"{WARNING} {_tc(self.locale, 'modal.step.invalid', max=core.MAX_STEP_COUNT)}",
                ephemeral=True)
            return
        await ack(interaction)

        def mutate(config):
            # One step per count: adding it again replaces it.
            steps = [s for s in config["escalation"]["steps"] if s["count"] != step["count"]]
            config["escalation"]["steps"] = steps + [step]

        await _save(interaction, mutate)
        await show(interaction, await EscalationView.create(interaction))


# --------------------------------------------------------------------------- #
# Anti-raid
# --------------------------------------------------------------------------- #

_LOCKDOWN_OPTIONS = ("pause_invites", "lock_channels", "kick_new_joins")


def detection_summary(locale: str, rule: Mapping[str, Any]) -> str:
    if not rule["enabled"]:
        return _tc(locale, "status.off")
    return _tc(locale, "raid.summary", joins=rule["joins"], seconds=rule["seconds"],
               action=_tc(locale, f"raid.actions.{rule['action']}.label"))


def _detection_name(locale: str, detection: str) -> str:
    return t(f"modules.discord_automod.antiraid.detections.{detection}.name", locale=locale)


def _detection_description(locale: str, detection: str) -> str:
    return t(f"modules.discord_automod.antiraid.detections.{detection}.description",
             locale=locale)


def _duration_label(locale: str, minutes: int) -> str:
    return format_duration(minutes * 60, locale) if minutes else _tc(locale, "raid.manual")


class AntiraidView(_Screen):
    __persistent__ = True

    def __init__(self, bot=None, guild: Optional[discord.Guild] = None, locale: str = "en-US",
                 config: Optional[Mapping[str, Any]] = None,
                 lockdown: Optional[Mapping[str, Any]] = None, confirming: bool = False):
        super().__init__()
        self.bot = bot
        self.guild = guild
        self.locale = locale
        self.current_config = core.normalize_config(config)
        self.lockdown = lockdown
        self.confirming = confirming
        self._build_view()

    @classmethod
    async def create(cls, interaction: discord.Interaction, *, confirming: bool = False):
        bot = interaction.client
        config, _ = await _load(bot, interaction.guild_id)
        lockdown = await antiraid_service.get_service(bot).lockdown(interaction.guild_id)
        return cls(bot, interaction.guild, i18n.get_user_locale(interaction), config,
                   lockdown, confirming)

    def _build_view(self):
        self.clear_items()
        loc = self.locale
        settings = self.current_config["antiraid"]
        lockdown = settings["lockdown"]
        shell = self.bot is None

        container = ui.Container(accent_colour=state_accent(None))
        container.add_item(crumb(loc, MODULE_ID, _tc(loc, "buttons.antiraid")))
        container.add_item(ui.TextDisplay(f"### {SHIELD} {_tc(loc, 'raid.title')}"))
        container.add_item(ui.TextDisplay(_tc(loc, "raid.description")))
        if self.lockdown:
            closed = len(self.lockdown.get("channel_ids") or [])
            container.add_item(ui.TextDisplay(
                f"{LOCK} **{_tc(loc, 'raid.active')}** · {deadline_line(loc, self.lockdown)}\n"
                f"-# {_tc(loc, 'raid.closed', count=closed)}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        container.add_item(ui.TextDisplay("\n".join(
            f"{TOGGLE_ON if settings[d]['enabled'] else TOGGLE_OFF} "
            f"**{_detection_name(loc, d)}** · {detection_summary(loc, settings[d])}"
            for d in antiraid.DETECTIONS)))
        detections = ui.Select(
            placeholder=_tc(loc, "raid.choose")[:150], custom_id=f"{_CID}:raid:detection",
            options=[
                discord.SelectOption(
                    label=_detection_name(loc, d)[:100], value=d,
                    description=_detection_description(loc, d)[:100])
                for d in antiraid.DETECTIONS
            ])
        detections.callback = self.on_detection
        container.add_item(ui.ActionRow(detections))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        container.add_item(ui.TextDisplay(
            f"**{_tc(loc, 'raid.lockdown')}**\n-# {_tc(loc, 'raid.lockdown_description')}"))
        minutes = lockdown["minutes"]
        choices = sorted(set(antiraid.DURATION_CHOICES) | {minutes}, key=lambda m: m or 10**9)
        duration = ui.Select(
            custom_id=f"{_CID}:raid:duration", min_values=1, max_values=1,
            placeholder=_tc(loc, "raid.duration")[:150],
            options=[
                discord.SelectOption(label=_duration_label(loc, m)[:100], value=str(m),
                                     default=m == minutes)
                for m in choices
            ])
        duration.callback = self.on_duration
        container.add_item(ui.ActionRow(duration))
        options = ui.Select(
            custom_id=f"{_CID}:raid:options", min_values=0,
            max_values=len(_LOCKDOWN_OPTIONS), placeholder=_tc(loc, "raid.nothing")[:150],
            options=[
                discord.SelectOption(
                    label=_tc(loc, f"raid.options.{name}.label")[:100], value=name,
                    description=_tc(loc, f"raid.options.{name}.description")[:100],
                    default=lockdown[name])
                for name in _LOCKDOWN_OPTIONS
            ])
        options.callback = self.on_options
        container.add_item(ui.ActionRow(options))

        container.add_item(ui.TextDisplay(
            f"**{_tc(loc, 'raid.ping')}**\n-# {_tc(loc, 'raid.ping_description')}"))
        ping = ui.RoleSelect(
            custom_id=f"{_CID}:raid:ping", min_values=0, max_values=1,
            placeholder=_tc(loc, "raid.ping_placeholder")[:150])
        if self.guild is not None and settings["ping_role_id"]:
            role = self.guild.get_role(settings["ping_role_id"])
            if role is not None:
                ping.default_values = [role]
        ping.callback = self.on_ping
        container.add_item(ui.ActionRow(ping))
        if not shell and not self.current_config["alert_channel_id"]:
            container.add_item(ui.TextDisplay(f"-# {INFO} {_tc(loc, 'raid.no_channel')}"))

        row = ui.ActionRow()
        if self.lockdown or shell:
            row.add_item(_button(
                t("modules.discord_automod.antiraid.buttons.lift", locale=loc),
                f"{_CID}:raid:lift_here", self.on_lift, emoji=CHANNEL_UNLOCK))
        if (not self.lockdown and not self.confirming) or shell:
            row.add_item(_button(
                _tc(loc, "raid.buttons.lock"), f"{_CID}:raid:lock", self.on_lock, emoji=LOCK))
        if (not self.lockdown and self.confirming) or shell:
            row.add_item(_button(
                _tc(loc, "raid.buttons.confirm"), f"{_CID}:raid:confirm", self.on_confirm,
                emoji=LOCK, style=discord.ButtonStyle.danger))
            row.add_item(_button(
                _tc(loc, "raid.buttons.cancel"), f"{_CID}:raid:cancel", self.on_cancel))
        if self.confirming and not self.lockdown:
            container.add_item(ui.TextDisplay(f"{WARNING} {_tc(loc, 'raid.confirm')}"))
        container.add_item(row)
        self.add_item(container)

        self.add_item(ui.ActionRow(_button(
            t("modules.config.buttons.back", locale=loc), f"{_CID}:raid:back", self.on_back,
            emoji=BACK)))

    async def _redraw(self, interaction: discord.Interaction, **kwargs):
        await show(interaction, await AntiraidView.create(interaction, **kwargs))

    async def _change(self, interaction: discord.Interaction, mutate):
        if not await self._start(interaction):
            return
        await _save(interaction, mutate)
        await self._redraw(interaction)

    async def on_detection(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        chosen = (interaction.data.get("values") or [antiraid.MASS_JOIN])[0]
        await show(interaction, await DetectionView.create(interaction, chosen))

    async def on_duration(self, interaction: discord.Interaction):
        values = interaction.data.get("values") or [antiraid.DEFAULT_DURATION]

        def mutate(config):
            config["antiraid"]["lockdown"]["minutes"] = int(values[0])

        await self._change(interaction, mutate)

    async def on_options(self, interaction: discord.Interaction):
        chosen = set(interaction.data.get("values") or [])

        def mutate(config):
            for name in _LOCKDOWN_OPTIONS:
                config["antiraid"]["lockdown"][name] = name in chosen

        await self._change(interaction, mutate)

    async def on_ping(self, interaction: discord.Interaction):
        values = interaction.data.get("values") or []

        def mutate(config):
            config["antiraid"]["ping_role_id"] = int(values[0]) if values else None

        await self._change(interaction, mutate)

    async def _run(self, interaction: discord.Interaction, action_id: str):
        """Start or lift the lockdown, say what happened, redraw."""
        if not await self._start(interaction):
            return
        result = await run_interaction(interaction, action_id)
        await interaction.followup.send(
            view=result_view(result, i18n.get_user_locale(interaction)), ephemeral=True)
        await self._redraw(interaction)

    async def on_lock(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await self._redraw(interaction, confirming=True)

    async def on_cancel(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await self._redraw(interaction)

    async def on_confirm(self, interaction: discord.Interaction):
        await self._run(interaction, "discord_automod.lockdown_start")

    async def on_lift(self, interaction: discord.Interaction):
        await self._run(interaction, "discord_automod.lockdown_lift")

    async def on_back(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await _show_home(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())


class DetectionView(_Screen):
    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", detection: str = antiraid.MASS_JOIN,
                 config: Optional[Mapping[str, Any]] = None):
        super().__init__()
        self.bot = bot
        self.locale = locale
        self.detection = detection
        self.current_config = core.normalize_config(config)
        self._build_view()

    @classmethod
    async def create(cls, interaction: discord.Interaction, detection: str):
        detection = detection if detection in antiraid.DETECTIONS else antiraid.MASS_JOIN
        config, _ = await _load(interaction.client, interaction.guild_id)
        return cls(interaction.client, i18n.get_user_locale(interaction), detection, config)

    def _build_view(self):
        self.clear_items()
        loc, detection = self.locale, self.detection
        rule = self.current_config["antiraid"][detection]
        cid = f"{_CID}:raid:{detection}"
        name = _detection_name(loc, detection)

        container = ui.Container(accent_colour=state_accent(None))
        container.add_item(crumb(loc, MODULE_ID, _tc(loc, "buttons.antiraid"), name))
        container.add_item(ui.TextDisplay(f"### {SHIELD} {name}"))
        container.add_item(ui.TextDisplay(_detection_description(loc, detection)))
        container.add_item(ui.TextDisplay(
            f"{TOGGLE_ON if rule['enabled'] else TOGGLE_OFF} "
            f"{_tc(loc, 'status.active' if rule['enabled'] else 'status.off')}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        lines = [f"**{_tc(loc, 'raid.values.joins')}** `{rule['joins']}`",
                 f"**{_tc(loc, 'raid.values.seconds')}** `{rule['seconds']}`"]
        if detection == antiraid.YOUNG_ACCOUNTS:
            lines.append(f"**{_tc(loc, 'raid.values.max_age')}** `{rule['max_age_days']}`")
        container.add_item(ui.TextDisplay("\n".join(lines)))

        container.add_item(ui.TextDisplay(f"**{_tc(loc, 'raid.action')}**"))
        action = ui.Select(
            custom_id=f"{cid}:action", min_values=1, max_values=1,
            placeholder=_tc(loc, "raid.action")[:150],
            options=[
                discord.SelectOption(
                    label=_tc(loc, f"raid.actions.{a}.label")[:100], value=a,
                    description=_tc(loc, f"raid.actions.{a}.description")[:100],
                    default=a == rule["action"])
                for a in antiraid.ACTIONS
            ])
        action.callback = self.on_action
        container.add_item(ui.ActionRow(action))

        enabled = rule["enabled"]
        container.add_item(ui.ActionRow(
            _button(_tc(loc, "buttons.disable" if enabled else "buttons.enable"),
                    f"{cid}:toggle", self.on_toggle,
                    emoji=TOGGLE_ON if enabled else TOGGLE_OFF,
                    style=(discord.ButtonStyle.secondary if enabled
                           else discord.ButtonStyle.success)),
            _button(_tc(loc, "buttons.edit"), f"{cid}:edit", self.on_edit, emoji=EDIT),
        ))
        self.add_item(container)
        self.add_item(ui.ActionRow(_button(
            t("modules.config.buttons.back", locale=loc), f"{cid}:back", self.on_back,
            emoji=BACK)))

    async def _change(self, interaction: discord.Interaction, **values):
        detection = self.detection

        def mutate(config):
            config["antiraid"][detection].update(values)

        await _save(interaction, mutate)
        await show(interaction, await DetectionView.create(interaction, detection))

    async def on_toggle(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        config, _ = await _load(interaction.client, interaction.guild_id)
        await self._change(
            interaction, enabled=not config["antiraid"][self.detection]["enabled"])

    async def on_action(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        values = interaction.data.get("values") or [antiraid.ALERT]
        await self._change(interaction, action=values[0])

    async def on_edit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        config, _ = await _load(interaction.client, interaction.guild_id)
        await interaction.response.send_modal(DetectionModal(
            self.detection, i18n.get_user_locale(interaction),
            config["antiraid"][self.detection]))

    async def on_back(self, interaction: discord.Interaction):
        if not await self._start(interaction):
            return
        await show(interaction, await AntiraidView.create(interaction))

    @classmethod
    def register_persistent(cls, bot) -> None:
        for detection in antiraid.DETECTIONS:
            bot.add_view(cls(detection=detection))


class DetectionModal(BaseModal):
    def __init__(self, detection: str, locale: str, rule: Mapping[str, Any]):
        super().__init__(title=_detection_name(locale, detection)[:45])
        self.detection = detection
        self.locale = locale
        self.fields: Dict[str, ui.TextInput] = {}
        bounds = {
            "joins": (antiraid.min_joins(detection), antiraid.MAX_JOINS),
            "seconds": (antiraid.MIN_SECONDS, antiraid.MAX_SECONDS),
        }
        if detection == antiraid.YOUNG_ACCOUNTS:
            bounds["max_age_days"] = (1, antiraid.MAX_AGE_DAYS)
        self.bounds = bounds
        for key, (low, high) in bounds.items():
            field = ui.TextInput(default=str(rule[key]), max_length=3)
            self.fields[key] = field
            label = "max_age" if key == "max_age_days" else key
            self.add_item(ui.Label(
                text=_tc(locale, f"raid.values.{label}").rstrip(" :")[:45],
                description=_tc(locale, "raid.modal.range", low=low, high=high)[:100],
                component=field))

    def values(self) -> Optional[Dict[str, int]]:
        """The numbers typed, or None when one is unreadable or out of range."""
        out = {}
        for key, field in self.fields.items():
            text = field.value.strip()
            low, high = self.bounds[key]
            if not text.isdigit() or not low <= int(text) <= high:
                return None
            out[key] = int(text)
        return out

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = self.values()
        if values is None:
            await interaction.response.send_message(
                f"{WARNING} {_tc(self.locale, 'raid.modal.invalid')}", ephemeral=True)
            return
        await ack(interaction)
        detection = self.detection

        def mutate(config):
            config["antiraid"][detection].update(values)

        await _save(interaction, mutate)
        await show(interaction, await DetectionView.create(interaction, detection))
