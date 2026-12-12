"""``/shades memory``: a member sees, deletes and exports what the shades
remember about them (PLAN §9.4, §9.7, P2-06).

Ephemeral Components V2 panel. Every item is a persistent
:class:`discord.ui.DynamicItem` that carries the owner's id and re-checks
``interaction.user.id`` on **every** click: nobody can read, delete or export
someone else's notes. Only notes **about** the member are listed (never the
server notes they wrote as an admin).

Custom ids:

- ``moddy:shades:mem:<owner>:page:<n>`` — show page ``n``;
- ``moddy:shades:mem:<owner>:export:0`` — the JSON export (RGPD access right);
- ``moddy:shades:mem:<owner>:wipe:<guild>:ask|confirm|cancel`` — delete every
  note born on ``guild`` (``0`` = every server), confirmed by a second button;
- ``moddy:shades:mem:<owner>:del:<page>`` — the select deleting one note of
  the page shown.

Only one shade exists (Moddy) until P2-09, so "delete by shade" is "delete
everything" for now.
"""

from __future__ import annotations

import io
import json
import logging
import re
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from utils.errors import NotYours
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.utils.shades_memory_views")

PAGE_SIZE = 8
EXPORT_NAME = "moddy-shades-memory.json"

_BUTTON = (r"moddy:shades:mem:(?P<owner>\d{1,22}):(?P<action>page|export|wipe):(?P<arg>\d{1,22})"
           r"(?::(?P<step>ask|confirm|cancel))?")
_SELECT = r"moddy:shades:mem:(?P<owner>\d{1,22}):del:(?P<page>\d{1,6})"


def _tm(key: str, locale: str, **kwargs) -> str:
    return t(f"shades.memory.{key}", locale=locale, **kwargs)


def _check_owner(interaction: discord.Interaction, owner_id: int) -> None:
    if interaction.user.id != owner_id:
        raise NotYours()


def _guarded(callback):
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001 — funnel everything to the handler
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


def _server(bot, guild_id: int) -> str:
    guild = bot.get_guild(guild_id) if bot is not None else None
    name = getattr(guild, "name", None)
    return f"`{discord.utils.escape_markdown(name)[:60]}`" if name else f"`{guild_id}`"


def note_line(bot, row: Dict[str, Any], locale: str) -> str:
    key = str(row.get("key") or "").replace("`", "'")
    value = discord.utils.escape_markdown(str(row.get("value") or ""))[:200]
    updated = row.get("updated_at")
    when = f" · <t:{int(updated.timestamp())}:R>" if updated is not None else ""
    where = _tm("line_where", locale, server=_server(bot, int(row.get("guild_id") or 0)))
    return f"**`{key}`** — {value}\n-# {where}{when}"


class MemoryButton(ui.DynamicItem[ui.Button], template=_BUTTON):
    """Page / export / wipe (ask → confirm | cancel). Auth: owner only."""

    _STYLE = {"page": discord.ButtonStyle.secondary, "export": discord.ButtonStyle.secondary,
              "ask": discord.ButtonStyle.danger, "confirm": discord.ButtonStyle.danger,
              "cancel": discord.ButtonStyle.secondary}

    def __init__(self, owner_id: int, action: str, arg: int = 0, step: Optional[str] = None,
                 *, locale: str = "en-US", label: Optional[str] = None, emoji: Optional[str] = None,
                 disabled: bool = False):
        custom_id = f"moddy:shades:mem:{owner_id}:{action}:{arg}" + (f":{step}" if step else "")
        style = self._STYLE.get(step or action, discord.ButtonStyle.secondary)
        super().__init__(ui.Button(
            label=(label or _tm(f"buttons.{action}", locale))[:80], style=style,
            emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            custom_id=custom_id, disabled=disabled))
        self.owner_id, self.action, self.arg, self.step = owner_id, action, arg, step

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: "re.Match"):
        return cls(int(match["owner"]), match["action"], int(match["arg"]), match["step"],
                   locale=i18n.get_user_locale(interaction))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        _check_owner(interaction, self.owner_id)
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        if self.action == "page":
            await interaction.response.defer()
            await interaction.edit_original_response(
                view=await MemoryView.build(bot, self.owner_id, locale, page=self.arg,
                                            guild_id=interaction.guild_id or 0))
            return
        if self.action == "export":
            await interaction.response.defer(ephemeral=True, thinking=True)
            from shades.memory import store
            data = await store.export(bot, self.owner_id)
            if data is None:
                await interaction.followup.send(_tm("failed", locale), ephemeral=True)
                return
            payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            await interaction.followup.send(
                view=ExportView(locale, count=len(data["notes"])),
                file=discord.File(io.BytesIO(payload), filename=EXPORT_NAME), ephemeral=True)
            return
        # wipe
        guild_id = self.arg
        if self.step in ("ask", "cancel"):
            await interaction.response.defer()
            await interaction.edit_original_response(view=await MemoryView.build(
                bot, self.owner_id, locale, guild_id=interaction.guild_id or 0,
                confirm=guild_id if self.step == "ask" else None))
            return
        await interaction.response.defer()
        from shades.memory import store
        repo = store.repo(bot)
        deleted, ok = 0, repo is not None
        try:
            while ok:
                n = await repo.delete_user_notes(self.owner_id, guild_id=guild_id or None)
                deleted += n
                if n < 5000:
                    break
        except Exception as exc:  # noqa: BLE001
            logger.warning("Shades memory wipe failed for %s: %s", self.owner_id, exc)
            ok = False
        note = _tm("wiped", locale, count=deleted) if ok else _tm("failed", locale)
        await interaction.edit_original_response(view=await MemoryView.build(
            bot, self.owner_id, locale, guild_id=interaction.guild_id or 0, note=note))


