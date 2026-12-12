"""``/config`` → Shades → Triggers → Scheduled wake-ups (PLAN §4.2 bis, §12, P2-12).

The server's wake-ups (active and paused): next fire in local time with its
timezone, repetition, text, author (the shade on its own or a member). From
here a manager can pause / resume one or delete it. Creating and editing go
through the shade (``wakeup.*`` actions: limits, moderation of the text).

Persistent (rule 8): stable ``moddy:shades:wakecfg:<item>`` custom ids on a
``timeout=None`` view registered in ``utils/persistent_views.py``; Manage
Server is re-checked on every click (``check_guild_perms``), and every value
is re-read from the database on each click.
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

logger = logging.getLogger("moddy.modules.shades_wakeups_config")

_MODULE_ID = "shades"
_PREFIX = "moddy:shades:wakecfg"
CID = {name: f"{_PREFIX}:{name}" for name in ("toggle", "delete", "back")}


def _wc(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.wakeups.{key}", locale=locale, **kwargs)


def wakeup_line(row: Dict[str, Any], locale: str) -> str:
    """One wake-up, every value in backticks (rule 6)."""
    from shades import recurrence, wakeups

    rule = row.get("recurrence")
    repeat = f"`{recurrence.describe(rule)}`" if rule else _wc("once", locale)
    author = (_wc("author_shade", locale) if not row.get("created_by")
              else f"<@{row['created_by']}>")
    status = _wc(f"status.{row['status']}", locale)
    line = _wc("line", locale, id=f"`{row['id']}`", channel=f"<#{row['channel_id']}>",
               next=f"`{wakeups.local_text(row['next_fire_at'], row.get('timezone') or 'UTC')}`",
               repeat=repeat, status=status)
    line += "\n-# " + _wc("note", locale, note=f"`{(row.get('note') or '')[:120]}`",
                          author=author)
    return line


async def _rows(bot, guild_id: int) -> Optional[List[Dict[str, Any]]]:
    repo = getattr(getattr(bot, "db", None), "wakeups", None)
    if repo is None:
        return None
    try:
        return await repo.list_guild(guild_id)
    except Exception:  # noqa: BLE001 - database down: the panel says so
        logger.warning("wake-ups panel: list failed for guild %s", guild_id)
        return None


class ShadesWakeupsView(BaseView):
    """Wake-ups list + pause / resume + delete. Persistent; Manage Server per click."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *,
                 rows: Optional[List[Dict[str, Any]]] = None, note: Optional[str] = None,
                 unavailable: bool = False):
        super().__init__()  # timeout=None
        self.bot = bot
        self.locale = locale
        rows = rows or []
        container = ui.Container()
        container.add_item(crumb(locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_wc('title', locale)}"))
        container.add_item(ui.TextDisplay(_wc("description", locale)))
        if note:
            container.add_item(ui.TextDisplay(f"-# {INFO} {note}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        lines = [wakeup_line(r, locale) for r in rows]
        body = (_wc("unavailable", locale) if unavailable
                else "\n".join(lines)[:3800] if lines else _wc("empty", locale))
        container.add_item(ui.TextDisplay(body))

        options = [discord.SelectOption(label=f"#{r['id']} — {(r.get('note') or '')[:80]}"[:100],
                                        value=str(r["id"])) for r in rows[:25]]
        placeholder_options = options or [discord.SelectOption(label="-", value="none")]
        toggle = ui.Select(custom_id=CID["toggle"], min_values=1, max_values=1,
                           placeholder=_wc("toggle_placeholder", locale)[:150],
                           options=placeholder_options, disabled=not options)
        toggle.callback = self.on_toggle
        container.add_item(ui.ActionRow(toggle))
        delete = ui.Select(custom_id=CID["delete"], min_values=1, max_values=1,
                           placeholder=_wc("delete_placeholder", locale)[:150],
                           options=list(placeholder_options), disabled=not options)
        delete.callback = self.on_delete
        container.add_item(ui.ActionRow(delete))
        self.add_item(container)

        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=CID["back"])
        back.callback = self.on_back
        self.add_item(ui.ActionRow(back))

    @classmethod
    async def build(cls, bot, guild_id: int, locale: str, *,
                    note: Optional[str] = None) -> "ShadesWakeupsView":
        rows = await _rows(bot, guild_id)
        return cls(bot, locale, rows=rows or [], note=note, unavailable=rows is None)

    async def _apply(self, interaction: discord.Interaction, status_for) -> None:
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        locale = i18n.get_user_locale(interaction)
        values = list((interaction.data or {}).get("values") or [])
        note = None
        if values and values[0].isdigit():
            from services import shades_wakeups

            wakeup_id = int(values[0])
            rows = await _rows(interaction.client, interaction.guild_id) or []
            row = next((r for r in rows if r["id"] == wakeup_id), None)
            ok = row is not None and await shades_wakeups.admin_set_status(
                interaction.client, interaction.guild_id, wakeup_id, status_for(row))
            note = _wc("saved" if ok else "failed", locale)
        await show(interaction, await ShadesWakeupsView.build(
            interaction.client, interaction.guild_id, locale, note=note))

    async def on_toggle(self, interaction: discord.Interaction):
        await self._apply(interaction,
                          lambda row: "active" if row["status"] == "paused" else "paused")

    async def on_delete(self, interaction: discord.Interaction):
        await self._apply(interaction, lambda row: "cancelled")

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_triggers_config import ShadesTriggersView

        await show(interaction, await ShadesTriggersView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction)))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())
