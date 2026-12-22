"""``/config`` → Levels.

A home that says what earns XP and links to one screen per question: reward
roles, XP multipliers, level-up message, limits, inactivity. Every change is
saved at once and the screen redrawn, so there is nothing to lose by leaving.

Persistence: every control is a :class:`discord.ui.DynamicItem` whose custom_id
names what it does; the config is read again from the database on each click.
Auth: Manage Server, re-checked on every click.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, List, Optional

import discord
from discord import ui

from activity import sources as src
from cogs.error_handler import BaseModal, BaseView
from levels.curve import LEVEL_CEILING
from modules.configs._common import (
    ack, check_guild_perms, config_state, crumb, external_view, load_before_modal,
    module_manage_button, open_main_config, quote, refuse_unassignable_roles, say,
    state_accent,
)
from modules.configs._rewards import (
    EXCLUDED_CHANNELS, CardColorModal, CardImageModal, NumbersModal, SourceModal, source_line,
)
from modules.configs._test_send import test_button_row
from modules.levels import (
    ANNOUNCE_MODES, CARD_BACKGROUNDS, CARD_PARTS, CARD_SHADES, DECAY_UNITS, MAX_DECAY_XP, MAX_EXCLUDED, MAX_MESSAGE_LENGTH,
    MAX_MULTIPLIER, MAX_MULTIPLIERS, MAX_REWARDS, MIN_MULTIPLIER, MODULE_ID, PLACEHOLDERS,
    normalize_config,
)
from utils.emojis import (
    ADD, BACK, DONE, EDIT, ERROR, LEADERBOARD, ROLE, TOGGLE_OFF, TOGGLE_ON,
)
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.levels_config")

SCREENS = ("rewards", "multipliers", "announce", "card", "limits", "decay")
_ANNOUNCE_CHANNELS = [discord.ChannelType.text, discord.ChannelType.news]

#: toggle button -> (config key, screen it lives on)
_TOGGLES = {
    "stack": ("rewards_stack", "rewards"),
    "announce_card": ("announce_card", "announce"),
    "drop": ("rewards_removed_on_drop", "rewards"),
    "reset": ("reset_on_leave", "limits"),
    "decay_on": ("decay_enabled", "decay"),
}


def _tc(key: str, locale: str, **values) -> str:
    return t(f"modules.levels.config.{key}", locale=locale, **values)


# --------------------------------------------------------------------------- #
# Reading, saving, drawing
# --------------------------------------------------------------------------- #

async def _load(bot, guild_id: int) -> Optional[Dict[str, Any]]:
    return await bot.module_manager.get_module_config(guild_id, MODULE_ID, raise_errors=True)


async def render(interaction: discord.Interaction, screen: str = "home", **options) -> None:
    """Draw ``screen`` from what is stored now."""
    await ack(interaction)
    bot, guild_id = interaction.client, interaction.guild_id
    locale = i18n.get_user_locale(interaction)
    stored = await _load(bot, guild_id)
    view = external_view(bot, guild_id, locale, MODULE_ID, stored)
    if view is None:
        if screen == "card":
            options["preview"] = await draw_preview(interaction, normalize_config(stored), locale)
        view = await build(bot, guild_id, locale, stored, screen,
                           test_channel_id=interaction.channel_id, **options)
    # The card screen shows the card itself; leaving it drops the picture.
    preview = getattr(view, "preview", None)
    await interaction.edit_original_response(view=view,
                                             attachments=[preview] if preview else [])


async def draw_preview(interaction: discord.Interaction, config: Dict[str, Any],
                       locale: str) -> Optional[discord.File]:
    """The card of whoever is configuring, at a flattering level."""
    from levels.curve import progress, total_xp
    from utils.levels_views import draw_level, level_file
    xp = total_xp(12) + (total_xp(13) - total_xp(12)) * 62 // 100
    try:
        return level_file(await draw_level(
            interaction.client, interaction.user,
            {"xp": xp, "rank": 1, "progress": progress(xp), "at_max": False}, config, locale,
            margin=0))
    except Exception:  # noqa: BLE001 - the settings work without their preview
        logger.warning("Level card preview failed in %s", interaction.guild_id, exc_info=True)
        return None


async def build(bot, guild_id: int, locale: str, stored: Optional[Dict[str, Any]],
                screen: str = "home", **options) -> "LevelsConfigView":
    activity = getattr(bot, "activity_rewards", None)
    available = (await activity.available_sources(guild_id) if activity is not None
                 else [key for key, source in src.SOURCES.items() if source.module is None])
    return LevelsConfigView(stored, locale, screen, available=available, **options)


async def save(interaction: discord.Interaction, screen: str,
               change: Callable[[Dict[str, Any]], None], **options) -> None:
    """Apply ``change`` to the stored config, save it, redraw ``screen``."""
    await ack(interaction)
    bot = interaction.client
    locale = i18n.get_user_locale(interaction)
    config = normalize_config(await _load(bot, interaction.guild_id))
    change(config)
    ok, error = await bot.module_manager.save_module_config(
        interaction.guild_id, MODULE_ID, config, actor_id=interaction.user.id, locale=locale)
    await render(interaction, screen, **options)
    if not ok:
        await say(interaction, f"{ERROR} {error}")


# --------------------------------------------------------------------------- #
# Controls
# --------------------------------------------------------------------------- #

_BUTTONS = ("home", "main", "enable", "message", "reward_add", "multiplier_add", "max_level",
            "decay_edit", "card_color", "card_auto", "card_image", *SCREENS, *_TOGGLES)


class LevelsConfigButton(
    ui.DynamicItem[ui.Button],
    template=rf"moddy:levels:cfgbtn:(?P<action>{'|'.join(_BUTTONS)})",
):
    def __init__(self, action: str, *, label: str = "", emoji: Optional[str] = None,
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary,
                 disabled: bool = False):
        super().__init__(ui.Button(
            label=label or action, emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            style=style, disabled=disabled, custom_id=f"moddy:levels:cfgbtn:{action}"))
        self.action = action

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["action"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        action = self.action
        if action == "main":
            await open_main_config(interaction)
        elif action == "home" or action in SCREENS:
            await render(interaction, action)
        elif action == "enable":
            await save(interaction, "home", lambda config: None)
        elif action == "card_auto":
            await save(interaction, "card", lambda c: c.update(card_color=None))
        elif action in _TOGGLES:
            key, screen = _TOGGLES[action]
            await save(interaction, screen, lambda c: c.update({key: not c[key]}))
        else:
            ok, stored = await load_before_modal(
                interaction, _load(interaction.client, interaction.guild_id))
            if ok:
                modal = open_modal(action, i18n.get_user_locale(interaction),
                                   normalize_config(stored))
                modal.bot = interaction.client
                await interaction.response.send_modal(modal)


class LevelsConfigSelect(
    ui.DynamicItem[ui.Select],
    template=r"moddy:levels:cfgsel:(?P<action>source|reward|multiplier|mode|background|shade|parts)",
):
    def __init__(self, action: str, *, placeholder: Optional[str] = None,
                 options: Optional[List[discord.SelectOption]] = None, max_values: int = 1,
                 min_values: int = 1):
        super().__init__(ui.Select(
            placeholder=placeholder, min_values=min_values, max_values=max_values,
            options=options or [discord.SelectOption(label="-", value="-")],
            custom_id=f"moddy:levels:cfgsel:{action}"))
        self.action = action

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["action"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = interaction.data.get("values") or []
        if self.action == "mode":
            await self._set_modes(interaction, values)
        elif self.action == "parts":
            await save(interaction, "card", lambda c: c.update(card_show=values))
        elif not values:
            await render(interaction)
        elif self.action == "background":
            await self._set_background(interaction, values[0])
        elif self.action == "shade":
            await save(interaction, "card", lambda c: c.update(card_shade=values[0]))
        elif self.action == "source":
            await self._edit_source(interaction, values[0])
        else:
            key, field = {"reward": ("rewards", "level"),
                          "multiplier": ("multipliers", "role_id")}[self.action]
            await save(interaction, key, lambda c: c.update(
                {key: [e for e in c[key] if str(e[field]) not in values]}))

    async def _edit_source(self, interaction: discord.Interaction, source: str) -> None:
        if source not in src.SOURCES:
            await render(interaction)
            return
        ok, stored = await load_before_modal(
            interaction, _load(interaction.client, interaction.guild_id))
        if ok:
            modal = SourceModal(i18n.get_user_locale(interaction), source,
                                normalize_config(stored)["sources"][source], save, "home")
            modal.bot = interaction.client
            await interaction.response.send_modal(modal)

    async def _set_background(self, interaction: discord.Interaction, background: str) -> None:
        if background == "image":
            ok, stored = await load_before_modal(
                interaction, interaction.client.db.levels.has_card_image(interaction.guild_id))
            if not ok:
                return
            if not stored:  # nothing to show yet: ask for the picture first
                modal = CardImageModal(i18n.get_user_locale(interaction), {}, save)
                modal.bot = interaction.client
                await interaction.response.send_modal(modal)
                return
        await save(interaction, "card", lambda c: c.update(card_background=background))

    async def _set_modes(self, interaction: discord.Interaction, modes: List[str]) -> None:
        await ack(interaction)
        config = normalize_config(await _load(interaction.client, interaction.guild_id))
        picking = "channel" in modes and not config["announce_channel_id"]
        if picking:  # the other choices are saved now, this one with its channel
            modes = [mode for mode in modes if mode != "channel"]
        await save(interaction, "announce", lambda c: c.update(announce=modes),
                   picking_channel=picking)


class LevelsConfigChannels(
    ui.DynamicItem[ui.ChannelSelect],
    template=r"moddy:levels:cfgchan:(?P<action>announce|excluded)",
):
    def __init__(self, action: str, *, placeholder: Optional[str] = None, selected=()):
        one = action == "announce"
        super().__init__(ui.ChannelSelect(
            placeholder=placeholder, min_values=1 if one else 0,
            max_values=1 if one else MAX_EXCLUDED,
            channel_types=_ANNOUNCE_CHANNELS if one else EXCLUDED_CHANNELS,
            default_values=[discord.Object(id=i) for i in selected if i],
            custom_id=f"moddy:levels:cfgchan:{action}"))
        self.action = action

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["action"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        ids = [int(v) for v in interaction.data.get("values") or []]
        if self.action == "excluded":
            await save(interaction, "limits", lambda c: c.update(excluded_channel_ids=ids))
        elif ids:
            await save(interaction, "announce", lambda c: c.update(
                announce=[*c["announce"], "channel"], announce_channel_id=ids[0]))
        else:
            await render(interaction, "announce")


class LevelsConfigRoles(
    ui.DynamicItem[ui.RoleSelect], template=r"moddy:levels:cfgrole:excluded",
):
    def __init__(self, *, placeholder: Optional[str] = None, selected=()):
        super().__init__(ui.RoleSelect(
            placeholder=placeholder, min_values=0, max_values=MAX_EXCLUDED,
            default_values=[discord.Object(id=i) for i in selected],
            custom_id="moddy:levels:cfgrole:excluded"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        ids = [int(v) for v in interaction.data.get("values") or []]
        await save(interaction, "limits", lambda c: c.update(excluded_role_ids=ids))


# --------------------------------------------------------------------------- #
# Modals
# --------------------------------------------------------------------------- #

class RewardModal(NumbersModal):
    def __init__(self, locale: str, config: Dict[str, Any]):
        super().__init__(_tc("rewards.add", locale), locale)
        self.add_number("level", _tc("rewards.level", locale), None, 1, LEVEL_CEILING)
        self.role = ui.RoleSelect(min_values=1, max_values=1, required=True)
        self.add_item(ui.Label(text=_tc("rewards.role", locale)[:45],
                               description=_tc("rewards.role_hint", locale)[:100],
                               component=self.role))

    async def on_submit(self, interaction: discord.Interaction):
        values = await self.read(interaction)
        if values is None:
            return
        await ack(interaction)
        role_id = self.role.values[0].id
        if await refuse_unassignable_roles(interaction, [role_id]):
            return
        level = values["level"]
        await save(interaction, "rewards", lambda c: c.update(rewards=[
            r for r in c["rewards"] if r["level"] != level
        ] + [{"level": level, "role_id": role_id}]))


class MultiplierModal(NumbersModal):
    def __init__(self, locale: str, config: Dict[str, Any]):
        super().__init__(_tc("multipliers.add", locale), locale)
        self.role = ui.RoleSelect(min_values=1, max_values=1, required=True)
        self.add_item(ui.Label(text=_tc("multipliers.role", locale)[:45], component=self.role))
        self.add_number("multiplier", _tc("multipliers.value", locale), 1.5,
                        MIN_MULTIPLIER, MAX_MULTIPLIER, kind=float)

    async def on_submit(self, interaction: discord.Interaction):
        values = await self.read(interaction)
        if values is None:
            return
        role_id = self.role.values[0].id
        await save(interaction, "multipliers", lambda c: c.update(multipliers=[
            m for m in c["multipliers"] if m["role_id"] != role_id
        ] + [{"role_id": role_id, "multiplier": values["multiplier"]}]))


class MessageModal(NumbersModal):
    def __init__(self, locale: str, config: Dict[str, Any]):
        super().__init__(_tc("announce.message", locale), locale)
        self.message = ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=MAX_MESSAGE_LENGTH, required=False,
            default=config["announce_message"],
            placeholder=t("modules.levels.level_up.default", locale=locale)[:100])
        self.add_item(ui.Label(text=_tc("announce.message", locale)[:45],
                               description=_tc("announce.message_hint", locale)[:100],
                               component=self.message))
        self.add_item(ui.TextDisplay("\n".join(
            f"-# `{p}` {_tc('placeholders.' + p.strip('{}'), locale)}" for p in PLACEHOLDERS)))

    async def on_submit(self, interaction: discord.Interaction):
        text = self.message.value.strip() or None
        await save(interaction, "announce", lambda c: c.update(announce_message=text))


class MaxLevelModal(NumbersModal):
    def __init__(self, locale: str, config: Dict[str, Any]):
        super().__init__(t("modules.levels.fields.max_level", locale=locale), locale)
        self.add_number("max_level", t("modules.levels.fields.max_level", locale=locale),
                        config["max_level"], 0, LEVEL_CEILING, zero_is_off=True)

    async def on_submit(self, interaction: discord.Interaction):
        values = await self.read(interaction)
        if values is not None:
            await save(interaction, "limits", lambda c: c.update(values))


class DecayModal(NumbersModal):
    def __init__(self, locale: str, config: Dict[str, Any]):
        super().__init__(_tc("decay.title", locale), locale)
        self.add_number("decay_after_days", t("modules.levels.fields.decay_after_days",
                                              locale=locale), config["decay_after_days"], 1, 365)
        self.add_number("decay_amount", t("modules.levels.fields.decay_amount", locale=locale),
                        config["decay_amount"], 1, MAX_DECAY_XP)
        self.unit = ui.RadioGroup(required=True, options=[
            discord.RadioGroupOption(label=_tc(f"decay.unit.{unit}", locale)[:100], value=unit,
                                     default=unit == config["decay_unit"])
            for unit in DECAY_UNITS])
        self.add_item(ui.Label(text=_tc("decay.unit.label", locale)[:45], component=self.unit))
        self.add_number("decay_floor_level", t("modules.levels.fields.decay_floor_level",
                                               locale=locale),
                        config["decay_floor_level"], 0, LEVEL_CEILING)

    async def on_submit(self, interaction: discord.Interaction):
        values = await self.read(interaction)
        if values is not None:
            values["decay_unit"] = self.unit.value or "xp"
            # Over 100 %: refused by validate_config with the right range, so
            # it must reach it as typed.
            await save(interaction, "decay", lambda c: c.update(values))


_MODALS = {"message": MessageModal, "reward_add": RewardModal, "multiplier_add": MultiplierModal,
           "max_level": MaxLevelModal, "decay_edit": DecayModal}
_CARD_MODALS = {"card_color": CardColorModal, "card_image": CardImageModal}


def open_modal(action: str, locale: str, config: Dict[str, Any]) -> BaseModal:
    if action in _CARD_MODALS:
        return _CARD_MODALS[action](locale, config, save)
    return _MODALS[action](locale, config)


# --------------------------------------------------------------------------- #
# Screens
# --------------------------------------------------------------------------- #

class LevelsConfigView(BaseView):
    """One screen of the panel. Persistent through its dynamic items."""

    __persistent__ = True

    def __init__(self, stored: Optional[Dict[str, Any]] = None, locale: str = "en-US",
                 screen: str = "home", *, available: Optional[List[str]] = None,
                 picking_channel: bool = False, preview: Optional[discord.File] = None,
                 test_channel_id: Optional[int] = None):
        super().__init__()  # timeout=None
        self.stored, self.locale = stored, locale
        self.config = normalize_config(stored)
        self.available = list(src.SOURCES) if available is None else available
        self.picking_channel = picking_channel
        self.preview = preview
        self.test_channel_id = test_channel_id
        self.state = config_state(stored)
        self.box = ui.Container(accent_colour=state_accent(self.state))
        getattr(self, f"_{screen}")()

    # -- small helpers ---------------------------------------------------- #

    def _tc(self, key: str, **values) -> str:
        return _tc(key, self.locale, **values)

    def _head(self, screen: Optional[str] = None) -> None:
        title = self._tc(f"{screen}.title" if screen else "title")
        self.box.add_item(crumb(self.locale, MODULE_ID, *([title] if screen else [])))
        icon = {None: f"{LEADERBOARD} ", "rewards": f"{ROLE} "}.get(screen, "")
        self.box.add_item(ui.TextDisplay(f"### {icon}{title}"))
        self.box.add_item(ui.TextDisplay(
            self._tc(f"{screen}.description" if screen else "description")))
        self._line()

    def _line(self) -> None:
        self.box.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

    def _text(self, title: str, hint: str = "") -> None:
        self.box.add_item(ui.TextDisplay(f"**{title}**" + (f"\n-# {hint}" if hint else "")))

    def _toggle(self, action: str, key: str) -> None:
        on = self.config[_TOGGLES[action][0]]
        self.box.add_item(ui.Section(
            f"**{self._tc(f'{key}.title')}**\n-# {self._tc(f'{key}.hint')}",
            accessory=LevelsConfigButton(
                action, label=self._tc("on" if on else "off"),
                emoji=TOGGLE_ON if on else TOGGLE_OFF)))

    def _finish(self) -> None:
        self.add_item(self.box)
        self.add_item(ui.ActionRow(LevelsConfigButton(
            "home", label=t("modules.config.buttons.back", locale=self.locale), emoji=BACK)))

    # -- home -------------------------------------------------------------- #

    def _home(self) -> None:
        self._head()
        shown = [key for key in src.SOURCES if key in self.available]
        self.box.add_item(ui.TextDisplay(
            f"**{self._tc('sources.title')}**\n" + quote("\n".join(
                source_line(key, self.config["sources"][key], self.locale, lambda n: f"`{n}` XP")
                for key in shown))))
        self.box.add_item(ui.ActionRow(LevelsConfigSelect(
            "source", placeholder=self._tc("sources.placeholder"),
            options=[discord.SelectOption(
                label=t(f"activity.sources.{key}.name", locale=self.locale)[:100], value=key)
                for key in shown])))
        self._line()
        for screen in SCREENS:
            self.box.add_item(ui.Section(
                f"**{self._tc(f'{screen}.title')}**\n-# {self._summary(screen)}",
                accessory=LevelsConfigButton(screen, label=self._tc("edit"), emoji=EDIT)))
        self.add_item(self.box)

        row = ui.ActionRow(LevelsConfigButton(
            "main", label=t("modules.config.buttons.back", locale=self.locale), emoji=BACK))
        if self.stored:
            row.add_item(module_manage_button(MODULE_ID, self.locale, state=self.state))
        else:
            row.add_item(LevelsConfigButton("enable", label=self._tc("enable"), emoji=DONE,
                                            style=discord.ButtonStyle.success))
        self.add_item(row)

    def _summary(self, screen: str) -> str:
        c = self.config
        if screen in ("rewards", "multipliers"):
            count = len(c[screen])
            return self._tc(f"{screen}.summary", count=f"`{count}`") if count else self._tc("none")
        if screen == "announce":
            return " · ".join(
                self._tc("announce.summary", channel=f"<#{c['announce_channel_id']}>")
                if mode == "channel" else self._tc(f"announce.mode.{mode}.short")
                for mode in c["announce"]) or self._tc("announce.nothing")
        if screen == "card":
            return self._tc(f"card.background.{c['card_background']}")
        if screen == "limits":
            parts = [self._tc("limits.summary_excluded", count=f"`{n}`")] if (
                n := len(c["excluded_channel_ids"]) + len(c["excluded_role_ids"])) else []
            if c["max_level"]:
                parts.append(self._tc("limits.summary_max", level=f"`{c['max_level']}`"))
            if c["reset_on_leave"]:
                parts.append(self._tc("limits.summary_reset"))
            return " · ".join(parts) or self._tc("none")
        return self._decay_sentence() if c["decay_enabled"] else self._tc("off")

    def _decay_sentence(self) -> str:
        c = self.config
        unit = " %" if c["decay_unit"] == "percent" else " XP"
        text = self._tc("decay.summary", amount=f"`{c['decay_amount']}{unit}`",
                        days=f"`{c['decay_after_days']}`")
        if c["decay_floor_level"]:
            text += " " + self._tc("decay.summary_floor", level=f"`{c['decay_floor_level']}`")
        return text

    # -- rewards / multipliers --------------------------------------------- #

    def _entries(self, screen: str, add: str, remove: str, field: str, limit: int,
                 line: Callable[[Dict[str, Any]], str],
                 label: Callable[[Dict[str, Any]], str]) -> None:
        entries = self.config[screen]
        self.box.add_item(ui.TextDisplay(
            quote("\n".join(line(e) for e in entries)) if entries else self._tc(
                f"{screen}.empty")))
        self.box.add_item(ui.ActionRow(LevelsConfigButton(
            add, label=self._tc(f"{screen}.add"), emoji=ADD,
            style=discord.ButtonStyle.primary, disabled=len(entries) >= limit)))
        if entries:
            self.box.add_item(ui.ActionRow(LevelsConfigSelect(
                remove, placeholder=self._tc(f"{screen}.remove"), max_values=len(entries),
                options=[discord.SelectOption(label=label(e)[:100], value=str(e[field]))
                         for e in entries])))

    def _rewards(self) -> None:
        self._head("rewards")
        level = lambda e: self._tc("rewards.at", level=f"`{e['level']}`")  # noqa: E731
        self._entries("rewards", "reward_add", "reward", "level", MAX_REWARDS,
                      lambda e: f"{level(e)} · <@&{e['role_id']}>",
                      lambda e: level(e).replace("`", ""))
        self._line()
        self._toggle("stack", "rewards.stack")
        self._toggle("drop", "rewards.drop")
        self._finish()

    def _multipliers(self) -> None:
        self._head("multipliers")
        # A select option cannot show a role mention: numbered like the list.
        order = {e["role_id"]: i for i, e in enumerate(self.config["multipliers"], start=1)}
        self._entries("multipliers", "multiplier_add", "multiplier", "role_id", MAX_MULTIPLIERS,
                      lambda e: f"`{order[e['role_id']]}.` <@&{e['role_id']}> · "
                                f"`x{e['multiplier']:g}`",
                      lambda e: f"{order[e['role_id']]}. x{e['multiplier']:g}")
        self._finish()

    # -- announce ------------------------------------------------------------ #

    def _announce(self) -> None:
        self._head("announce")
        modes = [*self.config["announce"], *(["channel"] if self.picking_channel else [])]
        self.box.add_item(ui.ActionRow(LevelsConfigSelect(
            "mode", min_values=0, max_values=len(ANNOUNCE_MODES),
            placeholder=self._tc("announce.nothing"), options=[discord.SelectOption(
                label=self._tc(f"announce.mode.{m}.label")[:100], value=m, default=m in modes,
                description=self._tc(f"announce.mode.{m}.hint")[:100])
                for m in ANNOUNCE_MODES])))
        if "channel" in modes:
            self.box.add_item(ui.ActionRow(LevelsConfigChannels(
                "announce", placeholder=self._tc("announce.channel_placeholder"),
                selected=[self.config["announce_channel_id"]])))
        if set(self.config["announce"]) & {"same", "channel", "dm"}:
            text = self.config["announce_message"] or t("modules.levels.level_up.default",
                                                         locale=self.locale)
            self._line()
            self._text(self._tc("announce.message"))
            self.box.add_item(ui.TextDisplay(quote(text)))
            row = ui.ActionRow(LevelsConfigButton("message", label=self._tc("edit"), emoji=EDIT))
            if self.stored and self.test_channel_id and not self.picking_channel:
                test = test_button_row(MODULE_ID, str(self.test_channel_id), self.locale)
                for item in list(test.children) if test is not None else []:
                    test.remove_item(item)
                    row.add_item(item)
            self.box.add_item(row)
            self._line()
            self._toggle("announce_card", "announce.card")
        self._finish()

    # -- card ------------------------------------------------------------------ #

    def _choices(self, action: str, values, chosen, key: str, **options) -> None:
        self.box.add_item(ui.ActionRow(LevelsConfigSelect(action, options=[
            discord.SelectOption(label=self._tc(f"{key}.{value}")[:100], value=value,
                                 default=value in chosen) for value in values], **options)))

    def _card(self) -> None:
        self._head("card")
        if self.preview is not None:
            self.box.add_item(ui.MediaGallery(discord.MediaGalleryItem(
                f"attachment://{self.preview.filename}")))
        c, edit = self.config, self._tc("edit")
        self._text(self._tc("card.background.title"))
        self._choices("background", CARD_BACKGROUNDS, [c["card_background"]], "card.background")
        if c["card_background"] == "image":
            self._text(self._tc("card.shade.title"))
            self._choices("shade", CARD_SHADES, [c["card_shade"]], "card.shade")
            self.box.add_item(ui.ActionRow(LevelsConfigButton(
                "card_image", label=self._tc("card.image_change"), emoji=EDIT)))
        self._text(self._tc("card.parts.title"), self._tc("card.parts.hint"))
        self._choices("parts", CARD_PARTS, c["card_show"], "card.parts", min_values=0,
                      max_values=len(CARD_PARTS), placeholder=self._tc("card.parts.none"))
        self._line()
        color = c["card_color"]
        self.box.add_item(ui.Section(
            f"**{self._tc('card.color')}**\n-# "
            + (f"`#{color:06X}`" if color is not None else self._tc("card.color_auto")),
            accessory=LevelsConfigButton("card_color", label=edit, emoji=EDIT)))
        if color is not None:
            self.box.add_item(ui.ActionRow(LevelsConfigButton(
                "card_auto", label=self._tc("card.color_reset"))))
        self._finish()

    # -- limits --------------------------------------------------------------- #

    def _limits(self) -> None:
        self._head("limits")
        self._text(self._tc("limits.channels"), self._tc("limits.channels_hint"))
        self.box.add_item(ui.ActionRow(LevelsConfigChannels(
            "excluded", placeholder=self._tc("limits.channels_placeholder"),
            selected=self.config["excluded_channel_ids"])))
        self._text(self._tc("limits.roles"), self._tc("limits.roles_hint"))
        self.box.add_item(ui.ActionRow(LevelsConfigRoles(
            placeholder=self._tc("limits.roles_placeholder"),
            selected=self.config["excluded_role_ids"])))
        self._line()
        top = self.config["max_level"]
        self.box.add_item(ui.Section(
            f"**{t('modules.levels.fields.max_level', locale=self.locale)}**\n-# "
            + (f"`{top}`" if top else self._tc("limits.no_max")),
            accessory=LevelsConfigButton("max_level", label=self._tc("edit"), emoji=EDIT)))
        self._toggle("reset", "limits.reset")
        self._finish()

    # -- decay ----------------------------------------------------------------- #

    def _decay(self) -> None:
        self._head("decay")
        self._toggle("decay_on", "decay.toggle")
        if self.config["decay_enabled"]:
            self.box.add_item(ui.Section(
                f"**{self._tc('decay.rule')}**\n-# {self._decay_sentence()}",
                accessory=LevelsConfigButton("decay_edit", label=self._tc("edit"), emoji=EDIT)))
        self._finish()

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(LevelsConfigButton, LevelsConfigSelect, LevelsConfigChannels,
                              LevelsConfigRoles)
