"""
Every Discord surface of the Temporary voice channels module.

A temporary channel has a text chat of its own (Discord's voice channel chat).
The control panel lives there, so **the channel a click comes from is the
channel it is about**: no custom_id carries a channel id, and every callback
resolves the record, the module settings and the clicker's right to act from
``interaction`` alone (``TempVoiceService.resolve``). A stale panel clicked a
month after a restart is exactly as safe as a fresh one.

Persistence models, by surface:

- **The panel** (public, in the channel chat), **the settings card**, **the
  pickers** (invite / kick / block / transfer), **the access list** and **the
  delete confirmation** (ephemeral): static, namespaced custom_ids on plain
  persistent views. The shell declares every control so whatever a server
  enabled keeps answering after a restart.
- **The waiting room request** (public, in the channel chat): the two buttons
  carry the requesting member's id, so they are ``DynamicItem``\\ s.
- **The log card** has no interactive child.

Modals (rename, limit) are one-shot by Discord's design and carry no state.

See docs/features/TEMP_VOICE.md and docs/guides/PERSISTENT_VIEWS.md.
"""

from __future__ import annotations

import functools
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from config import COLORS
from moddy.ui import (
    Collapsible, CollapsibleItem, OverflowMenu, OverflowMenuActionItem,
    OverflowMenuActionItemStyle, OverflowMenuGroup,
)
from services.temp_voice_service import TempVoiceError
from core.tempvoice import rules
from core.tempvoice.config import action_enabled
from utils import emojis as E
from utils.components_v2 import create_error_message
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.temp_voice")

CID = "moddy:tempvoice"
NO_MENTIONS = discord.AllowedMentions.none()
#: A picker accepts a few members at once; the rest is another click.
PICK_MAX = 10
#: Discord shows at most 25 options in a select.
ACCESS_MAX = 25

#: Panel buttons, in the order they appear (``core.tempvoice.config.ACTIONS`` order
#: plus the claim button, which is not a server choice).
BTN_CLAIM = "claim"


# =========================================================================== #
# Helpers
# =========================================================================== #

def _pe(value: str) -> Optional[discord.PartialEmoji]:
    """A button emoji, or ``None`` for an icon that does not exist yet."""
    return discord.PartialEmoji.from_str(value) if value else None


def _title(emoji: str, text: str) -> str:
    return f"### {emoji} {text}" if emoji else f"### {text}"


def _line(emoji: str, text: str) -> str:
    return f"{emoji} {text}" if emoji else text


def _tx(key: str, locale: str, **kw) -> str:
    return t(f"modules.temp_voice.{key}", locale=locale, **kw)


def _safe(fn):
    """Turn a refusal into a card and any other failure into the central
    handler — a ``DynamicItem`` has no live ``BaseView.on_error``."""
    @functools.wraps(fn)
    async def wrapper(self, interaction: discord.Interaction, *args, **kwargs):
        try:
            await fn(self, interaction, *args, **kwargs)
        except TempVoiceError as exc:
            await send_refusal(interaction, exc)
        except Exception as exc:  # noqa: BLE001
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, exc, type(self).__name__)
    return wrapper


async def _ack(interaction: discord.Interaction, *, ephemeral: bool = False) -> None:
    """Answer now (Discord wants it within 3 s). Idempotent.

    Quiet by default (the click will redraw its own message); ``ephemeral``
    shows a private "thinking" placeholder that the follow-up replaces.
    """
    if interaction.response.is_done():
        return
    if ephemeral:
        await interaction.response.defer(ephemeral=True, thinking=True)
    else:
        await interaction.response.defer()


async def send_private(interaction: discord.Interaction, view: ui.LayoutView) -> None:
    """An ephemeral message, whatever state the interaction is in."""
    if interaction.response.is_done():
        await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=NO_MENTIONS)
    else:
        await interaction.response.send_message(view=view, ephemeral=True,
                                                allowed_mentions=NO_MENTIONS)


async def send_refusal(interaction: discord.Interaction, exc: TempVoiceError) -> None:
    locale = i18n.get_user_locale(interaction)
    card = create_error_message(
        _tx("errors.title", locale),
        _tx(f"errors.{exc.key}", locale, **exc.vars))
    try:
        await send_private(interaction, card)
    except discord.HTTPException:
        logger.debug("Could not show a temp voice refusal", exc_info=True)


def _bind(method, *bound):
    """A select / button callback that also receives ``bound`` (which action,
    which feature) — the item itself only ever gets the interaction."""
    async def callback(interaction: discord.Interaction):
        await method(interaction, *bound)
    return callback


def _bot_service(interaction: discord.Interaction):
    service = getattr(interaction.client, "temp_voice", None)
    if service is None or interaction.guild is None:
        raise TempVoiceError("module_off")
    return service


