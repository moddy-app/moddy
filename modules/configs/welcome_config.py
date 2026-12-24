"""
Configuration UI for the welcome messages (`/config` -> Welcome).

One screen for the two welcome modules: the messages posted in a channel
(``welcome_channel``) and the ones sent in private (``welcome_dm``). They keep
their own stored config (docs/features/WELCOME_MESSAGES.md, WELCOME_DM.md):
only the screens are shared, through ``ModuleBase.CONFIG_PARENT``.

  Home (both lists) ──► Add ──► one modal: channel, text, colour, image ──► entry
                   └──► "…" of a message ──► edit (the entry: channel, text, image
                                             drawn), send a test, pause, delete

Every action is applied immediately. The welcome image is offered by the
creation modal, and the entry's screen shows the real picture, drawn with the
person who configures it as the newcomer. An uploaded background is stored in
``welcome_images`` *before* the config that references it is saved, and put
back as it was when that save is refused.

Persistence (docs/guides/PERSISTENT_VIEWS.md): every component is a
``DynamicItem`` carrying the kind of message and the entry's id, so any screen
keeps working after a restart. Auth: Manage Server, re-checked on every use.
"""

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from types import ModuleType
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from config import COLORS
from moddy.ui import (
    ColorPicker, OverflowMenu, OverflowMenuActionItem, OverflowMenuActionItemStyle,
    OverflowMenuGroup,
)
from modules import welcome_channel, welcome_dm
from modules.configs._common import (
    ack, check_guild_perms, config_state, crumb, crumb_segment, load_before_modal, merged_state,
    module_manage_button, open_main_config, say, state_accent, state_label,
)
from modules.configs._test_send import TestSendButton, confirmation_view
from modules.module_manager import STATE_PAUSED
from core.tools import welcome_image as wimg
from core.tools.media_errors import MediaError
from utils.emojis import (
    ADD, BACK, DELETE, EDIT, IMAGE, NEXT, PAUSE, PLAY, REQUIRED_FIELDS, SEND, WARNING,
    WAVING_HAND,
)
from utils.i18n import i18n, t

logger = logging.getLogger('moddy.modules.welcome_config')

CHANNEL, DM = "channel", "dm"
_REF = r"[A-Za-z0-9_\-]{1,40}"
_NO_REF = "-"
#: The "no image" choice, next to the styles.
NO_IMAGE = "off"
#: Messages per page of the home: every action of a "…" menu counts towards
#: Discord's 40 components, so the 6 possible messages do not fit on one.
PAGE_SIZE = 3


@dataclass(frozen=True)
class Kind:
    """What differs between the two sorts of welcome message."""

    module: ModuleType
    module_id: str
    max: int


KINDS: Dict[str, Kind] = {
    CHANNEL: Kind(welcome_channel, "welcome_channel", welcome_channel.MAX_WELCOME_MESSAGES),
    DM: Kind(welcome_dm, "welcome_dm", welcome_dm.MAX_WELCOME_DMS),
}


def _tw(key: str, locale: str, **values) -> str:
    return t(f"modules.welcome.{key}", locale=locale, **values)


# --------------------------------------------------------------------------- #
# Reading and saving
# --------------------------------------------------------------------------- #
async def _load_messages(bot, guild_id: int, kind: str) -> List[Dict[str, Any]]:
    saved = await bot.module_manager.get_module_config(guild_id, KINDS[kind].module_id)
    return _messages_of(kind, saved)


