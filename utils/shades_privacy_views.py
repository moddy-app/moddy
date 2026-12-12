"""``/preferences`` → Shades: stop being read, erase my Shades data (PLAN §9.7).

Built into :class:`cogs.preferences.PreferencesView` (page ``shades``) and its
confirmation page (``shades_erase``). Every item is a persistent
:class:`discord.ui.DynamicItem` that carries the owner's id and re-checks
``interaction.user.id`` on **every** click: nobody can opt someone else out
or erase someone else's data.

Custom ids:

- ``moddy:pref:shades:read:<owner>:<guild>`` — the "read me" select
  (``guild`` = the server the panel was opened in, ``0`` in DMs);
- ``moddy:pref:shades:memscope:<owner>`` — the memory scope select (P2-06:
  origin_guild / same_shade / all_shades, PLAN §9.3);
- ``moddy:shades:erase:<owner>:ask|confirm|cancel`` — erasure, confirmed by a
  second button only the owner can click;
- ``moddy:shades:erase:<owner>:start`` — the same "erase my data" button,
  posted in a channel by the ``privacy.erase_my_data`` action (P1-08): it
  opens the confirmation page as an **ephemeral** message instead of editing
  the public one (:func:`erase_prompt_view`).
"""

from __future__ import annotations

import logging
import re
from typing import Optional, Set

import discord
from discord import ui

import config
from shades import is_available, privacy
from cogs.error_handler import BaseView
from utils.errors import NotYours
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.utils.shades_privacy_views")

_READ_TEMPLATE = r"moddy:pref:shades:read:(?P<owner>\d{1,22}):(?P<guild>\d{1,22})"
_SCOPE_TEMPLATE = r"moddy:pref:shades:memscope:(?P<owner>\d{1,22})"
_ERASE_TEMPLATE = r"moddy:shades:erase:(?P<owner>\d{1,22}):(?P<action>ask|start|confirm|cancel)"

READ_CHOICES = ("read", "guild", "global")


def _tp(key: str, locale: str, **kwargs) -> str:
    return t(f"commands.preferences.shades.{key}", locale=locale, **kwargs)


def section_visible() -> bool:
    """The Shades section shows while Shades runs somewhere (test servers)."""
    return bool(getattr(config, "SHADES_ENABLED", False))


def current_choice(scopes: Optional[Set[int]], guild_id: int) -> str:
    scopes = scopes or set()
    if privacy.GLOBAL_SCOPE_ID in scopes:
        return "global"
    if guild_id and guild_id in scopes:
        return "guild"
    return "read"


def _guarded(callback):
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001 — funnel everything to the handler
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


def _check_owner(interaction: discord.Interaction, owner_id: int) -> None:
    if interaction.user.id != owner_id:
        raise NotYours()


async def apply_choice(bot, user_id: int, guild_id: int, choice: str) -> bool:
    """Write ``choice`` for ``user_id``; True when every write worked."""
    results = []
    if choice == "global":
        results.append(await privacy.opt_out(bot, user_id, privacy.GLOBAL))
    elif choice == "guild" and guild_id:
        results.append(await privacy.opt_out(bot, user_id, guild_id))
        results.append(await privacy.opt_in(bot, user_id, privacy.GLOBAL))
    else:  # read me again (here, and everywhere)
        results.append(await privacy.opt_in(bot, user_id, privacy.GLOBAL))
        if guild_id:
            results.append(await privacy.opt_in(bot, user_id, guild_id))
    return all(r.ok for r in results)


async def _show(interaction: discord.Interaction, page: str, *, note: Optional[str] = None,
                new_ephemeral: bool = False):
    """Edit the clicked message into ``page`` (or answer with a new ephemeral one)."""
    from cogs.preferences import PreferencesView

    bot = interaction.client
    locale = i18n.get_user_locale(interaction)
    if not interaction.response.is_done():
        if new_ephemeral:
            await interaction.response.defer(ephemeral=True, thinking=True)
        else:
            await interaction.response.defer()
    user_data = await bot.db.get_user(interaction.user.id)
    view = await PreferencesView.build(bot, interaction.user.id, locale, user_data, page=page,
                                       guild_id=interaction.guild_id or 0, note=note)
    if new_ephemeral:
        await interaction.followup.send(view=view, ephemeral=True)
    else:
        await interaction.edit_original_response(view=view)