async def _context(interaction: discord.Interaction, action: Optional[str] = None):
    """``(service, guild, record, settings, member)`` for a manager's click."""
    service = _bot_service(interaction)
    record, settings, member = await service.resolve(interaction)
    if action:
        service.require_action(settings, action)
    return service, interaction.guild, record, settings, member


def _result_card(title: str, lines: Sequence[str], *, ok: bool = True,
                 emoji: str = "") -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(
        COLORS["success"] if ok else COLORS["warning"]))
    container.add_item(ui.TextDisplay(_title(emoji, title)))
    if lines:
        container.add_item(ui.TextDisplay("\n".join(lines)))
    view.add_item(container)
    return view


def _add_rows(view: ui.LayoutView, buttons: List[ui.Button], per_row: int = 5) -> None:
    """Attach buttons under the card, five per row — never inside its frame."""
    for start in range(0, len(buttons), per_row):
        row = ui.ActionRow()
        for button in buttons[start:start + per_row]:
            row.add_item(button)
        view.add_item(row)


def _button(custom_id: str, label: str, emoji: str, style: discord.ButtonStyle,
            callback) -> ui.Button:
    button = ui.Button(label=label[:80], style=style, custom_id=custom_id, emoji=_pe(emoji))
    button.callback = callback
    return button


# =========================================================================== #
# 1. The panel
# =========================================================================== #

@dataclass(frozen=True)
class PanelState:
    """What the panel shows, read from Discord and the database."""

    channel_id: int = 0
    name: str = ""
    owner_id: int = 0
    #: The owner's avatar, shown at the top of the panel ("" = none known).
    owner_avatar: str = ""
    owner_present: bool = True
    members: int = 0
    limit: int = 0
    locked: bool = False
    hidden: bool = False
    features: Dict[str, bool] = field(default_factory=dict)
    waiting_channel_id: Optional[int] = None
    allowed: int = 0
    blocked: int = 0
    created_at: Optional[datetime] = None


#: action -> (custom_id suffix, emoji, style). Labels depend on the state.
_PANEL_BUTTONS = {
    "rename": ("rename", E.TEMP_VOICE_RENAME, discord.ButtonStyle.secondary),
    "limit": ("limit", E.TEMP_VOICE_LIMIT, discord.ButtonStyle.secondary),
    "lock": ("lock", E.TEMP_VOICE_LOCK, discord.ButtonStyle.secondary),
    "hide": ("hide", E.TEMP_VOICE_HIDE, discord.ButtonStyle.secondary),
    "settings": ("settings", E.TEMP_VOICE_SETTINGS, discord.ButtonStyle.secondary),
    "invite": ("invite", E.TEMP_VOICE_INVITE, discord.ButtonStyle.secondary),
    "kick": ("kick", E.TEMP_VOICE_KICK, discord.ButtonStyle.secondary),
    "block": ("block", E.TEMP_VOICE_BLOCK, discord.ButtonStyle.secondary),
    "access": ("access", E.TEMP_VOICE_ACCESS, discord.ButtonStyle.secondary),
    "transfer": ("transfer", E.TEMP_VOICE_TRANSFER, discord.ButtonStyle.secondary),
    "waiting_room": ("waiting", E.TEMP_VOICE_WAITING, discord.ButtonStyle.secondary),
    "delete": ("delete", E.TEMP_VOICE_DELETE, discord.ButtonStyle.danger),
}

#: action -> icon. `/config` shows the same ones in its list of panel actions.
ACTION_ICONS = {action: icon for action, (_, icon, _) in _PANEL_BUTTONS.items()}


#: Every control but "Take over" lives in a "…" menu (8 actions at most each, so two menus), each
#: one behind a labelled line of the panel. Sub-groups are separated in the menu;
#: the destructive action comes last, in the danger style.
_MENUS = (
    ("panel.group_channel", "panel.menu_channel_hint",
     (("rename", "limit", "lock", "hide", "settings", "waiting_room"), ("delete",))),
    ("panel.group_people", "panel.menu_people_hint",
     (("invite", "kick", "block", "access", "transfer"),)),
)