def _messages_of(kind: str, saved: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    messages = KINDS[kind].module.normalize_config(saved)['messages']
    return welcome_dm.only_message(messages) if kind == DM else messages


async def _load_entry(bot, guild_id: int, kind: str, ref: str) -> Optional[Dict[str, Any]]:
    return next((m for m in await _load_messages(bot, guild_id, kind) if m['id'] == ref), None)


async def _save_messages(bot, guild_id: int, kind: str, messages: List[Dict[str, Any]],
                         actor_id: Optional[int] = None) -> Tuple[bool, Optional[str]]:
    """Persist a whole message list (revalidates and reloads the module).

    On success, the stored pictures of messages that no longer exist are
    dropped: one choke point, so no screen has to remember it.
    """
    result = await bot.module_manager.save_module_config(
        guild_id, KINDS[kind].module_id,
        KINDS[kind].module.normalize_config({'messages': messages}), actor_id=actor_id)
    if result[0] and kind == CHANNEL:
        try:
            await bot.db.prune_welcome_images(guild_id, [m['id'] for m in messages])
        except Exception as e:  # noqa: BLE001 - housekeeping must never fail a save
            logger.warning(f"Could not prune welcome images of guild {guild_id}: {e}")
    return result


async def _update_entry(interaction: discord.Interaction, kind: str, ref: str,
                        **fields) -> Optional[Tuple[bool, Optional[str]]]:
    """Write ``fields`` onto one entry; ``None`` when it no longer exists."""
    bot, guild_id = interaction.client, interaction.guild_id
    messages = await _load_messages(bot, guild_id, kind)
    target = next((m for m in messages if m['id'] == ref), None)
    if target is None:
        return None
    target.update(fields)
    return await _save_messages(bot, guild_id, kind, messages, interaction.user.id)


async def _server_locale(interaction: discord.Interaction) -> str:
    """The language of the server's own messages, for pre-filled texts. Bounded:
    a modal has to open within Discord's 3 s."""
    from utils.guild_language import guild_locale
    try:
        return await asyncio.wait_for(
            guild_locale(interaction.client, interaction.guild_id), 1.0)
    except Exception:  # noqa: BLE001 - a pre-filled text is worth no failure
        return i18n.get_user_locale(interaction)


# --------------------------------------------------------------------------- #
# Drawing
# --------------------------------------------------------------------------- #
async def _show(interaction: discord.Interaction, view: ui.LayoutView,
                picture: Optional[discord.File] = None) -> None:
    """Replace the panel; leaving the entry's screen drops its picture."""
    await ack(interaction)
    await interaction.edit_original_response(
        view=view, attachments=[picture] if picture else [])


async def _show_home(interaction: discord.Interaction, page: int = 0) -> None:
    await ack(interaction)
    await _show(interaction, await WelcomeConfigView.create(
        interaction.client, interaction.guild_id, i18n.get_user_locale(interaction), page))


async def _page_of(bot, guild_id: int, kind: str, ref: str) -> int:
    """The page of the home that lists this message (the first one if none does)."""
    refs = [(k, m['id']) for k in KINDS for m in await _load_messages(bot, guild_id, k)]
    return refs.index((kind, ref)) // PAGE_SIZE if (kind, ref) in refs else 0


async def _show_entry(interaction: discord.Interaction, kind: str, ref: str) -> None:
    """Draw one entry from what is stored now (the home when it is gone)."""
    await ack(interaction)
    bot = interaction.client
    messages = await _load_messages(bot, interaction.guild_id, kind)
    entry = next((m for m in messages if m['id'] == ref), None)
    if entry is None:
        await _show_home(interaction)
        return
    rendered = None
    guild = bot.get_guild(interaction.guild_id)
    if kind == CHANNEL and guild is not None:
        rendered = await welcome_channel.render_entry_image(bot, entry, interaction.user, guild)
    picture = rendered[0] if rendered else None
    view = WelcomeEntryView(kind, entry, i18n.get_user_locale(interaction),
                            picture=picture.filename if picture else None)
    await _show(interaction, view, picture)


async def _after_update(interaction: discord.Interaction, kind: str, ref: str,
                        result: Optional[Tuple[bool, Optional[str]]], *,
                        listed: bool = False) -> None:
    """Redraw the entry (or the home, when ``listed`` there), and say why when
    the save was refused."""
    if listed:
        await _show_home(interaction, await _page_of(
            interaction.client, interaction.guild_id, kind, ref))
    else:
        await _show_entry(interaction, kind, ref)
    if result is not None and not result[0]:
        await say(interaction, t('modules.config.save.error',
                                 locale=i18n.get_user_locale(interaction), error=result[1] or ''))


def _color_to_hex(value: int) -> str:
    return f"#{value:06X}"


def _preview(entry: Dict[str, Any]) -> str:
    """The start of the message on one line, its markdown neutralised."""
    text = " ".join((entry.get('message') or '').split())
    return discord.utils.escape_markdown(text[:79] + "…" if len(text) > 80 else text)


def _image_state(image: Optional[Dict[str, Any]], locale: str) -> str:
    """One line on what the image modal edits: nothing else shows it."""
    image = welcome_channel.normalize_image(image)
    if image['background_type'] == wimg.BG_IMAGE:
        background = _tw('image.state_image', locale)
    elif image['background_type'] == wimg.BG_AVATAR:
        background = _tw('image.state_avatar', locale)
    else:
        background = _tw('image.state_color', locale,
                         color=_color_to_hex(welcome_channel.image_color(image)))
    text = (_tw('image.state_text', locale, text=image['text'].replace('`', "'"))
            if image['text'] else _tw('image.state_text_default', locale))
    return f"{background} · {text}"


class WelcomeConfigView(BaseView):
    """Home: the channel messages and the private ones, each with its Add button.

    Persistent: yes, through its dynamic items. Auth: Manage Server.
    """

    __persistent__ = True

    def __init__(self, locale: str = "en-US",
                 messages: Optional[Dict[str, List[Dict[str, Any]]]] = None,
                 states: Optional[Dict[str, Optional[str]]] = None, page: int = 0):
        super().__init__()  # timeout=None
        messages, states = messages or {}, states or {}
        known = [states.get(kind) for kind in KINDS]
        state = merged_state(known)

        container = ui.Container(accent_colour=state_accent(state))
        container.add_item(crumb(locale, "welcome_channel"))
        container.add_item(ui.TextDisplay(
            f"### {WAVING_HAND} {_tw('home.title', locale)}\n{_tw('home.description', locale)}"))

        rows = [(kind, entry) for kind, spec in KINDS.items()
                for entry in (messages.get(kind) or [])[:spec.max]]
        pages = max(1, -(-len(rows) // PAGE_SIZE))
        page = min(max(page, 0), pages - 1)
        shown = rows[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
        # The first page always offers both kinds; the next ones only what they list.
        kinds = [kind for kind in KINDS if not page or any(row[0] == kind for row in shown)]
        for kind in kinds:
            spec, entries = KINDS[kind], messages.get(kind) or []
            if kind != kinds[0]:
                container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            head = f"**{_tw(f'home.{kind}.title', locale)}** · {len(entries)}/{spec.max}"
            if states.get(kind) == STATE_PAUSED:
                head += f" · {PAUSE} {state_label(STATE_PAUSED, locale)}"
            hint = _tw(f'home.{kind}.description', locale)
            if entries and not any(row[0] == kind for row in shown):
                first = next(i for i, row in enumerate(rows) if row[0] == kind)
                hint = _tw('home.on_page', locale, page=first // PAGE_SIZE + 1)
            container.add_item(ui.Section(
                ui.TextDisplay(f"{head}\n-# {hint}"),
                accessory=WelcomeButton("add", kind, locale=locale,
                                        disabled=len(entries) >= spec.max)))
            for _, entry in (row for row in shown if row[0] == kind):
                container.add_item(ui.Section(
                    ui.TextDisplay(self._line(kind, entry, locale)),
                    accessory=self._menu(kind, entry, locale)))
        self.add_item(container)

        row = ui.ActionRow(WelcomeButton("back", locale=locale))
        if pages > 1:
            row.add_item(WelcomeButton("page", ref=str(max(page - 1, 0)), icon=BACK,
                                       disabled=page == 0))
            # The page indicator, disabled by design.
            row.add_item(ui.Button(label=f"{page + 1}/{pages}", disabled=True,
                                   custom_id="moddy:welcome:pages"))
            row.add_item(WelcomeButton("page", ref=str(page + 1), icon=NEXT,
                                       disabled=page == pages - 1))
        if state is not None:
            # Two different states: neither is greyed out, one click aligns them.
            mixed = len({s for s in known if s}) > 1
            row.add_item(module_manage_button("welcome_channel", locale,
                                              state="mixed" if mixed else state))
        self.add_item(row)

    @staticmethod
    def _menu(kind: str, entry: Dict[str, Any], locale: str) -> OverflowMenu:
        """What can be done with a message without opening it, deletion apart."""
        toggle = "pause" if entry.get('enabled', True) else "resume"

        def action(name: str) -> WelcomeMenuAction:
            return WelcomeMenuAction(name, kind, entry['id'], locale=locale, listed=True)
        return OverflowMenu(
            OverflowMenuGroup(action("edit"), action("test"), action(toggle)),
            OverflowMenuGroup(action("remove")))

    @staticmethod
    def _line(kind: str, entry: Dict[str, Any], locale: str) -> str:
        parts = [f"<#{entry.get('channel_id')}>"] if kind == CHANNEL else []
        if kind == CHANNEL and welcome_channel.entry_image_enabled(entry):
            parts.append(_tw('home.with_image', locale))
        if not entry.get('enabled', True):
            parts.append(f"{PAUSE} {state_label(STATE_PAUSED, locale)}")
        head = f"> {' · '.join(parts)}\n" if parts else ""
        return f"{head}> -# {_preview(entry)}"

    @classmethod
    async def create(cls, bot, guild_id: int, locale: str, page: int = 0) -> "WelcomeConfigView":
        messages, states = {}, {}
        for kind, spec in KINDS.items():
            saved = await bot.module_manager.get_module_config(guild_id, spec.module_id)
            messages[kind] = _messages_of(kind, saved)
            states[kind] = config_state(saved) if messages[kind] else None
        return cls(locale, messages, states, page)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every use)."""
        bot.add_dynamic_items(
            WelcomeButton, WelcomeMenuAction, WelcomeChannelSelect, WelcomeStyleSelect)


class WelcomeEntryView(BaseView):
    """One welcome message: channel, text, image, test, pause, removal.

    Not registered itself: all its components are dynamic items registered by
    :class:`WelcomeConfigView`, or the shared "Send a test" button.
    """

    def __init__(self, kind: str, entry: Dict[str, Any], locale: str = "en-US", *,
                 picture: Optional[str] = None):
        super().__init__()  # timeout=None
        spec, ref = KINDS[kind], entry['id']
        enabled = entry.get('enabled', True)
        accent = spec.module.entry_accent_color(entry)

        container = ui.Container(
            accent_colour=discord.Colour(accent if enabled else COLORS["neutral"]))
        container.add_item(crumb(locale, spec.module_id, crumb_segment(locale, 'manage')))
        title = _tw(f'entry.{kind}', locale)
        container.add_item(ui.TextDisplay(
            f"### {WAVING_HAND} {title}"))
        if not enabled:
            container.add_item(ui.TextDisplay(f"{WARNING} {_tw('entry.paused', locale)}"))

        if kind == CHANNEL:
            container.add_item(ui.TextDisplay(
                f"**{_tw('entry.channel_title', locale)}**{REQUIRED_FIELDS}"))
            container.add_item(ui.ActionRow(WelcomeChannelSelect(
                ref, selected=entry.get('channel_id'), locale=locale)))

        container.add_item(ui.Section(
            ui.TextDisplay(f"**{_tw('entry.text_title', locale)}**\n"
                           f"-# {_tw('entry.color', locale, color=_color_to_hex(accent))}"),
            accessory=WelcomeButton("text", kind, ref, locale=locale)))
        text = (entry.get('message') or '').strip().replace("```", "'''")
        if text:
            container.add_item(ui.TextDisplay(
                f"```\n{text[:900]}{'…' if len(text) > 900 else ''}\n```"))

        if kind == CHANNEL:
            wanted = welcome_channel.entry_image_enabled(entry)
            head = f"**{_tw('entry.image_title', locale)}**\n"
            container.add_item(ui.Section(
                ui.TextDisplay(f"{head}-# {_image_state(entry.get('image'), locale)}"),
                accessory=WelcomeButton("image", kind, ref, locale=locale)) if wanted else
                ui.TextDisplay(f"{head}-# {_tw('modal.image_description', locale)}"))
            container.add_item(ui.ActionRow(WelcomeStyleSelect(
                ref, selected=_style_of(entry), locale=locale)))
            if picture:
                container.add_item(ui.MediaGallery(
                    discord.MediaGalleryItem(media=f"attachment://{picture}")))
            elif wanted:
                container.add_item(ui.TextDisplay(
                    f"{WARNING} {_tw('entry.image_failed', locale)}"))
        self.add_item(container)

        self.add_item(ui.ActionRow(
            WelcomeButton("home", kind, ref, locale=locale),
            TestSendButton(spec.module_id, ref, locale=locale),
            OverflowMenu(
                OverflowMenuGroup(WelcomeMenuAction(
                    "pause" if enabled else "resume", kind, ref, locale=locale)),
                OverflowMenuGroup(WelcomeMenuAction("remove", kind, ref, locale=locale)))))


class WelcomeRemoveView(BaseView):
    """Asks before deleting a message: its text would be lost.

    Not registered itself, like :class:`WelcomeEntryView`.
    """

    def __init__(self, kind: str, entry: Dict[str, Any], locale: str = "en-US"):
        super().__init__()  # timeout=None
        container = ui.Container(accent_colour=discord.Colour(COLORS["error"]))
        container.add_item(crumb(locale, KINDS[kind].module_id, crumb_segment(locale, 'manage')))
        container.add_item(ui.TextDisplay(
            f"### {DELETE} {_tw('remove.title', locale)}\n{_tw('remove.body', locale)}"))
        container.add_item(ui.TextDisplay(WelcomeConfigView._line(kind, entry, locale)))
        self.add_item(container)
        self.add_item(ui.ActionRow(
            WelcomeButton("keep", kind, entry['id'], locale=locale),
            WelcomeButton("delete", kind, entry['id'], locale=locale)))


# --------------------------------------------------------------------------- #
# Components
# --------------------------------------------------------------------------- #
#: action -> (label key, emoji, style)
_BUTTONS = {
    "add": ("modules.welcome.buttons.add", ADD, discord.ButtonStyle.success),
    "text": ("modules.welcome.buttons.edit", EDIT, discord.ButtonStyle.primary),
    "image": ("modules.welcome.buttons.image", IMAGE, discord.ButtonStyle.primary),
    "delete": ("modules.config.manage.delete.confirm", DELETE, discord.ButtonStyle.danger),
    "keep": ("modules.config.buttons.cancel", BACK, discord.ButtonStyle.secondary),
    "page": (None, BACK, discord.ButtonStyle.secondary),
    "home": ("modules.config.buttons.back", BACK, discord.ButtonStyle.secondary),
    "back": ("modules.config.buttons.back", BACK, discord.ButtonStyle.secondary),
}


class WelcomeButton(
    ui.DynamicItem[ui.Button],
    template=rf"moddy:welcome:(?P<action>add|text|image|delete|keep|page|home|back)"
             rf":(?P<kind>channel|dm):(?P<ref>{_REF})",
):
    """Every button of these screens. Auth: Manage Server, on every click.

    ``ref`` is the message, or the page number for ``page``.
    """

    def __init__(self, action: str, kind: str = CHANNEL, ref: str = _NO_REF, *,
                 locale: str = "en-US", disabled: bool = False, icon: Optional[str] = None):
        key, emoji, style = _BUTTONS[action]
        super().__init__(ui.Button(
            label=t(key, locale=locale) if key else None,
            emoji=discord.PartialEmoji.from_str(icon or emoji),
            style=style, disabled=disabled,
            custom_id=f"moddy:welcome:{action}:{kind}:{ref}"))
        self.action, self.kind, self.ref = action, kind, ref

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["action"], match["kind"], match["ref"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        if self.action == "back":
            await open_main_config(interaction)
        elif self.action == "page":
            await _show_home(interaction, int(self.ref) if self.ref.isdecimal() else 0)
        elif self.action in ("home", "keep"):   # back to the page that lists it
            await ack(interaction)
            await _show_home(interaction, await _page_of(
                interaction.client, interaction.guild_id, self.kind, self.ref))
        elif self.action == "delete":
            await _remove_entry(interaction, self.kind, self.ref)
        elif self.action == "add":
            await self._open(interaction, WelcomeMessageModal(
                i18n.get_user_locale(interaction), self.kind,
                default_message=KINDS[self.kind].module.get_default_message(
                    await _server_locale(interaction)),
                channel_id=getattr(getattr(interaction.guild, 'system_channel', None), 'id', None)))
        else:
            await self._open_editor(interaction)

    async def _open_editor(self, interaction: discord.Interaction) -> None:
        ok, entry = await load_before_modal(interaction, _load_entry(
            interaction.client, interaction.guild_id, self.kind, self.ref))
        if not ok:
            return
        if entry is None:   # removed meanwhile
            await _show_home(interaction)
            return
        locale = i18n.get_user_locale(interaction)
        if self.action == "text":
            modal: BaseModal = WelcomeMessageModal(locale, self.kind, entry)
        else:
            modal = WelcomeImageModal(
                locale, self.ref, entry.get('image'),
                default_text=t('modules.welcome_channel.image.default_text',
                               locale=await _server_locale(interaction)))
        await self._open(interaction, modal)

    @staticmethod
    async def _open(interaction: discord.Interaction, modal: BaseModal) -> None:
        modal.bot = interaction.client
        await interaction.response.send_modal(modal)


class WelcomeMenuAction(
    ui.DynamicItem[OverflowMenuActionItem],
    template=rf"moddy:welcome:(?P<where>menu|list):(?P<action>edit|test|pause|resume|remove)"
             rf":(?P<kind>channel|dm):(?P<ref>{_REF})",
):
    """An action of a message's "…" menu, on its own screen (``menu``) or in the
    home (``list``), where the home is drawn again. Auth: Manage Server, on
    every click."""

    def __init__(self, action: str, kind: str, ref: str, *, locale: str = "en-US",
                 listed: bool = False):
        emoji = {"edit": EDIT, "test": SEND, "pause": PAUSE, "resume": PLAY,
                 "remove": DELETE}[action]
        label = (t('modules.config.test.button', locale=locale) if action == "test"
                 else _tw(f'menu.{action}', locale))
        extra = {"style": OverflowMenuActionItemStyle.danger} if action == "remove" else {}
        super().__init__(OverflowMenuActionItem(
            label=label[:80],
            emoji=discord.PartialEmoji.from_str(emoji),
            custom_id=f"moddy:welcome:{'list' if listed else 'menu'}:{action}:{kind}:{ref}",
            **extra))
        self.action, self.kind, self.ref, self.listed = action, kind, ref, listed

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["action"], match["kind"], match["ref"], listed=match["where"] == "list")

    async def callback(self, interaction: discord.Interaction):
        if self.action == "test":   # the shared button: its check, cooldown and answer
            await TestSendButton(KINDS[self.kind].module_id, self.ref).callback(interaction)
            return
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        if self.action == "edit":
            await _show_entry(interaction, self.kind, self.ref)
        elif self.action == "remove":
            await _ask_removal(interaction, self.kind, self.ref)
        else:
            result = await _update_entry(interaction, self.kind, self.ref,
                                         enabled=self.action == "resume")
            await _after_update(interaction, self.kind, self.ref, result, listed=self.listed)


async def _ask_removal(interaction: discord.Interaction, kind: str, ref: str) -> None:
    messages = await _load_messages(interaction.client, interaction.guild_id, kind)
    entry = next((m for m in messages if m['id'] == ref), None)
    if entry is None:   # removed meanwhile
        await _show_home(interaction)
        return
    await _show(interaction, WelcomeRemoveView(
        kind, entry, i18n.get_user_locale(interaction)))


async def _remove_entry(interaction: discord.Interaction, kind: str, ref: str) -> None:
    await ack(interaction)
    bot, guild_id = interaction.client, interaction.guild_id
    locale = i18n.get_user_locale(interaction)
    page = await _page_of(bot, guild_id, kind, ref)
    messages = await _load_messages(bot, guild_id, kind)
    kept = [m for m in messages if m['id'] != ref]
    ok, error = True, None
    if len(kept) < len(messages):
        ok, error = await _save_messages(bot, guild_id, kind, kept, interaction.user.id)
    await _show_home(interaction, page)
    await say(interaction, _tw('entry.removed', locale) if ok else
              t('modules.config.save.error', locale=locale, error=error or ''))


class WelcomeChannelSelect(
    ui.DynamicItem[ui.ChannelSelect],
    template=rf"moddy:welcome:channel:(?P<ref>{_REF})",
):
    """The channel of one message. Auth: Manage Server, on every use."""

    def __init__(self, ref: str, *, selected: Optional[int] = None, locale: str = "en-US"):
        super().__init__(ui.ChannelSelect(
            placeholder=_tw('entry.channel_placeholder', locale),
            channel_types=welcome_channel.CHANNEL_TYPES, min_values=1, max_values=1,
            default_values=_channel_default(selected),
            custom_id=f"moddy:welcome:channel:{ref}"))
        self.ref = ref

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["ref"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        values = interaction.data.get('values') or []
        result = await _update_entry(interaction, CHANNEL, self.ref,
                                     channel_id=int(values[0])) if values else None
        await _after_update(interaction, CHANNEL, self.ref, result)


def _style_of(entry: Dict[str, Any]) -> str:
    """The value of the style menu: a style, or ``off``."""
    if not welcome_channel.entry_image_enabled(entry):
        return NO_IMAGE
    return welcome_channel.normalize_image(entry['image'])['style']


def _style_choices(option, selected: str, locale: str) -> list:
    """Every style, then "no image", as options of a select or a radio group."""
    return [option(label=_tw(f'style.{value}', locale)[:100], value=value,
                   description=_tw(f'style.{value}_hint', locale)[:100],
                   default=value == selected)
            for value in (*wimg.STYLES, NO_IMAGE)]


class WelcomeStyleSelect(
    ui.DynamicItem[ui.Select],
    template=rf"moddy:welcome:style:(?P<ref>{_REF})",
):
    """The look of the image, or none: applied and drawn again at once.
    Auth: Manage Server, on every use."""

    def __init__(self, ref: str, *, selected: str = wimg.DEFAULT_STYLE, locale: str = "en-US"):
        super().__init__(ui.Select(
            min_values=1, max_values=1, custom_id=f"moddy:welcome:style:{ref}",
            options=_style_choices(discord.SelectOption, selected, locale)))
        self.ref = ref

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["ref"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        value = (interaction.data.get('values') or [NO_IMAGE])[0]
        entry = await _load_entry(interaction.client, interaction.guild_id, CHANNEL, self.ref)
        result = None
        if entry is not None:
            image = dict(entry['image'], enabled=value != NO_IMAGE)
            if value in wimg.STYLES:   # "no image" keeps the settings for later
                image['style'] = value
            result = await _update_entry(interaction, CHANNEL, self.ref, image=image)
        await _after_update(interaction, CHANNEL, self.ref, result)


def _channel_default(channel_id: Optional[int]) -> List[discord.SelectDefaultValue]:
    if not channel_id:
        return []
    return [discord.SelectDefaultValue(
        id=int(channel_id), type=discord.SelectDefaultValueType.channel)]


# --------------------------------------------------------------------------- #
# Modals (V2)
# --------------------------------------------------------------------------- #
class WelcomeMessageModal(BaseModal):
    """Creates a message (``entry`` None), or edits the text and colour of one.

    The creation asks everything at once: channel, text, colour and image (five
    components, the most a modal holds).
    """

    def __init__(self, locale: str, kind: str, entry: Optional[Dict[str, Any]] = None, *,
                 default_message: Optional[str] = None, channel_id: Optional[int] = None):
        super().__init__(title=_tw(f"modal.{'edit' if entry else f'add_{kind}'}", locale),
                         timeout=None)
        module = KINDS[kind].module
        self.locale, self.kind = locale, kind
        self.ref = entry['id'] if entry else None
        self.channel_input: Optional[ui.ChannelSelect] = None
        self.image_input: Optional[ui.RadioGroup] = None

        if entry is None and kind == CHANNEL:
            self.channel_input = ui.ChannelSelect(
                placeholder=_tw('entry.channel_placeholder', locale),
                channel_types=welcome_channel.CHANNEL_TYPES, min_values=1, max_values=1,
                default_values=_channel_default(channel_id), required=True)
            self.add_item(ui.Label(text=_tw('entry.channel_title', locale),
                                   component=self.channel_input))

        self.message_input = ui.TextInput(
            style=discord.TextStyle.paragraph, required=True,
            max_length=module.MAX_MESSAGE_LENGTH,
            default=(entry or {}).get('message') or default_message
            or module.get_default_message(locale))
        self.add_item(ui.Label(text=_tw('modal.message_label', locale),
                               description=_tw('modal.message_description', locale),
                               component=self.message_input))
        # Fetched WITHOUT kwargs so the literal {placeholder} braces survive.
        self.add_item(ui.TextDisplay("\n".join(
            [_tw('modal.placeholders', locale)]
            + [f"`{ph}` — {_tw('modal.ph_' + ph.strip('{}'), locale)}"
               for ph in module.PLACEHOLDERS])))

        color = (entry or {}).get('accent_color')
        self.color_input = ColorPicker(
            custom_id="moddy:welcome:modal:color", required=False,
            default=color if color is not None else module.DEFAULT_ACCENT_COLOR)
        self.add_item(ui.Label(text=_tw('modal.color_label', locale),
                               description=_tw('modal.color_description', locale),
                               component=self.color_input))

        if entry is None and kind == CHANNEL:
            self.image_input = ui.RadioGroup(required=True, options=_style_choices(
                discord.RadioGroupOption, wimg.DEFAULT_STYLE, locale))
            self.add_item(ui.Label(text=_tw('modal.image_label', locale),
                                   description=_tw('modal.image_description', locale),
                                   component=self.image_input))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        message = self.message_input.value.strip()
        color = self.color_input.value.value if self.color_input.value is not None else None
        if self.ref is not None:
            result = await _update_entry(interaction, self.kind, self.ref,
                                         message=message, accent_color=color)
            await _after_update(interaction, self.kind, self.ref, result)
            return
        await _create_entry(
            interaction, self.kind, message, color,
            channel_id=self.channel_input.values[0].id if self.channel_input else None,
            style=(self.image_input.value if self.image_input else None) or NO_IMAGE)


async def _create_entry(interaction: discord.Interaction, kind: str, message: str,
                        color: Optional[int], *, channel_id: Optional[int] = None,
                        style: str = NO_IMAGE) -> None:
    """Save a new message, then open its screen (image drawn, test button)."""
    bot, spec = interaction.client, KINDS[kind]
    locale = i18n.get_user_locale(interaction)
    messages = await _load_messages(bot, interaction.guild_id, kind)
    entry: Dict[str, Any] = {
        'id': spec.module.new_message_id(), 'message': message, 'accent_color': color,
        'enabled': True, 'created_by': interaction.user.id,
        'created_at': datetime.now(timezone.utc).isoformat(),
    }
    if kind == CHANNEL:
        entry['channel_id'] = channel_id
        entry['image'] = dict(
            welcome_channel.default_image_config(), enabled=style != NO_IMAGE,
            style=style if style in wimg.STYLES else wimg.DEFAULT_STYLE,
            background_type=wimg.BG_COLOR,
            background_color=spec.module.entry_accent_color(entry))
    if len(messages) >= spec.max:
        ok, error = False, t(f'modules.{spec.module_id}.errors.too_many', locale=locale,
                             max=spec.max)
    else:
        ok, error = await _save_messages(bot, interaction.guild_id, kind, messages + [entry],
                                         interaction.user.id)
    if not ok:
        # The modal is gone: hand the text back rather than losing it.
        await say(interaction, "\n".join((
            t('modules.config.save.error', locale=locale, error=error or ''),
            f"-# {_tw('modal.text_back', locale)}",
            "```\n" + message.replace("```", "'''") + "\n```")))
        return
    await _show_entry(interaction, kind, entry['id'])
    await interaction.followup.send(
        view=confirmation_view(spec.module_id, entry['id'], locale,
                               _tw('entry.added', locale), accent=color),
        ephemeral=True)


class WelcomeImageModal(BaseModal):
    """Background (colour, avatar colour, picture), its colour, the text, the upload.

    The style, or no image at all, is chosen on the screen itself.
    """

    def __init__(self, locale: str, ref: str, image: Optional[Dict[str, Any]], *,
                 default_text: str):
        super().__init__(title=_tw('image.modal_title', locale), timeout=None)
        self.locale, self.ref, self.default_text = locale, ref, default_text
        current = welcome_channel.normalize_image(image)

        mode = current['background_type']
        if mode == wimg.BG_PRESET:   # a dashboard value: a colour like any other here
            mode = wimg.BG_COLOR
        self.mode_input = ui.RadioGroup(required=True, options=[
            discord.RadioGroupOption(label=_tw(f'image.mode_{value}', locale)[:100], value=value,
                                     description=_tw(f'image.mode_{value}_hint', locale)[:100],
                                     default=value == mode)
            for value in (wimg.BG_COLOR, wimg.BG_AVATAR, wimg.BG_IMAGE)])
        self.add_item(ui.Label(text=_tw('image.mode_label', locale), component=self.mode_input))

        self.color_input = ColorPicker(
            custom_id="moddy:welcome:modal:image_color", required=False,
            default=welcome_channel.image_color(current))
        self.add_item(ui.Label(text=_tw('image.color_label', locale),
                               description=_tw('image.color_description', locale),
                               component=self.color_input))

        self.text_input = ui.TextInput(
            style=discord.TextStyle.short, required=False,
            default=current['text'] or default_text,
            max_length=welcome_channel.MAX_IMAGE_TEXT_LENGTH)
        self.add_item(ui.Label(text=_tw('image.text_label', locale),
                               description=_tw('image.text_description', locale),
                               component=self.text_input))

        self.upload = ui.FileUpload(min_values=0, max_values=1, required=False)
        self.add_item(ui.Label(text=_tw('image.upload_label', locale),
                               description=_tw('image.upload_description', locale),
                               component=self.upload))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        # The untouched default stays "default": it follows the server language.
        text = self.text_input.value.strip()
        await _save_image(
            interaction, self.ref, mode=self.mode_input.value or wimg.BG_COLOR,
            color=self.color_input.value.value if self.color_input.value is not None else None,
            text="" if text == self.default_text else text,
            files=list(self.upload.values or []))


# --------------------------------------------------------------------------- #
# Saving the image
# --------------------------------------------------------------------------- #
async def _read_upload(attachment: discord.Attachment) -> wimg.StoredBackground:
    """Download, validate and normalise an uploaded background (raises MediaError)."""
    content_type = (attachment.content_type or "").split(";")[0].strip().lower()
    if content_type and not content_type.startswith("image/"):
        raise MediaError("not_an_image")
    if attachment.size > wimg.MAX_UPLOAD_BYTES:
        raise MediaError("too_large")
    try:
        raw = await attachment.read()
    except discord.HTTPException as exc:
        raise MediaError("unreadable") from exc
    return await asyncio.to_thread(wimg.prepare_background, raw)


def _upload_error(error: MediaError, locale: str) -> str:
    if error.code == "too_large":
        return _tw('image.errors.file_too_large', locale,
                   max=wimg.MAX_UPLOAD_BYTES // (1024 * 1024))
    if error.code == "too_many_pixels":
        return _tw('image.errors.too_many_pixels', locale, **(dict(error.params) or {"max": 80}))
    code = "not_an_image" if error.code == "not_an_image" else "unreadable"
    return _tw(f'image.errors.{code}', locale)


async def _put_image(bot, guild_id: int, ref: str, row: Dict[str, Any]) -> None:
    await bot.db.put_welcome_image(guild_id, ref, **{key: row[key] for key in (
        'data', 'sha256', 'mime', 'width', 'height', 'created_by')})


async def _save_image(interaction: discord.Interaction, ref: str, *, mode: str,
                      color: Optional[int], text: str,
                      files: List[discord.Attachment]) -> None:
    """Apply the image modal. The interaction is already acknowledged."""
    bot, guild_id = interaction.client, interaction.guild_id
    locale = i18n.get_user_locale(interaction)
    entry = await _load_entry(bot, guild_id, CHANNEL, ref)
    if entry is None:
        await _show_home(interaction)
        return
    current = welcome_channel.normalize_image(entry.get('image'))
    image = dict(current, text=text, enabled=True)

    # A picture was sent: that is the background they want.
    if files and current['background_type'] != wimg.BG_IMAGE:
        mode = wimg.BG_IMAGE

    stored: Optional[wimg.StoredBackground] = None
    if mode in (wimg.BG_COLOR, wimg.BG_AVATAR):
        image.update(background_type=mode, background_image=None,
                     background_color=color if color is not None
                     else welcome_channel.image_color(None))
    else:
        if files:
            try:
                stored = await _read_upload(files[0])
            except MediaError as exc:
                await say(interaction, _upload_error(exc, locale))
                return
            image['background_image'] = stored.sha256
        elif not current['background_image']:
            await say(interaction, _tw('image.errors.upload_required', locale))
            return
        image['background_type'] = wimg.BG_IMAGE

    # The picture goes in first: saving the config checks that it exists.
    previous = None
    if stored is not None:
        previous = await bot.db.get_welcome_image(guild_id, ref)
        await _put_image(bot, guild_id, ref, {
            'data': stored.data, 'sha256': stored.sha256, 'mime': stored.mime,
            'width': stored.width, 'height': stored.height,
            'created_by': interaction.user.id})

    result = await _update_entry(interaction, CHANNEL, ref, image=image)
    saved = bool(result and result[0])
    try:
        if stored is not None and not saved:   # refused: put the old picture back
            if previous:
                await _put_image(bot, guild_id, ref, previous)
            else:
                await bot.db.delete_welcome_image(guild_id, ref)
        elif saved and mode != wimg.BG_IMAGE and current['background_image']:
            await bot.db.delete_welcome_image(guild_id, ref)   # no longer used
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not clean up the welcome image of {ref}: {e}")

    await _after_update(interaction, CHANNEL, ref, result)