class MemoryDeleteSelect(ui.DynamicItem[ui.Select], template=_SELECT):
    """Delete one note of the page shown. Auth: owner only, and the repository
    only deletes a note **about** the owner."""

    def __init__(self, owner_id: int, page: int = 0, *, locale: str = "en-US",
                 rows: Optional[List[Dict[str, Any]]] = None):
        options = [discord.SelectOption(
            label=str(r.get("key") or "?")[:100],
            description=str(r.get("value") or "")[:100] or None,
            value=str(r["id"])[:100]) for r in (rows or [])[:25]]
        if not options:  # registration shell / empty page
            options = [discord.SelectOption(label="-", value="none")]
        super().__init__(ui.Select(placeholder=_tm("delete_placeholder", locale)[:150],
                                   options=options,
                                   custom_id=f"moddy:shades:mem:{owner_id}:del:{page}"))
        self.owner_id, self.page = owner_id, page

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select,
                             match: "re.Match"):
        return cls(int(match["owner"]), int(match["page"]),
                   locale=i18n.get_user_locale(interaction))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        _check_owner(interaction, self.owner_id)
        await interaction.response.defer()
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        values = [v for v in (self.item.values or []) if v != "none"]
        from shades.memory import store
        repo = store.repo(bot)
        deleted = 0
        ok = repo is not None
        try:
            for note_id in values:
                deleted += bool(await repo.delete_user_note(note_id, self.owner_id))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Shades memory delete failed: %s", exc)
            ok = False
        note = _tm("deleted", locale, count=deleted) if ok else _tm("failed", locale)
        await interaction.edit_original_response(view=await MemoryView.build(
            bot, self.owner_id, locale, page=self.page, guild_id=interaction.guild_id or 0,
            note=note))