def _panel_text(state: PanelState, settings: Dict[str, Any], locale: str) -> List[str]:
    """``[title, owner line, status block]``. Each status icon shows the state it
    is next to (closed / open lock, eye / struck eye), not a fixed picture."""
    title = _title(E.TEMP_VOICE, state.name or _tx("panel.default_title", locale))
    owner = f"**{_tx('panel.owner', locale)}** {_mention(state.owner_id)}"
    limit = (f"`{state.members}` / `{state.limit}`" if state.limit
             else f"`{state.members}` · {_tx('panel.unlimited', locale)}")
    body = [
        _line(E.TEMP_VOICE_MEMBERS, f"**{_tx('panel.members', locale)}** {limit}"),
        _line(E.TEMP_VOICE_LOCK if state.locked else E.TEMP_VOICE_UNLOCK,
              f"**{_tx('panel.access', locale)}** "
              f"{_tx('panel.locked' if state.locked else 'panel.open', locale)}"),
        _line(E.TEMP_VOICE_HIDE if state.hidden else E.TEMP_VOICE_SHOW,
              f"**{_tx('panel.visibility', locale)}** "
              f"{_tx('panel.hidden' if state.hidden else 'panel.visible', locale)}"),
    ]
    if settings.get("waiting_room", "off") != "off":
        body.append(_line(
            E.TEMP_VOICE_WAITING,
            f"**{_tx('panel.waiting_room', locale)}** "
            f"{_tx('panel.waiting_on' if state.waiting_channel_id else 'panel.waiting_off', locale)}"))
    return [title, owner, "\n".join(body)]


def _details_text(state: PanelState, locale: str) -> str:
    """What the "Details" fold shows: allowed features, access counts, age."""
    labels = {"camera": "settings.camera", "activities": "settings.activities",
              "soundboard": "settings.soundboard"}
    lines = []
    for name, key in labels.items():
        if name in state.features:
            lines.append(f"**{_tx(key, locale)}** · "
                         f"{_tx('panel.on' if state.features[name] else 'panel.off', locale)}")
    lines.append(_tx("panel.access_counts", locale, allowed=state.allowed, blocked=state.blocked))
    if state.created_at:
        lines.append(f"-# {_tx('panel.created', locale, when=f'<t:{int(state.created_at.timestamp())}:R>')}")
    return "\n".join(lines)


def _mention(user_id: int) -> str:
    return f"<@{user_id}>" if user_id else "—"