class ShadesReadSelect(ui.DynamicItem[ui.Select], template=_READ_TEMPLATE):
    """Read me / not on this server / nowhere. Auth: owner only."""

    def __init__(self, owner_id: int, guild_id: int = 0, *, locale: str = "en-US",
                 current: str = "read"):
        choices = [c for c in READ_CHOICES
                   if c != "guild" or (guild_id and is_available(guild_id))]
        options = [discord.SelectOption(
            label=_tp(f"read.options.{c}", locale)[:100],
            description=_tp(f"read.descriptions.{c}", locale)[:100],
            value=c, default=(c == current)) for c in choices]
        super().__init__(ui.Select(
            placeholder=_tp("read.placeholder", locale)[:150], options=options,
            custom_id=f"moddy:pref:shades:read:{owner_id}:{guild_id}"))
        self.owner_id = owner_id
        self.guild_id = guild_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select,
                             match: "re.Match"):
        return cls(int(match["owner"]), int(match["guild"]),
                   locale=i18n.get_user_locale(interaction))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        _check_owner(interaction, self.owner_id)
        await interaction.response.defer()  # ack first: DB + Redis writes
        choice = self.item.values[0] if self.item.values else "read"
        ok = await apply_choice(interaction.client, self.owner_id, self.guild_id, choice)
        locale = i18n.get_user_locale(interaction)
        await _show(interaction, "shades",
                    note=_tp(f"read.done.{choice}" if ok else "failed", locale))


MEMORY_SCOPES = ("origin_guild", "same_shade", "all_shades")


class ShadesMemoryScopeSelect(ui.DynamicItem[ui.Select], template=_SCOPE_TEMPLATE):
    """Where the shades may use what they remember about me (PLAN §9.3). Owner only."""

    def __init__(self, owner_id: int, *, locale: str = "en-US", current: str = "same_shade"):
        options = [discord.SelectOption(
            label=_tp(f"memory.options.{c}", locale)[:100],
            description=_tp(f"memory.descriptions.{c}", locale)[:100],
            value=c, default=(c == current)) for c in MEMORY_SCOPES]
        super().__init__(ui.Select(
            placeholder=_tp("memory.placeholder", locale)[:150], options=options,
            custom_id=f"moddy:pref:shades:memscope:{owner_id}"))
        self.owner_id = owner_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select,
                             match: "re.Match"):
        return cls(int(match["owner"]), locale=i18n.get_user_locale(interaction))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        _check_owner(interaction, self.owner_id)
        await interaction.response.defer()  # ack first: DB write
        from shades.memory import store

        choice = self.item.values[0] if self.item.values else "same_shade"
        ok = await store.set_scope(interaction.client, self.owner_id, choice)
        locale = i18n.get_user_locale(interaction)
        await _show(interaction, "shades",
                    note=_tp(f"memory.done.{choice}" if ok else "failed", locale))


class ShadesEraseButton(ui.DynamicItem[ui.Button], template=_ERASE_TEMPLATE):
    """Erase my Shades data: ask → confirm / cancel. Auth: owner only."""

    _STYLE = {"ask": discord.ButtonStyle.danger, "start": discord.ButtonStyle.danger,
              "confirm": discord.ButtonStyle.danger, "cancel": discord.ButtonStyle.secondary}
    #: ``start`` reads like ``ask``.
    _LABEL = {"start": "ask"}

    def __init__(self, owner_id: int, action: str = "ask", *, locale: str = "en-US"):
        from utils.emojis import BACK, DELETE

        super().__init__(ui.Button(
            label=_tp(f"erase.buttons.{self._LABEL.get(action, action)}", locale)[:80],
            style=self._STYLE[action],
            emoji=discord.PartialEmoji.from_str(BACK if action == "cancel" else DELETE),
            custom_id=f"moddy:shades:erase:{owner_id}:{action}"))
        self.owner_id = owner_id
        self.action = action

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: "re.Match"):
        return cls(int(match["owner"]), match["action"],
                   locale=i18n.get_user_locale(interaction))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        _check_owner(interaction, self.owner_id)
        if self.action == "ask":
            await _show(interaction, "shades_erase")
            return
        if self.action == "start":
            await _show(interaction, "shades_erase", new_ephemeral=True)
            return
        if self.action == "cancel":
            await _show(interaction, "shades")
            return
        await interaction.response.defer()  # ack first: the erasure takes a moment
        locale = i18n.get_user_locale(interaction)
        result = await privacy.erase_my_data(interaction.client, self.owner_id)
        if not result.ok:
            note = _tp("failed", locale)
        else:
            note = _tp("erase.done", locale, turns=result.turns,
                       messages=result.ring_removed + result.conversations)
            if result.kept_blocks:
                note += "\n" + _tp("erase.kept", locale)
            if not result.complete:
                note += "\n" + _tp("erase.partial", locale)
        await _show(interaction, "shades", note=note)