class MemoryView(BaseView):
    """The ``/shades memory`` panel. Persistent: yes (DynamicItems only)."""

    __persistent__ = True

    def __init__(self, bot=None, owner_id: int = 0, locale: str = "en-US", *,
                 rows: Optional[List[Dict[str, Any]]] = None, total: int = 0, page: int = 0,
                 guild_id: int = 0, scope: Optional[str] = None,
                 confirm: Optional[int] = None, note: Optional[str] = None,
                 failed: bool = False):
        super().__init__()  # timeout=None
        from utils.emojis import BACK, DELETE, DOWNLOAD, INFO, MODDY_SQUARE_MIN, NEXT

        rows = list(rows or [])
        container = ui.Container()
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_tm('title', locale)}"))
        container.add_item(ui.TextDisplay(_tm("description", locale)))
        if scope:
            container.add_item(ui.TextDisplay(
                f"-# {_tm('scope_line', locale, scope=_tm(f'scopes.{scope}', locale))}"))
        if note:
            container.add_item(ui.TextDisplay(f"-# {INFO} {note}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        if confirm is not None:
            where = (_tm("wipe.everywhere", locale) if not confirm
                     else _tm("wipe.server", locale, server=_server(bot, confirm)))
            container.add_item(ui.TextDisplay(f"### {DELETE} {_tm('wipe.title', locale)}"))
            container.add_item(ui.TextDisplay(_tm("wipe.body", locale, where=where)))
            container.add_item(ui.ActionRow(
                MemoryButton(owner_id, "wipe", confirm, "confirm", locale=locale,
                             label=_tm("buttons.confirm", locale), emoji=DELETE),
                MemoryButton(owner_id, "wipe", confirm, "cancel", locale=locale,
                             label=_tm("buttons.cancel", locale), emoji=BACK)))
            self.add_item(container)
            return

        if failed:
            container.add_item(ui.TextDisplay(f"-# {_tm('failed', locale)}"))
        elif not rows:
            container.add_item(ui.TextDisplay(f"-# {_tm('empty', locale)}"))
        for row in rows:
            container.add_item(ui.TextDisplay(note_line(bot, row, locale)))
        pages = max(1, -(-total // PAGE_SIZE))
        if total:
            container.add_item(ui.TextDisplay(
                f"-# {_tm('page', locale, page=page + 1, pages=pages, count=total)}"))
        if rows:
            container.add_item(ui.ActionRow(MemoryDeleteSelect(owner_id, page, locale=locale,
                                                               rows=rows)))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.ActionRow(
            MemoryButton(owner_id, "page", max(0, page - 1), locale=locale,
                         label=_tm("buttons.previous", locale), emoji=BACK,
                         disabled=page <= 0),
            MemoryButton(owner_id, "page", page + 1, locale=locale,
                         label=_tm("buttons.next", locale), emoji=NEXT,
                         disabled=page + 1 >= pages),
            MemoryButton(owner_id, "export", 0, locale=locale, emoji=DOWNLOAD,
                         disabled=not total)))
        wipes = []
        if guild_id:
            wipes.append(MemoryButton(owner_id, "wipe", guild_id, "ask", locale=locale,
                                      label=_tm("buttons.wipe_server", locale), emoji=DELETE,
                                      disabled=not total))
        wipes.append(MemoryButton(owner_id, "wipe", 0, "ask", locale=locale,
                                  label=_tm("buttons.wipe_all", locale), emoji=DELETE,
                                  disabled=not total))
        container.add_item(ui.ActionRow(*wipes))
        container.add_item(ui.TextDisplay(f"-# {_tm('hint', locale)}"))
        self.add_item(container)

    @classmethod
    async def build(cls, bot, owner_id: int, locale: str, *, page: int = 0, guild_id: int = 0,
                    confirm: Optional[int] = None, note: Optional[str] = None) -> "MemoryView":
        from shades.memory import store

        repo = store.repo(bot)
        rows: List[Dict[str, Any]] = []
        total, failed = 0, False
        scope = await store.get_scope(bot, owner_id)
        if repo is None:
            failed = True
        else:
            try:
                total = await repo.count_for_user(owner_id)
                pages = max(1, -(-total // PAGE_SIZE))
                page = min(max(0, page), pages - 1)
                rows = await repo.for_user(owner_id, limit=PAGE_SIZE, offset=page * PAGE_SIZE)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Shades memory panel read failed: %s", exc)
                failed = True
        return cls(bot, owner_id, locale, rows=rows, total=total, page=page, guild_id=guild_id,
                   scope=scope, confirm=confirm, note=note, failed=failed)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: owner only — owner_id is in every custom_id, checked on click."""
        bot.add_dynamic_items(MemoryButton, MemoryDeleteSelect)


class ExportView(BaseView):
    """The card sent with the JSON file. Nothing interactive."""

    def __init__(self, locale: str = "en-US", *, count: int = 0):
        super().__init__(timeout=None)
        from utils.emojis import DOWNLOAD

        container = ui.Container()
        container.add_item(ui.TextDisplay(f"### {DOWNLOAD} {_tm('export.title', locale)}"))
        container.add_item(ui.TextDisplay(_tm("export.body", locale, count=count)))
        container.add_item(ui.File(f"attachment://{EXPORT_NAME}"))
        self.add_item(container)
