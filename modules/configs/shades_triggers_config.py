"""``/config`` → Shades → Triggers (PLAN §4.1, §12, P2-11).

The server's wake words and canned replies, as the shade (or a member through
it) added them: word, kind, position, chance, cooldowns, replies and the note
with its author. From here a manager can remove one and switch
``triggers_on_own`` (replies the shade adds on its own; off by default).
Adding and editing go through the shade (``triggers.*`` actions: validation,
frequency test, moderation, undo), never through a free-text Modal here.

Persistent (rule 8): stable ``moddy:shades:trigcfg:<item>`` custom ids on a
``timeout=None`` view registered in ``utils/persistent_views.py``; Manage
Server is re-checked on every click (``check_guild_perms``).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from modules.configs._common import ack, check_guild_perms, crumb, show
from utils.emojis import BACK, INFO, MODDY_SQUARE_MIN
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.shades_triggers_config")

_MODULE_ID = "shades"
_PREFIX = "moddy:shades:trigcfg"
CID = {name: f"{_PREFIX}:{name}" for name in ("remove", "own", "back", "wakeups", "events", "expression")}


def _tc(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.triggers.{key}", locale=locale, **kwargs)


def _list(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = (config or {}).get("triggers")
    return [dict(x) for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []


def apply_remove(config: Dict[str, Any], word: str) -> Dict[str, Any]:
    from shades.triggers import normalize_word

    key = normalize_word(word)
    config["triggers"] = [x for x in _list(config) if normalize_word(str(x.get("word", ""))) != key]
    return config


def apply_own(config: Dict[str, Any]) -> Dict[str, Any]:
    config["triggers_on_own"] = not (config.get("triggers_on_own") is True)
    return config


def _minutes(seconds: Any) -> str:
    try:
        return str(int(seconds) // 60)
    except (TypeError, ValueError):
        return "0"


def trigger_line(entry: Dict[str, Any], locale: str) -> str:
    """One trigger, every setting in backticks (rule 6)."""
    from shades.triggers import from_dict

    trig = from_dict(entry)
    if trig is None:
        return ""
    line = _tc(f"line_{trig.kind}", locale, word=f"`{trig.word[:32]}`",
               position=_tc(f"positions.{trig.position}", locale), chance=f"`{trig.chance}`",
               channel=f"`{_minutes(trig.cooldown_channel_s)}`",
               member=f"`{_minutes(trig.cooldown_member_s)}`")
    if trig.replies:
        line += "\n-# " + _tc("replies", locale, replies=", ".join(f"`{r[:40]}`" for r in trig.replies))
    if trig.note:
        author = (_tc("author_shade", locale) if trig.note_author == "shade"
                  else f"<@{trig.note_author}>" if trig.note_author.isdigit() else "?")
        line += "\n-# " + _tc("note", locale, note=f"`{trig.note[:120]}`", author=author)
    return line


async def _save(interaction: discord.Interaction, edit) -> Optional[str]:
    bot = interaction.client
    locale = i18n.get_user_locale(interaction)
    saved = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
    if not saved:
        return _tc("save_first", locale)
    config = edit(dict(saved))
    config.pop("state", None)  # the Manage panel owns the state
    ok, error = await bot.module_manager.save_module_config(
        interaction.guild_id, _MODULE_ID, config, actor_id=interaction.user.id, locale=locale)
    return _tc("saved", locale) if ok else t("modules.config.save.error", locale=locale,
                                            error=error)


class ShadesTriggersView(BaseView):
    """Triggers list + remove + "on its own" switch. Persistent; Manage Server per click."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *,
                 config: Optional[Dict[str, Any]] = None, note: Optional[str] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.locale = locale
        config = config or {}
        entries = _list(config)
        container = ui.Container()
        container.add_item(crumb(locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_tc('title', locale)}"))
        container.add_item(ui.TextDisplay(_tc("description", locale)))
        if note:
            container.add_item(ui.TextDisplay(f"-# {INFO} {note}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        lines = [x for x in (trigger_line(e, locale) for e in entries) if x]
        container.add_item(ui.TextDisplay("\n".join(lines)[:3800] if lines else _tc("empty", locale)))

        options = [discord.SelectOption(label=str(e.get("word", "?"))[:100], value=str(i))
                   for i, e in enumerate(entries[:25])]
        remove = ui.Select(custom_id=CID["remove"], min_values=1, max_values=1,
                           placeholder=_tc("remove_placeholder", locale)[:150],
                           options=options or [discord.SelectOption(label="-", value="none")],
                           disabled=not options)
        remove.callback = self.on_remove
        container.add_item(ui.ActionRow(remove))

        own_on = config.get("triggers_on_own") is True
        container.add_item(ui.TextDisplay(
            f"**{_tc('own.section_title', locale)}**\n-# {_tc('own.section_description', locale)}"
            f"\n{_tc('own.on' if own_on else 'own.off', locale)}"))
        own = ui.Button(label=_tc("own.disable" if own_on else "own.enable", locale)[:80],
                        style=discord.ButtonStyle.secondary, custom_id=CID["own"])
        own.callback = self.on_own
        container.add_item(ui.ActionRow(own))
        self.add_item(container)

        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=CID["back"])
        back.callback = self.on_back
        # P2-12: scheduled wake-ups live next door (the main Shades panel is at
        # Discord's 40-component limit).
        wakeups = ui.Button(emoji=discord.PartialEmoji.from_str(MODDY_SQUARE_MIN),
                            label=t("modules.shades.config.wakeups.button", locale=locale)[:80],
                            style=discord.ButtonStyle.secondary, custom_id=CID["wakeups"])
        wakeups.callback = self.on_wakeups
        # P2-13: Discord event subscriptions, same reason.
        events = ui.Button(emoji=discord.PartialEmoji.from_str(MODDY_SQUARE_MIN),
                           label=t("modules.shades.config.events.button", locale=locale)[:80],
                           style=discord.ButtonStyle.secondary, custom_id=CID["events"])
        events.callback = self.on_events
        # P2-14: server emojis, GIF bank, jokes.
        expression = ui.Button(emoji=discord.PartialEmoji.from_str(MODDY_SQUARE_MIN),
                               label=t("modules.shades.config.expression.button",
                                       locale=locale)[:80],
                               style=discord.ButtonStyle.secondary, custom_id=CID["expression"])
        expression.callback = self.on_expression
        self.add_item(ui.ActionRow(back, wakeups, events, expression))

    @classmethod
    async def build(cls, bot, guild_id: int, locale: str, *,
                    note: Optional[str] = None) -> "ShadesTriggersView":
        config = await bot.module_manager.get_module_config(guild_id, _MODULE_ID) or {}
        return cls(bot, locale, config=config, note=note)

    async def _apply(self, interaction: discord.Interaction, edit) -> None:
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        note = await _save(interaction, edit)
        await show(interaction, await ShadesTriggersView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction), note=note))

    async def on_remove(self, interaction: discord.Interaction):
        values = list((interaction.data or {}).get("values") or [])
        if not values or not values[0].isdigit():
            return await self._apply(interaction, lambda c: c)
        index = int(values[0])

        def edit(config):
            entries = _list(config)
            return apply_remove(config, str(entries[index].get("word", ""))) \
                if index < len(entries) else config
        await self._apply(interaction, edit)

    async def on_own(self, interaction: discord.Interaction):
        await self._apply(interaction, apply_own)

    async def on_wakeups(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_wakeups_config import ShadesWakeupsView

        await show(interaction, await ShadesWakeupsView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction)))

    async def on_events(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_events_config import ShadesEventsView

        await show(interaction, await ShadesEventsView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction)))

    async def on_expression(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_expression_config import ShadesExpressionView

        await show(interaction, await ShadesExpressionView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction)))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        from modules.configs.shades_config import ShadesConfigView

        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
        await show(interaction, ShadesConfigView(bot, interaction.guild_id, interaction.user.id,
                                                 i18n.get_user_locale(interaction),
                                                 current_config=saved))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())