def add_shades_page(container: ui.Container, *, owner_id: int, guild_id: int, locale: str,
                    scopes: Optional[Set[int]], note: Optional[str] = None,
                    memory_scope: Optional[str] = "same_shade") -> None:
    """The Shades page of /preferences (owner_id = the panel's owner)."""
    from utils.emojis import INFO, MODDY_SQUARE_MIN

    container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_tp('title', locale)}"))
    container.add_item(ui.TextDisplay(_tp("description", locale)))
    if note:
        container.add_item(ui.TextDisplay(f"-# {INFO} {note}"))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    container.add_item(ui.TextDisplay(f"**{_tp('read.label', locale)}**\n"
                                      f"-# {_tp('read.help', locale)}"))
    if scopes is None:
        container.add_item(ui.TextDisplay(f"-# {_tp('failed', locale)}"))
    else:
        container.add_item(ui.ActionRow(ShadesReadSelect(
            owner_id, guild_id, locale=locale, current=current_choice(scopes, guild_id))))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    container.add_item(ui.TextDisplay(f"**{_tp('memory.label', locale)}**\n"
                                      f"-# {_tp('memory.help', locale)}"))
    if memory_scope is None:
        container.add_item(ui.TextDisplay(f"-# {_tp('failed', locale)}"))
    else:
        container.add_item(ui.ActionRow(ShadesMemoryScopeSelect(
            owner_id, locale=locale, current=memory_scope)))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    container.add_item(ui.TextDisplay(f"**{_tp('erase.label', locale)}**\n"
                                      f"-# {_tp('erase.help', locale)}"))
    container.add_item(ui.ActionRow(ShadesEraseButton(owner_id, "ask", locale=locale)))


def add_erase_confirmation(container: ui.Container, *, owner_id: int, locale: str) -> None:
    from utils.emojis import DELETE, SUPPORT

    container.add_item(ui.TextDisplay(f"### {DELETE} {_tp('erase.confirm_title', locale)}"))
    container.add_item(ui.TextDisplay(_tp("erase.confirm_body", locale)))
    container.add_item(ui.TextDisplay(f"-# {_tp('erase.kept_notice', locale)}"))
    row = ui.ActionRow(ShadesEraseButton(owner_id, "confirm", locale=locale),
                       ShadesEraseButton(owner_id, "cancel", locale=locale))
    container.add_item(row)
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    container.add_item(ui.TextDisplay(f"-# {_tp('erase.scope', locale)}"))
    container.add_item(ui.ActionRow(ui.Button(
        label=_tp("erase.support", locale)[:80], style=discord.ButtonStyle.link,
        url=getattr(config, "SUPPORT_URL", "https://moddy.app/support"),
        emoji=discord.PartialEmoji.from_str(SUPPORT))))


class ErasePromptView(BaseView):
    """What the ``privacy.erase_my_data`` action posts in a channel (P1-08).

    Components V2, persistent through its :class:`ShadesEraseButton`
    (``start``), which only the member who asked can click.
    """

    def __init__(self, owner_id: int = 0, *, locale: str = "en-US"):
        super().__init__(timeout=None)
        from utils.emojis import DELETE

        container = ui.Container()
        container.add_item(ui.TextDisplay(f"### {DELETE} {_tp('erase.confirm_title', locale)}"))
        container.add_item(ui.TextDisplay(_tp("erase.prompt", locale, user=f"<@{owner_id}>")))
        container.add_item(ui.ActionRow(ShadesEraseButton(owner_id, "start", locale=locale)))
        self.add_item(container)


def erase_prompt_view(owner_id: int, locale: str) -> "ErasePromptView":
    return ErasePromptView(owner_id, locale=locale)


DYNAMIC_ITEMS = (ShadesReadSelect, ShadesMemoryScopeSelect, ShadesEraseButton)
