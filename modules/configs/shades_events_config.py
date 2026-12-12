"""``/config`` → Shades → Triggers → Event subscriptions (PLAN §4.2 ter, §12, P2-13).

The server's subscriptions (active and paused): event, destination channel,
filters, chance, cooldown, grouping, note and author. From here a manager can
pause / resume or delete one, and switch ``events.on_own`` (subscriptions the
shade sets on its own; off by default). Creating and editing go through the
shade (``events.*`` actions: whitelist, filters, confidentiality, moderation).

Persistent (rule 8): stable ``moddy:shades:evtcfg:<item>`` custom ids on a
``timeout=None`` view registered in ``utils/persistent_views.py``; Manage
Server is re-checked on every click (``check_guild_perms``) and every value is
re-read on each click.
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

logger = logging.getLogger("moddy.modules.shades_events_config")

_MODULE_ID = "shades"
_PREFIX = "moddy:shades:evtcfg"
CID = {name: f"{_PREFIX}:{name}" for name in ("toggle", "delete", "own", "back")}


def _ec(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.events.{key}", locale=locale, **kwargs)


def subscription_line(row: Dict[str, Any], locale: str) -> str:
    """One subscription, every value in backticks (rule 6)."""
    filters = row.get("filters") or {}
    parts = [f"<#{c}>" for c in filters.get("channel_ids") or []]
    parts += [f"<@&{r}>" for r in filters.get("role_ids") or []]
    if filters.get("bots"):
        parts.append(f"`bots: {filters['bots']}`")
    author = (_ec("author_shade", locale) if not row.get("created_by")
              else f"<@{row['created_by']}>")
    line = _ec("line", locale, id=f"`{row['id']}`", event=f"`{row['event']}`",
               channel=f"<#{row['channel_id']}>", status=_ec(f"status.{row['status']}", locale))
    line += "\n-# " + _ec("details", locale, chance=f"`{row.get('chance') or 100}%`",
                          cooldown=f"`{(row.get('cooldown') or 0) // 60} min`",
                          aggregate=_ec("yes" if row.get("aggregate") else "no", locale),
                          filters=" ".join(parts) or _ec("no_filter", locale))
    line += "\n-# " + _ec("note", locale, note=f"`{(row.get('note') or '')[:120]}`",
                          author=author)
    return line


async def _rows(bot, guild_id: int) -> Optional[List[Dict[str, Any]]]:
    repo = getattr(getattr(bot, "db", None), "event_subscriptions", None)
    if repo is None:
        return None
    try:
        return await repo.list_guild(guild_id)
    except Exception:  # noqa: BLE001 - database down: the panel says so
        logger.warning("event subscriptions panel: list failed for guild %s", guild_id)
        return None


def apply_own(config: Dict[str, Any]) -> Dict[str, Any]:
    events = dict(config.get("events") or {}) if isinstance(config.get("events"), dict) else {}
    events["on_own"] = not (events.get("on_own") is True)
    config["events"] = events
    return config


class ShadesEventsView(BaseView):
    """Subscriptions list + pause / resume + delete + "on its own". Persistent."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *,
                 rows: Optional[List[Dict[str, Any]]] = None, on_own: bool = False,
                 note: Optional[str] = None, unavailable: bool = False):
        super().__init__()  # timeout=None
        self.bot = bot
        self.locale = locale
        rows = rows or []
        container = ui.Container()
        container.add_item(crumb(locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_ec('title', locale)}"))
        container.add_item(ui.TextDisplay(_ec("description", locale)))
        if note:
            container.add_item(ui.TextDisplay(f"-# {INFO} {note}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        lines = [subscription_line(r, locale) for r in rows]
        body = (_ec("unavailable", locale) if unavailable
                else "\n".join(lines)[:3800] if lines else _ec("empty", locale))
        container.add_item(ui.TextDisplay(body))

        options = [discord.SelectOption(label=f"#{r['id']} — {r['event']}"[:100],
                                        value=str(r["id"])) for r in rows[:25]]
        placeholder = options or [discord.SelectOption(label="-", value="none")]
        toggle = ui.Select(custom_id=CID["toggle"], min_values=1, max_values=1,
                           placeholder=_ec("toggle_placeholder", locale)[:150],
                           options=placeholder, disabled=not options)
        toggle.callback = self.on_toggle
        container.add_item(ui.ActionRow(toggle))
        delete = ui.Select(custom_id=CID["delete"], min_values=1, max_values=1,
                           placeholder=_ec("delete_placeholder", locale)[:150],
                           options=list(placeholder), disabled=not options)
        delete.callback = self.on_delete
        container.add_item(ui.ActionRow(delete))

        container.add_item(ui.TextDisplay(
            f"**{_ec('own.section_title', locale)}**\n-# {_ec('own.section_description', locale)}"
            f"\n{_ec('own.on' if on_own else 'own.off', locale)}"))
        own = ui.Button(label=_ec("own.disable" if on_own else "own.enable", locale)[:80],
                        style=discord.ButtonStyle.secondary, custom_id=CID["own"])
        own.callback = self.on_own
        container.add_item(ui.ActionRow(own))
        self.add_item(container)

        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=CID["back"])
        back.callback = self.on_back
        self.add_item(ui.ActionRow(back))

    @classmethod
    async def build(cls, bot, guild_id: int, locale: str, *,
                    note: Optional[str] = None) -> "ShadesEventsView":
        rows = await _rows(bot, guild_id)
        config = await bot.module_manager.get_module_config(guild_id, _MODULE_ID) or {}
        from shades import events
        return cls(bot, locale, rows=rows or [], on_own=events.settings_of(config).on_own,
                   note=note, unavailable=rows is None)

    async def _status(self, interaction: discord.Interaction, status_for) -> None:
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        locale = i18n.get_user_locale(interaction)
        values = list((interaction.data or {}).get("values") or [])
        note = None
        if values and values[0].isdigit():
            from services import shades_events

            sub_id = int(values[0])
            rows = await _rows(interaction.client, interaction.guild_id) or []
            row = next((r for r in rows if r["id"] == sub_id), None)
            ok = row is not None and await shades_events.admin_set_status(
                interaction.client, interaction.guild_id, sub_id, status_for(row))
            note = _ec("saved" if ok else "failed", locale)
        await show(interaction, await ShadesEventsView.build(
            interaction.client, interaction.guild_id, locale, note=note))

    async def on_toggle(self, interaction: discord.Interaction):
        await self._status(interaction,
                           lambda row: "active" if row["status"] == "paused" else "paused")

    async def on_delete(self, interaction: discord.Interaction):
        await self._status(interaction, lambda row: "cancelled")

    async def on_own(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_triggers_config import _save

        note = await _save(interaction, apply_own)
        await show(interaction, await ShadesEventsView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction),
            note=note))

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
