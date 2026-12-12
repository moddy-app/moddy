"""``/config`` → Shades → Memory (PLAN §9.3, §9.4, §12, P2-06).

The server's memory switches (server notes, channel notes, the widest scope a
member note born here may have elsewhere = ``memory.export_cap``), saved at
once, then the server and channel notes: the last ones, a select to delete
one, and a purge of each level confirmed by a second button. Members' own
notes are theirs (``/shades memory``): an admin never reads them here.

Persistent (rule 8): the back button is a stable custom id
(``moddy:shades:memcfg:back``); every other item is a
:class:`discord.ui.DynamicItem` (``moddy:shades:memcfg:opt:<name>``,
``moddy:shades:memcfg:del``, ``moddy:shades:memcfg:purge:<level>:<step>``).
Manage Server is re-checked on every click (``check_guild_perms``).
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from modules.configs._common import ack, check_guild_perms, crumb, show
from utils.emojis import BACK, DELETE, INFO, MODDY_SQUARE_MIN
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.shades_memory_config")

_MODULE_ID = "shades"
_CID_BACK = "moddy:shades:memcfg:back"
MAX_ROWS = 10

OPTIONS = {
    "guild": ("on", "off"),
    "channel": ("on", "off"),
    "export_cap": ("origin_guild", "same_shade", "all_shades"),
}


def _tc(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.memory.{key}", locale=locale, **kwargs)


def option_value(config: Dict[str, Any], name: str) -> str:
    memory = (config or {}).get("memory") or {}
    if name == "export_cap":
        value = memory.get("export_cap") or "same_shade"
        return value if value in OPTIONS["export_cap"] else "same_shade"
    return "on" if memory.get(name, True) else "off"


def apply_option(config: Dict[str, Any], name: str, value: str) -> Dict[str, Any]:
    if value not in OPTIONS.get(name, ()):
        return config
    memory = dict(config.get("memory") or {})
    memory[name] = value if name == "export_cap" else value == "on"
    config["memory"] = memory
    return config


class MemoryOptionSelect(ui.DynamicItem[ui.Select],
                         template=r"moddy:shades:memcfg:opt:(?P<name>guild|channel|export_cap)"):
    """One memory switch, saved at once."""

    def __init__(self, name: str, locale: str = "en-US", current: Optional[str] = None):
        current = current or ("same_shade" if name == "export_cap" else "on")
        super().__init__(ui.Select(
            custom_id=f"moddy:shades:memcfg:opt:{name}", min_values=1, max_values=1,
            options=[discord.SelectOption(
                label=_tc(f"options.{name}.values.{v}.label", locale)[:100],
                description=_tc(f"options.{name}.values.{v}.description", locale)[:100],
                value=v, default=(v == current)) for v in OPTIONS[name]]))
        self.name = name

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select,
                             match: "re.Match"):
        return cls(match["name"], i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        saved = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
        note = None
        if not saved:
            note = _tc("save_first", locale)
        elif self.item.values:
            config = apply_option(dict(saved), self.name, self.item.values[0])
            config.pop("state", None)  # the Manage panel owns the state
            ok, error = await bot.module_manager.save_module_config(
                interaction.guild_id, _MODULE_ID, config, actor_id=interaction.user.id,
                locale=locale)
            note = _tc("saved", locale) if ok else t("modules.config.save.error", locale=locale,
                                                    error=error)
        await show(interaction, await ShadesMemoryView.build(bot, interaction.guild_id, locale,
                                                             note=note))


class MemoryNoteSelect(ui.DynamicItem[ui.Select], template=r"moddy:shades:memcfg:del"):
    """Delete one server / channel note of this server."""

    def __init__(self, rows: Optional[List[Dict[str, Any]]] = None, locale: str = "en-US"):
        options = [discord.SelectOption(
            label=str(r.get("key") or "?")[:100],
            description=str(r.get("value") or "")[:100] or None,
            value=str(r["id"])[:100]) for r in (rows or [])[:25]]
        if not options:
            options = [discord.SelectOption(label="-", value="none")]
        super().__init__(ui.Select(custom_id="moddy:shades:memcfg:del",
                                   placeholder=_tc("delete_placeholder", locale)[:150],
                                   options=options))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select,
                             match: "re.Match"):
        return cls(locale=i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from shades.memory import store

        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        repo = store.repo(bot)
        deleted, ok = 0, repo is not None
        try:
            for note_id in [v for v in (self.item.values or []) if v != "none"]:
                deleted += bool(await repo.delete_guild_note(note_id, interaction.guild_id))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Shades memory note delete failed: %s", exc)
            ok = False
        note = _tc("deleted", locale, count=deleted) if ok else _tc("failed", locale)
        await show(interaction, await ShadesMemoryView.build(bot, interaction.guild_id, locale,
                                                             note=note))


class MemoryPurgeButton(ui.DynamicItem[ui.Button],
                        template=r"moddy:shades:memcfg:purge:(?P<level>guild|channel):"
                                 r"(?P<step>ask|confirm|cancel)"):
    """Purge every server (or channel) note of this server: ask → confirm."""

    def __init__(self, level: str, step: str = "ask", locale: str = "en-US",
                 disabled: bool = False):
        style = (discord.ButtonStyle.secondary if step == "cancel"
                 else discord.ButtonStyle.danger)
        label = (_tc(f"purge.{level}", locale) if step == "ask"
                 else _tc(f"purge.{step}", locale))
        super().__init__(ui.Button(
            label=label[:80], style=style, disabled=disabled,
            emoji=discord.PartialEmoji.from_str(BACK if step == "cancel" else DELETE),
            custom_id=f"moddy:shades:memcfg:purge:{level}:{step}"))
        self.level, self.step = level, step

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: "re.Match"):
        return cls(match["level"], match["step"], i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        if self.step == "ask":
            await show(interaction, await ShadesMemoryView.build(
                bot, interaction.guild_id, locale, confirm=self.level))
            return
        note = None
        if self.step == "confirm":
            from shades.memory import store

            repo = store.repo(bot)
            total, ok = 0, repo is not None
            try:
                while ok:
                    n = await repo.purge_guild(interaction.guild_id, self.level)
                    total += n
                    if n < 5000:
                        break
            except Exception as exc:  # noqa: BLE001
                logger.warning("Shades memory purge failed: %s", exc)
                ok = False
            note = _tc("purged", locale, count=total) if ok else _tc("failed", locale)
        await show(interaction, await ShadesMemoryView.build(bot, interaction.guild_id, locale,
                                                             note=note))


class ShadesMemoryView(BaseView):
    """Memory screen of the Shades panel. Persistent: yes (back + dynamic items)."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *,
                 config: Optional[Dict[str, Any]] = None,
                 rows: Optional[List[Dict[str, Any]]] = None,
                 counts: Optional[Dict[str, int]] = None, confirm: Optional[str] = None,
                 note: Optional[str] = None, failed: bool = False, shell: bool = True):
        super().__init__()  # timeout=None
        self.locale = locale
        config = config or {}
        counts = counts or {}
        rows = list(rows or [])
        container = ui.Container()
        container.add_item(crumb(locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_tc('title', locale)}"))
        container.add_item(ui.TextDisplay(_tc("description", locale)))
        if note:
            container.add_item(ui.TextDisplay(f"-# {INFO} {note}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        if confirm is not None:
            container.add_item(ui.TextDisplay(f"### {DELETE} {_tc('purge.title', locale)}"))
            container.add_item(ui.TextDisplay(_tc(f"purge.body_{confirm}", locale,
                                                  count=counts.get(confirm, 0))))
            container.add_item(ui.ActionRow(MemoryPurgeButton(confirm, "confirm", locale),
                                            MemoryPurgeButton(confirm, "cancel", locale)))
            self.add_item(container)
            return

        for name in OPTIONS:
            container.add_item(ui.TextDisplay(
                f"**{_tc(f'options.{name}.section_title', locale)}**\n"
                f"-# {_tc(f'options.{name}.section_description', locale)}"))
            container.add_item(ui.ActionRow(MemoryOptionSelect(
                name, locale, option_value(config, name))))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(
            f"**{_tc('notes_title', locale)}**\n-# " + _tc(
                "counts", locale, guild=counts.get("guild", 0),
                channel=counts.get("channel", 0), member=counts.get("member", 0))))
        if failed:
            container.add_item(ui.TextDisplay(f"-# {_tc('failed', locale)}"))
        elif not rows and not shell:
            container.add_item(ui.TextDisplay(f"-# {_tc('empty', locale)}"))
        for row in rows[:MAX_ROWS]:
            level = _tc(f"levels.{row.get('level')}", locale)
            where = f" <#{row['channel_id']}>" if row.get("channel_id") else ""
            value = discord.utils.escape_markdown(str(row.get("value") or ""))[:200]
            key = str(row.get("key") or "").replace("`", "'")
            container.add_item(ui.TextDisplay(f"**`{key}`** — {value}\n-# {level}{where}"))
        if rows or shell:
            container.add_item(ui.ActionRow(MemoryNoteSelect(rows, locale)))
        container.add_item(ui.ActionRow(
            MemoryPurgeButton("guild", "ask", locale, disabled=not counts.get("guild") and not shell),
            MemoryPurgeButton("channel", "ask", locale,
                              disabled=not counts.get("channel") and not shell)))
        container.add_item(ui.TextDisplay(f"-# {_tc('hint', locale)}"))
        self.add_item(container)

        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=_CID_BACK)
        back.callback = self.on_back
        self.add_item(ui.ActionRow(back))

    @classmethod
    async def build(cls, bot, guild_id: int, locale: str, *, confirm: Optional[str] = None,
                    note: Optional[str] = None) -> "ShadesMemoryView":
        from shades.memory import store

        config = await bot.module_manager.get_module_config(guild_id, _MODULE_ID) or {}
        repo = store.repo(bot)
        rows: List[Dict[str, Any]] = []
        counts: Dict[str, int] = {}
        failed = repo is None
        if repo is not None:
            try:
                counts = await repo.count_guild(guild_id)
                rows = await repo.guild_notes(guild_id, limit=MAX_ROWS)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Shades memory config read failed: %s", exc)
                failed = True
        return cls(bot, locale, config=config, rows=rows, counts=counts, confirm=confirm,
                   note=note, failed=failed, shell=False)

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
        bot.add_dynamic_items(MemoryOptionSelect, MemoryNoteSelect, MemoryPurgeButton)