class TempVoicePanelView(BaseView):
    """The control panel posted in a temporary channel's chat.

    Persistent: yes. Auth: derived from the channel on every click — see
    ``TempVoiceService.resolve``. Every button refuses politely when the
    clicker may not use it; the panel is readable by everyone who can see the
    channel, which is how a member learns who owns it and whether it is locked.
    """

    __persistent__ = True

    def __init__(self, state: Optional[PanelState] = None,
                 settings: Optional[Dict[str, Any]] = None, locale: str = "en-US"):
        super().__init__()  # timeout=None
        self.state = state
        self.settings = settings or {}
        self.locale = locale
        self._build()

    def _shown(self, action: str) -> bool:
        if self.state is None:
            return True   # the persistent shell declares every id
        if action == "claim":
            return (not self.state.owner_present
                    and self.settings.get("owner_left") == "claim")
        if not action_enabled(self.settings, action):
            return False
        if action == "waiting_room":
            return self.settings.get("waiting_room", "off") != "off"
        return True

    def _label(self, action: str) -> str:
        state = self.state
        if action == "lock":
            key = "unlock" if state and state.locked else "lock"
        elif action == "hide":
            key = "show" if state and state.hidden else "hide"
        elif action == "waiting_room":
            key = "waiting_close" if state and state.waiting_channel_id else "waiting_open"
        else:
            key = action
        return _tx(f"buttons.{key}", self.locale)

    def _description(self, action: str) -> str:
        state = self.state
        if action == "lock":
            key = "unlock" if state and state.locked else "lock"
        elif action == "hide":
            key = "show" if state and state.hidden else "hide"
        else:
            key = action
        return _tx(f"menu.{key}", self.locale)[:100]

    def _icon(self, action: str) -> str:
        state = self.state
        if action == "lock" and state and state.locked:
            return E.TEMP_VOICE_UNLOCK
        if action == "hide" and state and state.hidden:
            return E.TEMP_VOICE_SHOW
        return _PANEL_BUTTONS[action][1]

    def _menu(self, subgroups) -> Optional[OverflowMenu]:
        """One "…" menu: ``subgroups`` is a tuple of action tuples, destructive last."""
        groups = []
        for actions in subgroups:
            items = []
            for action in actions:
                if not self._shown(action):
                    continue
                suffix, _, _ = _PANEL_BUTTONS[action]
                item = OverflowMenuActionItem(
                    label=self._label(action)[:80], custom_id=f"{CID}:panel:{suffix}",
                    description=self._description(action), emoji=_pe(self._icon(action)),
                    style=(OverflowMenuActionItemStyle.danger if action == "delete"
                           else OverflowMenuActionItemStyle.default))
                item.callback = getattr(self, f"on_{action}")
                items.append(item)
            if items:
                groups.append(OverflowMenuGroup(*items))
        return OverflowMenu(*groups) if groups else None

    def _build(self) -> None:
        self.clear_items()
        state = self.state or PanelState()
        container = ui.Container()   # no accent bar: the panel stays neutral
        texts = [ui.TextDisplay(text) for text in _panel_text(state, self.settings, self.locale)]
        if state.owner_avatar:
            container.add_item(ui.Section(*texts, accessory=ui.Thumbnail(state.owner_avatar)))
        else:
            for text in texts:
                container.add_item(text)

        # Whoever may take the channel over is not its owner: they get a button
        # they can see, not an entry of the owner's menus.
        if self._shown("claim"):
            claim = _button(f"{CID}:panel:{BTN_CLAIM}", self._label("claim"), E.TEMP_VOICE_CLAIM,
                            discord.ButtonStyle.primary, self.on_claim)
            container.add_item(ui.Section(
                ui.TextDisplay(_tx("panel.owner_away_claim", self.locale)), accessory=claim))

        # No Separator next to the Collapsible: Discord draws its own line.
        container.add_item(Collapsible(CollapsibleItem(
            ui.TextDisplay(_details_text(state, self.locale)),
            label=_tx("panel.details", self.locale))))

        for title_key, hint_key, subgroups in _MENUS:
            menu = self._menu(subgroups)
            if menu is not None:
                container.add_item(ui.Section(
                    ui.TextDisplay(f"**{_tx(title_key, self.locale)}**\n"
                                   f"-# {_tx(hint_key, self.locale)}"),
                    accessory=menu))

        container.add_item(ui.TextDisplay(f"-# {_tx('panel.hint', self.locale)}"))
        self.add_item(container)

    # -- modals first: no database lookup may come before send_modal ---------- #

    async def on_rename(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        current = getattr(interaction.channel, "name", "") or ""
        await interaction.response.send_modal(TempVoiceRenameModal(locale, current))

    async def on_limit(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        current = getattr(interaction.channel, "user_limit", 0) or 0
        await interaction.response.send_modal(TempVoiceLimitModal(locale, current))

    # -- toggles (quiet acknowledgement: the panel redraws itself) ------------- #

    @_safe
    async def on_lock(self, interaction: discord.Interaction):
        await _ack(interaction)
        service, guild, record, settings, member = await _context(interaction, "lock")
        await service.set_locked(guild, record, not record["locked"],
                                 actor_id=member.id, settings=settings)

    @_safe
    async def on_hide(self, interaction: discord.Interaction):
        await _ack(interaction)
        service, guild, record, settings, member = await _context(interaction, "hide")
        await service.set_hidden(guild, record, not record["hidden"],
                                 actor_id=member.id, settings=settings)

    @_safe
    async def on_waiting_room(self, interaction: discord.Interaction):
        await _ack(interaction)
        service, guild, record, settings, member = await _context(interaction, "waiting_room")
        if record["waiting_channel_id"]:
            await service.close_waiting_room(guild, record, actor_id=member.id, settings=settings)
        else:
            await service.open_waiting_room(guild, record, actor_id=member.id, settings=settings)

    @_safe
    async def on_claim(self, interaction: discord.Interaction):
        await _ack(interaction)
        service = _bot_service(interaction)
        record = await service.db.tv_get_channel(interaction.channel_id)
        if record is None:
            raise TempVoiceError("not_temp_channel")
        settings = await service.settings(record["guild_id"])
        if settings is None:
            raise TempVoiceError("module_off")
        if not hasattr(interaction.user, "guild_permissions"):
            raise TempVoiceError("not_temp_channel")
        await service.claim(interaction.guild, record, interaction.user, settings=settings)

    # -- private follow-ups ---------------------------------------------------- #

    @_safe
    async def on_settings(self, interaction: discord.Interaction):
        await _ack(interaction, ephemeral=True)
        service, guild, record, settings, member = await _context(interaction, "settings")
        channel = guild.get_channel(record["channel_id"])
        if channel is None:
            raise TempVoiceError("channel_gone")
        state = await service.panel_state(guild, record, channel)
        await interaction.followup.send(
            view=TempVoiceSettingsView(state.features, i18n.get_user_locale(interaction)),
            ephemeral=True)

    @_safe
    async def on_invite(self, interaction: discord.Interaction):
        await self._pick(interaction, "invite")

    @_safe
    async def on_kick(self, interaction: discord.Interaction):
        await self._pick(interaction, "kick")

    @_safe
    async def on_block(self, interaction: discord.Interaction):
        await self._pick(interaction, "block")

    @_safe
    async def on_transfer(self, interaction: discord.Interaction):
        await self._pick(interaction, "transfer")

    async def _pick(self, interaction: discord.Interaction, action: str) -> None:
        await _ack(interaction, ephemeral=True)
        await _context(interaction, action)
        await interaction.followup.send(
            view=TempVoicePickView(action, i18n.get_user_locale(interaction)), ephemeral=True)

    @_safe
    async def on_access(self, interaction: discord.Interaction):
        await _ack(interaction, ephemeral=True)
        service, guild, record, settings, member = await _context(interaction, "access")
        view = await build_access_view(service, guild, record, i18n.get_user_locale(interaction))
        await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=NO_MENTIONS)

    @_safe
    async def on_delete(self, interaction: discord.Interaction):
        await _ack(interaction, ephemeral=True)
        await _context(interaction, "delete")
        await interaction.followup.send(
            view=TempVoiceDeleteView(i18n.get_user_locale(interaction)), ephemeral=True)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: resolved from the temporary channel on every click."""
        bot.add_view(cls())


def build_panel(state: PanelState, settings: Dict[str, Any], locale: str) -> TempVoicePanelView:
    return TempVoicePanelView(state, settings, locale)


# =========================================================================== #
# 2. Modals
# =========================================================================== #

class TempVoiceRenameModal(BaseModal):
    """New name for the channel."""

    def __init__(self, locale: str, current: str = ""):
        super().__init__(title=_tx("modals.rename.title", locale)[:45], timeout=None)
        self.name_input = ui.TextInput(
            style=discord.TextStyle.short, default=current[:100] or None,
            max_length=100, required=True)
        self.add_item(ui.Label(
            text=_tx("modals.rename.label", locale)[:45],
            description=_tx("modals.rename.hint", locale)[:100],
            component=self.name_input))

    async def on_submit(self, interaction: discord.Interaction):
        try:
            await _ack(interaction)
            service, guild, record, settings, member = await _context(interaction, "rename")
            await service.rename(guild, record, self.name_input.value or "",
                                 actor_id=member.id, settings=settings)
        except TempVoiceError as exc:
            await send_refusal(interaction, exc)


class TempVoiceLimitModal(BaseModal):
    """User limit: a number, or empty / 0 for no limit."""

    def __init__(self, locale: str, current: int = 0):
        super().__init__(title=_tx("modals.limit.title", locale)[:45], timeout=None)
        self.limit_input = ui.TextInput(
            style=discord.TextStyle.short, default=str(current) if current else None,
            max_length=3, required=False, placeholder="0")
        self.add_item(ui.Label(
            text=_tx("modals.limit.label", locale)[:45],
            description=_tx("modals.limit.hint", locale)[:100],
            component=self.limit_input))

    async def on_submit(self, interaction: discord.Interaction):
        try:
            await _ack(interaction)
            service, guild, record, settings, member = await _context(interaction, "limit")
            maximum = int(settings.get("max_limit", 99))
            try:
                limit = rules.parse_limit(self.limit_input.value or "", maximum)
            except ValueError as exc:
                raise TempVoiceError(f"limit_{exc}", max=maximum)
            await service.set_limit(guild, record, limit, actor_id=member.id, settings=settings)
        except TempVoiceError as exc:
            await send_refusal(interaction, exc)


# =========================================================================== #
# 3. Member pickers (invite / kick / block / transfer)
# =========================================================================== #

_PICK_ACTIONS = ("invite", "kick", "block", "transfer")


class TempVoicePickView(BaseView):
    """Ephemeral: choose the member(s) an action is about.

    Persistent: yes — one user select per action, the action in the custom_id.
    Auth: the clicker is re-checked as a manager of the channel the message
    was opened from; the selected ids come from the interaction itself.
    """

    __persistent__ = True

    def __init__(self, action: Optional[str] = None, locale: str = "en-US"):
        super().__init__()  # timeout=None
        self.locale = locale
        actions = (action,) if action else _PICK_ACTIONS
        if action:
            container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
            container.add_item(ui.TextDisplay(
                _title(_PANEL_BUTTONS[action][1], _tx(f"pick.{action}.title", locale))))
            container.add_item(ui.TextDisplay(_tx(f"pick.{action}.hint", locale)))
            self.add_item(container)
        for name in actions:
            select = ui.UserSelect(
                custom_id=f"{CID}:pick:{name}",
                placeholder=_tx(f"pick.{name}.placeholder", locale)[:150],
                min_values=1, max_values=1 if name == "transfer" else PICK_MAX)
            select.callback = _bind(self._on_pick, name)
            self.add_item(ui.ActionRow(select))

    @_safe
    async def _on_pick(self, interaction: discord.Interaction, action: str):
        await _ack(interaction)
        locale = i18n.get_user_locale(interaction)
        service, guild, record, settings, member = await _context(interaction, action)
        ids = [int(v) for v in (interaction.data or {}).get("values", [])][:PICK_MAX]
        if not ids:
            return
        lines, failures = [], 0
        for user_id in ids:
            try:
                if action == "invite":
                    how = await service.invite(guild, record, user_id,
                                               actor_id=member.id, settings=settings)
                    note = _tx(f"pick.invite.how_{how}", locale)
                    lines.append(f"{E.DONE} <@{user_id}> — {note}" if E.DONE else f"<@{user_id}> — {note}")
                    continue
                if action == "kick":
                    await service.kick(guild, record, user_id, actor_id=member.id, settings=settings)
                elif action == "block":
                    await service.block(guild, record, user_id, actor_id=member.id, settings=settings)
                else:
                    await service.transfer(guild, record, user_id, actor_id=member.id,
                                           settings=settings)
                lines.append(f"{E.DONE} <@{user_id}>" if E.DONE else f"<@{user_id}>")
            except TempVoiceError as exc:
                failures += 1
                reason = _tx(f"errors.{exc.key}", locale, **exc.vars)
                lines.append(f"{E.UNDONE} <@{user_id}> — {reason}")
        card = _result_card(_tx(f"pick.{action}.done", locale), lines,
                            ok=failures < len(ids), emoji=_PANEL_BUTTONS[action][1])
        await interaction.edit_original_response(view=card, allowed_mentions=NO_MENTIONS)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())


# =========================================================================== #
# 4. Access list (invited / blocked)
# =========================================================================== #

class TempVoiceAccessView(BaseView):
    """Ephemeral: who is invited, who is blocked, and a select to undo one.

    Persistent: yes (one static select). The entry to undo comes from the
    interaction's own values; the clicker is re-checked as a manager.
    """

    __persistent__ = True

    def __init__(self, entries: Optional[List[Dict[str, Any]]] = None, locale: str = "en-US",
                 lines: Optional[List[str]] = None):
        super().__init__()  # timeout=None
        self.locale = locale
        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
        container.add_item(ui.TextDisplay(_title(E.TEMP_VOICE_ACCESS, _tx("access.title", locale))))
        container.add_item(ui.TextDisplay(
            "\n".join(lines) if lines else _tx("access.empty", locale)))
        self.add_item(container)

        options = []
        for entry in (entries or [])[:ACCESS_MAX]:
            kind = entry["kind"]
            options.append(discord.SelectOption(
                label=str(entry["label"])[:100],
                value=f"{kind}:{entry['user_id']}",
                description=_tx(f"access.kind_{kind}", locale)[:100]))
        if entries is None:
            # The persistent shell: a select needs an option to be valid.
            options = [discord.SelectOption(label="—", value="allow:0")]
        if options:
            select = ui.Select(
                custom_id=f"{CID}:access:revoke", options=options,
                placeholder=_tx("access.placeholder", locale)[:150], min_values=1, max_values=1)
            select.callback = self._on_revoke
            self.add_item(ui.ActionRow(select))

    @_safe
    async def _on_revoke(self, interaction: discord.Interaction):
        await _ack(interaction)
        locale = i18n.get_user_locale(interaction)
        service, guild, record, settings, member = await _context(interaction, "access")
        value = ((interaction.data or {}).get("values") or [""])[0]
        kind, _, raw_id = value.partition(":")
        if kind not in ("allow", "deny") or not raw_id.isdigit():
            raise TempVoiceError("unknown_setting")
        await service.remove_access(guild, record, int(raw_id), kind,
                                    actor_id=member.id, settings=settings)
        view = await build_access_view(service, guild, record, locale)
        await interaction.edit_original_response(view=view, allowed_mentions=NO_MENTIONS)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())


async def build_access_view(service, guild, record, locale: str) -> TempVoiceAccessView:
    """The access list as it is right now (people who left are still listed:
    an invitation outlives a visit)."""
    rows = [a for a in await service.db.tv_list_access(record["channel_id"])
            if a["kind"] in ("allow", "deny")]
    entries, allowed, blocked = [], [], []
    for row in rows:
        member = guild.get_member(row["user_id"])
        label = member.display_name if member else str(row["user_id"])
        entries.append({"kind": row["kind"], "user_id": row["user_id"], "label": label})
        (allowed if row["kind"] == "allow" else blocked).append(f"<@{row['user_id']}>")
    lines = []
    if allowed:
        lines.append(f"**{_tx('access.allowed', locale)}** ({len(allowed)})\n" + " ".join(allowed[:40]))
    if blocked:
        lines.append(f"**{_tx('access.blocked', locale)}** ({len(blocked)})\n" + " ".join(blocked[:40]))
    return TempVoiceAccessView(entries, locale, lines)


# =========================================================================== #
# 5. Camera / activities / soundboard
# =========================================================================== #

_FEATURE_ORDER = tuple(rules.FEATURES)


class TempVoiceSettingsView(BaseView):
    """Ephemeral: allow or forbid camera, activities and soundboard.

    Persistent: yes (three static buttons). The new state is derived from the
    channel on every click, never from the message.
    """

    __persistent__ = True

    def __init__(self, features: Optional[Dict[str, bool]] = None, locale: str = "en-US"):
        super().__init__()  # timeout=None
        self.locale = locale
        shown = features if features is not None else {name: True for name in _FEATURE_ORDER}
        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
        container.add_item(ui.TextDisplay(_title(E.TEMP_VOICE_SETTINGS, _tx("settings.title", locale))))
        container.add_item(ui.TextDisplay(_tx("settings.hint", locale)))
        self.add_item(container)
        buttons = []
        for name in _FEATURE_ORDER:
            on = shown.get(name, True)
            buttons.append(_button(
                f"{CID}:feature:{name}", _tx(f"settings.{name}", locale),
                E.TOGGLE_ON if on else E.TOGGLE_OFF,
                discord.ButtonStyle.success if on else discord.ButtonStyle.secondary,
                _bind(self._on_toggle, name)))
        _add_rows(self, buttons)

    @_safe
    async def _on_toggle(self, interaction: discord.Interaction, feature: str):
        await _ack(interaction)
        locale = i18n.get_user_locale(interaction)
        service, guild, record, settings, member = await _context(interaction, "settings")
        channel = guild.get_channel(record["channel_id"])
        if channel is None:
            raise TempVoiceError("channel_gone")
        current = (await service.panel_state(guild, record, channel)).features
        await service.set_feature(guild, record, feature, not current.get(feature, True),
                                  actor_id=member.id, settings=settings)
        current = (await service.panel_state(guild, record, channel)).features
        await interaction.edit_original_response(view=TempVoiceSettingsView(current, locale))

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())


# =========================================================================== #
# 6. Delete confirmation
# =========================================================================== #

class TempVoiceDeleteView(BaseView):
    """Ephemeral: "delete this channel for everyone?"

    Persistent: yes (two static buttons). Deleting destroys the channel and
    disconnects whoever is in it, so the clicker is re-checked on confirm.
    """

    __persistent__ = True

    def __init__(self, locale: str = "en-US"):
        super().__init__()  # timeout=None
        self.locale = locale
        container = ui.Container(accent_colour=discord.Colour(COLORS["error"]))
        container.add_item(ui.TextDisplay(_title(E.TEMP_VOICE_DELETE, _tx("delete.title", locale))))
        container.add_item(ui.TextDisplay(_tx("delete.body", locale)))
        self.add_item(container)
        _add_rows(self, [
            _button(f"{CID}:delete:confirm", _tx("delete.confirm", locale), E.TEMP_VOICE_DELETE,
                    discord.ButtonStyle.danger, self._on_confirm),
            _button(f"{CID}:delete:cancel", _tx("delete.cancel", locale), "",
                    discord.ButtonStyle.secondary, self._on_cancel),
        ])

    @_safe
    async def _on_confirm(self, interaction: discord.Interaction):
        await _ack(interaction)
        locale = i18n.get_user_locale(interaction)
        service, guild, record, settings, member = await _context(interaction, "delete")
        await service.delete_channel(guild, record, actor_id=member.id)
        try:
            await interaction.edit_original_response(
                view=_result_card(_tx("delete.done", locale), [], emoji=E.TEMP_VOICE_DELETE))
        except discord.HTTPException:
            pass

    @_safe
    async def _on_cancel(self, interaction: discord.Interaction):
        await _ack(interaction)
        locale = i18n.get_user_locale(interaction)
        await interaction.edit_original_response(
            view=_result_card(_tx("delete.cancelled", locale), [], ok=True))

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())


# =========================================================================== #
# 7. Waiting room request
# =========================================================================== #

class TempVoiceDecisionButton(
    ui.DynamicItem[ui.Button],
    template=rf"{CID}:waiting:(?P<verdict>accept|deny):(?P<user_id>\d+)",
):
    """Accept or turn away one member standing in the waiting room.

    Auth: the clicker is re-checked as a manager of the channel the card sits
    in, on every click — the card is public, the decision is not.
    """

    def __init__(self, verdict: str, user_id: int, locale: str = "en-US"):
        accept = verdict == "accept"
        super().__init__(ui.Button(
            label=_tx(f"request.{'accept' if accept else 'deny'}", locale)[:80],
            style=discord.ButtonStyle.success if accept else discord.ButtonStyle.danger,
            emoji=_pe(E.TEMP_VOICE_ACCEPT if accept else E.TEMP_VOICE_DENY),
            custom_id=f"{CID}:waiting:{verdict}:{user_id}"))
        self.verdict = verdict
        self.user_id = user_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: re.Match):
        return cls(match["verdict"], int(match["user_id"]))

    @_safe
    async def callback(self, interaction: discord.Interaction):
        await _ack(interaction)
        service, guild, record, settings, member = await _context(interaction)
        try:
            await service.decide_request(guild, record, self.user_id, self.verdict == "accept",
                                         actor_id=member.id, settings=settings)
        finally:
            # Answered or stale, the card has nothing left to ask.
            try:
                await interaction.delete_original_response()
            except discord.HTTPException:
                pass


class TempVoicePersistence(BaseView):
    """Marker view: registers the waiting room's dynamic item at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(TempVoiceDecisionButton)


def build_request_card(member: discord.Member, owner_id: int, locale: str) -> ui.LayoutView:
    """The card a waiting member triggers in the channel's chat.

    ``<@user> asks to join``, the requester's avatar on the right, and the two
    decision buttons under the frame (never inside it, like every Moddy card).
    """
    view = BaseView()
    container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
    container.add_item(ui.TextDisplay(_title(E.TEMP_VOICE_WAITING, _tx("request.title", locale))))
    text = ui.TextDisplay(_tx("request.body", locale, user=member.mention))
    avatar = getattr(getattr(member, "display_avatar", None), "url", "")
    if avatar:
        container.add_item(ui.Section(text, accessory=ui.Thumbnail(avatar)))
    else:
        container.add_item(text)
    container.add_item(ui.TextDisplay(f"-# {_tx('request.hint', locale, owner=_mention(owner_id))}"))
    view.add_item(container)
    row = ui.ActionRow()
    row.add_item(TempVoiceDecisionButton("accept", member.id, locale))
    row.add_item(TempVoiceDecisionButton("deny", member.id, locale))
    view.add_item(row)
    return view


# =========================================================================== #
# 8. Log card
# =========================================================================== #

#: action -> (server-log icon name, accent colour)
_LOG_STYLE = {
    "created": ("createchannel", COLORS["success"]),
    "deleted": ("deletechannel", COLORS["error"]),
    "emptied": ("deletechannel", COLORS["neutral"]),
    "renamed": ("updatechannel", COLORS["primary"]),
    "limit": ("updatechannel", COLORS["primary"]),
    "locked": ("locked", COLORS["warning"]),
    "unlocked": ("updatechannel", COLORS["primary"]),
    "hidden": ("updatechannel", COLORS["primary"]),
    "shown": ("updatechannel", COLORS["primary"]),
    "feature": ("updatechannel", COLORS["primary"]),
    "waiting_open": ("createchannel", COLORS["primary"]),
    "waiting_close": ("deletechannel", COLORS["neutral"]),
    "invited": ("addmember", COLORS["success"]),
    "access_removed": ("removemember", COLORS["neutral"]),
    "kicked": ("kick", COLORS["warning"]),
    "blocked": ("ban", COLORS["error"]),
    "unblocked": ("addmember", COLORS["primary"]),
    "transferred": ("owner", COLORS["primary"]),
    "claimed": ("owner", COLORS["primary"]),
    "waiting_accepted": ("accept", COLORS["success"]),
    "waiting_denied": ("deny", COLORS["warning"]),
}


def build_log_card(guild: discord.Guild, action: str, *, channel_id: Optional[int],
                   actor_id: Optional[int], target_id: Optional[int],
                   details: Dict[str, Any], locale: str) -> ui.LayoutView:
    """One line of the activity log, as a card for the server's logs channel."""
    icon_name, accent = _LOG_STYLE.get(action, ("updatechannel", COLORS["primary"]))
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(accent))
    container.add_item(ui.TextDisplay(_title(E.log_emoji(icon_name), _tx(f"logs.actions.{action}", locale))))

    lines = []
    name = details.get("name")
    gone = action in ("deleted", "emptied")
    if channel_id and not gone:
        lines.append(f"**{_tx('logs.channel', locale)}** <#{channel_id}>"
                     + (f" (`{name}`)" if name else ""))
    elif name:
        lines.append(f"**{_tx('logs.channel', locale)}** `{name}`")
    if actor_id:
        lines.append(f"**{_tx('logs.by', locale)}** <@{actor_id}>")
    if target_id:
        lines.append(f"**{_tx('logs.member', locale)}** <@{target_id}>")
    if action == "renamed":
        lines.append(f"`{details.get('from', '?')}` → `{details.get('to', '?')}`")
    elif action == "limit":
        lines.append(_tx("logs.limit_change", locale, old=details.get("from", 0) or "∞",
                         new=details.get("to", 0) or "∞"))
    elif action == "feature":
        state = _tx("logs.on" if details.get("enabled") else "logs.off", locale)
        feature = _tx("settings." + str(details.get("feature", "camera")), locale)
        lines.append(f"**{feature}** {state}")
    elif action in ("emptied", "deleted") and details.get("how") in ("emptied", "manual"):
        lines.append("-# " + _tx("logs.how_" + details["how"], locale))
    container.add_item(ui.TextDisplay("\n".join(lines) if lines else "—"))
    if channel_id:
        container.add_item(ui.TextDisplay(f"-# ID `{channel_id}`"))
    view.add_item(container)
    return view
