"""
Saved messages: the "Save Message" context menu and ``/library``.

Three screens share the ``/library`` message: the list (each message with its own
*Open* button, search included), one message, and the confirmation of a deletion.
"""

import base64
import io
import json
import logging
import re
from typing import Any, Dict, List, Optional

import discord
from discord import app_commands, ui
from discord.ext import commands

from cogs.error_handler import BaseModal, BaseView
from config import COLORS
from moddy.ui import (
    Collapsible, CollapsibleItem, OverflowMenu, OverflowMenuActionItem, OverflowMenuActionItemStyle,
    OverflowMenuGroup,
)
from utils import emojis
from utils.components_v2 import one_line, picture_url, text_with_picture
from utils.errors import NotFound, NotYours, Unavailable
from utils.i18n import i18n, t
from utils.incognito import resolve_default_incognito
from moddy.app_commands import surfaces

HELP_CATEGORY = "personal"

logger = logging.getLogger('moddy.saved_messages')

PAGE_SIZE = 5
MAX_SAVED = 500
#: The search travels in the buttons (custom_id: 100 characters), so it survives a restart.
MAX_QUERY_BYTES = 27
#: A message holds 4000 characters of text, the note and the rest included.
MAX_CONTENT = 2500
_P = "commands.saved_messages"
NO_MENTIONS = discord.AllowedMentions.none()

# --------------------------------------------------------------------------- #
# custom_id templates
#
#   moddy:svm:manage:<action>:<owner_id>:<page>[:<search>]               (list)
#   moddy:svm:manage:<action>:<owner_id>:<saved_id>:<page>[:<search>]    (one message)
#   moddy:svm:menu:<action>:<owner_id>:<saved_id>:<page>[:<search>]      (its "..." menu)
#
# `page` is the page to show next: the target of prev / next, the one to go
# back to elsewhere. `owner_id` is re-checked on every click. \d{1,20} (not a
# tighter snowflake range): a bare shell built with owner_id=0 must still match
# its own template. `view`, `pageinfo` and the `export` / `delete` buttons are
# on messages sent before this layout.
# --------------------------------------------------------------------------- #

_CID_SEARCH = r"(?::(?P<query>[\w-]{1,36}))?"
_CID_LIST_TEMPLATE = (
    r"moddy:svm:manage:(?P<action>view|prev|next|pageinfo|search|all):"
    r"(?P<owner>\d{1,20}):(?P<page>\d{1,6})" + _CID_SEARCH
)
_CID_DETAIL_TEMPLATE = (
    r"moddy:svm:manage:(?P<action>open|back|edit_note|export|delete|confirm):"
    r"(?P<owner>\d{1,20}):(?P<msgid>\d{1,10}):(?P<page>\d{1,6})" + _CID_SEARCH
)
_CID_DETAIL_MENU_TEMPLATE = (
    r"moddy:svm:menu:(?P<action>export|delete):"
    r"(?P<owner>\d{1,20}):(?P<msgid>\d{1,10}):(?P<page>\d{1,6})" + _CID_SEARCH
)


def encode_query(query: str) -> str:
    """``query`` as the end of a custom_id, cut to what fits (whole characters)."""
    raw = query.strip().encode()[:MAX_QUERY_BYTES].decode(errors="ignore").strip()
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_query(encoded: Optional[str]) -> str:
    if not encoded:
        return ""
    try:
        return base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
    except ValueError:
        return ""


def _guarded(callback):
    """Route DynamicItem callback errors to the central error handler.

    A DynamicItem dispatched via ``bot.add_dynamic_items`` has no live
    ``BaseView``, so ``BaseView.on_error`` never fires.
    """
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001 — funnel everything to the handler
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


async def _reject_if_not_owner(interaction: discord.Interaction, owner_id: int) -> bool:
    """Return True (and answer ephemerally) if the clicker is not the owner."""
    if interaction.user.id == owner_id:
        return False
    raise NotYours()


def message_to_raw_data(message: discord.Message) -> Dict:
    """Convertit un message Discord en données JSON brutes"""
    return {
        "channelId": str(message.channel.id) if message.channel else None,
        "guildId": str(message.guild.id) if message.guild else None,
        "id": str(message.id),
        "createdTimestamp": int(message.created_at.timestamp() * 1000),
        "type": message.type.value,
        "system": message.is_system(),
        "content": message.content,
        "authorId": str(message.author.id),
        "pinned": message.pinned,
        "tts": message.tts,
        "nonce": message.nonce,
        "embeds": [e.to_dict() for e in message.embeds],
        "components": [c.to_dict() for c in message.components] if hasattr(message, 'components') else [],
        "attachments": [
            {
                "id": str(a.id),
                "filename": a.filename,
                "size": a.size,
                "url": a.url,
                "proxyUrl": a.proxy_url,
                "contentType": a.content_type
            } for a in message.attachments
        ],
        "stickers": [
            {
                "id": str(s.id),
                "name": s.name,
                "formatType": s.format.value
            } for s in message.stickers
        ],
        "position": None,
        "roleSubscriptionData": None,
        "resolved": None,
        "editedTimestamp": int(message.edited_at.timestamp() * 1000) if message.edited_at else None,
        "mentions": {
            "everyone": message.mention_everyone,
            "users": [str(u.id) for u in message.mentions],
            "roles": [str(r.id) for r in message.role_mentions],
            "crosspostedChannels": [],
            "repliedUser": str(message.reference.resolved.author.id) if message.reference and hasattr(message.reference, 'resolved') and message.reference.resolved else None,
            "members": None,
            "channels": []
        },
        "webhookId": None,
        "groupActivityApplicationId": None,
        "applicationId": str(message.application_id) if message.application_id else None,
        "activity": None,
        "flags": message.flags.value,
        "reference": {
            "messageId": str(message.reference.message_id),
            "channelId": str(message.reference.channel_id),
            "guildId": str(message.reference.guild_id) if message.reference.guild_id else None
        } if message.reference else None,
        "interactionMetadata": None,
        "interaction": None,
        "poll": None,
        "messageSnapshots": [],
        "call": None,
        "cleanContent": message.clean_content
    }


# --------------------------------------------------------------------------- #
# Loading a screen
# --------------------------------------------------------------------------- #

async def library_page(bot, owner_id: int, locale: str, page: int = 0,
                       query: str = "") -> "SavedMessagesLibraryView":
    """The list, on ``page`` or on the last one when it no longer exists."""
    total = await bot.db.count_saved_messages(owner_id, query=query or None)
    page = min(page, max(0, (total - 1) // PAGE_SIZE))
    messages = await bot.db.get_saved_messages(
        owner_id, limit=PAGE_SIZE, offset=page * PAGE_SIZE, query=query or None)
    return SavedMessagesLibraryView(bot, owner_id, messages, locale, page=page, total_count=total, query=query)


async def message_page(bot, owner_id: int, locale: str, saved_id: int, page: int = 0, query: str = "",
                       *, confirm: bool = False) -> "SavedMessagesLibraryView":
    """One saved message (or the confirmation of its deletion)."""
    message = await bot.db.get_saved_message(saved_id, owner_id)
    if not message:
        raise NotFound(description=t(f"{_P}.errors.not_found", locale=locale))
    return SavedMessagesLibraryView(bot, owner_id, [], locale, page=page, query=query, show_detail=True,
                                    detail_msg=message, confirm=confirm)


async def _show(interaction: discord.Interaction, view: BaseView) -> None:
    """Redraw the clicked message. Through the interaction: it may be ephemeral, or in a
    place Moddy cannot reach (command installed on the user)."""
    await interaction.edit_original_response(view=view, allowed_mentions=NO_MENTIONS)


# --------------------------------------------------------------------------- #
# Modals
# --------------------------------------------------------------------------- #

def _note_field(locale: str, default: Optional[str] = None) -> ui.Label:
    return ui.Label(
        text=t(f"{_P}.modals.note_label", locale=locale)[:45],
        description=t(f"{_P}.modals.note_hint", locale=locale)[:100],
        component=ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=500, required=False, default=default or None,
            placeholder=t(f"{_P}.modals.note_placeholder", locale=locale)[:100]))


class AddNoteModal(BaseModal):
    """Saves a message, with an optional note."""

    def __init__(self, locale: str, bot, message: discord.Message):
        super().__init__(title=t(f"{_P}.modals.save_title", locale=locale)[:45])
        self.locale = locale
        self.bot = bot
        self.message = message
        self.note = _note_field(locale)
        self.add_item(self.note)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)  # DB work below

        # The limit is checked here (not before opening the modal): send_modal
        # must be the first response, so no DB read may precede it.
        if await self.bot.db.count_saved_messages(interaction.user.id) >= MAX_SAVED:
            raise Unavailable(title=t(f"{_P}.errors.full_title", locale=self.locale),
                              description=t(f"{_P}.errors.max_messages", locale=self.locale, max=MAX_SAVED))

        message = self.message
        await self.bot.db.save_message(
            user_id=interaction.user.id,
            message_id=message.id,
            channel_id=message.channel.id,
            guild_id=message.guild.id if message.guild else None,
            author_id=message.author.id,
            author_username=str(message.author),
            content=message.content or "",
            attachments=[{'url': a.url, 'filename': a.filename, 'size': a.size, 'content_type': a.content_type}
                         for a in message.attachments],
            embeds=[embed.to_dict() for embed in message.embeds],
            created_at=message.created_at,
            message_url=message.jump_url,
            raw_message_data=message_to_raw_data(message),
            note=(self.note.component.value or "").strip() or None,
        )
        await interaction.followup.send(view=saved_card(interaction.user.id, self.locale), ephemeral=True)


def saved_card(owner_id: int, locale: str) -> BaseView:
    """"Message saved", one click away from the library."""
    view = BaseView()
    container = ui.Container(accent_colour=COLORS["success"])
    container.add_item(ui.TextDisplay(
        f"### {emojis.DONE} {t(f'{_P}.success.saved_title', locale=locale)}\n"
        f"{t(f'{_P}.success.saved', locale=locale)}"))
    row = ui.ActionRow()
    row.add_item(SavedMessagesListButton(
        "all", owner_id, 0, locale=locale, label=t(f"{_P}.buttons.open_library", locale=locale)))
    container.add_item(row)
    view.add_item(container)
    return view


class EditNoteModal(BaseModal):
    """The note of a saved message; the message it was opened from is redrawn."""

    def __init__(self, locale: str, bot, saved_msg: Dict, owner_id: int, page: int = 0, query: str = ""):
        has_note = bool(saved_msg.get('note'))
        super().__init__(title=t(f"{_P}.buttons.{'edit_note' if has_note else 'add_note'}", locale=locale)[:45])
        self.locale, self.bot, self.owner_id = locale, bot, owner_id
        self.saved_id, self.page, self.query = saved_msg['id'], page, query
        self.note = _note_field(locale, saved_msg.get('note'))
        self.add_item(self.note)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()  # DB work below
        await self.bot.db.update_saved_message_note(
            self.saved_id, interaction.user.id, (self.note.component.value or "").strip() or None)
        await _show(interaction, await message_page(
            self.bot, interaction.user.id, self.locale, self.saved_id, self.page, self.query))


class SearchModal(BaseModal):
    """Words to look for in the messages, the notes and the authors."""

    def __init__(self, locale: str, bot, query: str = ""):
        super().__init__(title=t(f"{_P}.modals.search_title", locale=locale)[:45])
        self.locale, self.bot = locale, bot
        self.words = ui.Label(
            text=t(f"{_P}.modals.search_label", locale=locale)[:45],
            description=t(f"{_P}.modals.search_hint", locale=locale)[:100],
            component=ui.TextInput(max_length=MAX_QUERY_BYTES, default=query or None))
        self.add_item(self.words)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()  # DB reads below
        query = decode_query(encode_query(self.words.component.value or ""))
        await _show(interaction, await library_page(self.bot, interaction.user.id, self.locale, 0, query))


# --------------------------------------------------------------------------- #
# The /library message
# --------------------------------------------------------------------------- #

class SavedMessagesLibraryView(BaseView):
    """/library card. Persistent: yes (via DynamicItems).

    Auth: owner only — enforced per-item by the encoded owner_id, NOT by
    interaction_check (which cannot work on a restarted shell).
    """

    __persistent__ = True

    def __init__(self, bot=None, user_id: Optional[int] = None, messages: Optional[List[Dict]] = None,
                 locale: str = "en-US", page: int = 0, total_count: int = 0, show_detail: bool = False,
                 detail_msg: Optional[Dict] = None, query: str = "", confirm: bool = False):
        super().__init__()  # timeout=None
        self.bot = bot
        self.user_id = user_id or 0
        self.messages = messages or []
        self.locale = locale
        self.page = page
        self.total_count = total_count
        self.detail_msg = detail_msg if show_detail else None
        self.query = query
        if self.detail_msg and confirm:
            self._build_confirm(self.detail_msg)
        elif self.detail_msg:
            self._build_detail(self.detail_msg)
        else:
            self._build_list()

    def _t(self, key: str, **values) -> str:
        return t(f"{_P}.{key}", locale=self.locale, **values)

    # ------------------------------------------------------------------ list
    def _build_list(self) -> None:
        container = ui.Container(accent_colour=COLORS["primary"])
        self.add_item(container)

        title = f"### {emojis.MESSAGE} {self._t('library.title')}"
        if self.total_count:
            title += f" ({self.total_count})"
        if not self.messages and not self.query:
            container.add_item(ui.TextDisplay(f"{title}\n{self._t('library.empty')}"))
            return

        subtitle = (self._t("library.results", query=f"`{self.query.replace('`', chr(39))}`") if self.query
                    else self._t("library.subtitle"))
        container.add_item(ui.TextDisplay(f"{title}\n-# {subtitle}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        for message in self.messages[:PAGE_SIZE]:
            container.add_item(ui.Section(
                ui.TextDisplay(self._list_line(message)),
                accessory=self._detail_button("open", message['id'])))
        if not self.messages:
            container.add_item(ui.TextDisplay(self._t("library.empty_search")))

        # |<-| 1/3 |->| then the search.
        nav = ui.ActionRow()
        total_pages = max(1, (self.total_count + PAGE_SIZE - 1) // PAGE_SIZE)
        if total_pages > 1:
            nav.add_item(self._list_button("prev", max(self.page - 1, 0), disabled=self.page == 0))
            nav.add_item(self._list_button("pageinfo", self.page, label=f"{self.page + 1}/{total_pages}",
                                           disabled=True))
            nav.add_item(self._list_button("next", self.page + 1, disabled=self.page + 1 >= total_pages))
        if self.query or total_pages > 1:
            nav.add_item(self._list_button("search", self.page))
        if self.query:
            nav.add_item(self._list_button("all", 0))
        if nav.children:
            self.add_item(nav)

    def _list_button(self, action: str, page: int, **options) -> "SavedMessagesListButton":
        return SavedMessagesListButton(action, self.user_id, page, locale=self.locale, query=self.query, **options)

    def _detail_button(self, action: str, saved_id: int, **options) -> "SavedMessagesDetailButton":
        return SavedMessagesDetailButton(action, self.user_id, saved_id, self.page, locale=self.locale,
                                         query=self.query, **options)

    def _list_line(self, message: Dict[str, Any]) -> str:
        """The note, a preview of the message, then who, where and when it was saved."""
        lines = []
        if message.get('note'):
            lines.append(f"**{one_line(message['note'], 80)}**")
        lines.append(self._preview(message))
        small = [f"<@{message['author_id']}>", self._where(message), _stamp(message['saved_at'], "R")]
        if message.get('content') and message.get('attachments'):
            small.append(self._t("library.attachments", count=len(message['attachments'])))
        lines.append(f"-# {' • '.join(part for part in small if part)}")
        return "\n".join(lines)

    def _preview(self, message: Dict[str, Any]) -> str:
        """One line that tells which message it is, even without text."""
        text = one_line(message.get('content'), 100) or one_line(_embed_text(message), 100)
        if text:
            return text
        files = [f"`{a.get('filename') or '?'}`" for a in message.get('attachments') or []]
        return ", ".join(files[:3]) or f"*{self._t('library.no_text')}*"

    def _where(self, message: Dict[str, Any]) -> str:
        if not message.get('guild_id'):
            return self._t("library.dm")
        guild = self.bot.get_guild(int(message['guild_id'])) if self.bot else None
        return discord.utils.escape_markdown(guild.name) if guild else ""

    # ----------------------------------------------------------- one message
    def _build_detail(self, message: Dict[str, Any]) -> None:
        container = ui.Container(accent_colour=COLORS["primary"])
        self.add_item(container)

        where = self._where(message)
        if message.get('guild_id') and message.get('channel_id'):
            where = " • ".join(part for part in (where, f"<#{message['channel_id']}>") if part)
        header = [
            f"### {emojis.MESSAGE} {self._t('detail.title', author='<@%s>' % message['author_id'])}",
            where,
            f"-# {self._t('detail.sent', date=_stamp(message['created_at'], 'f'))}",
        ]
        author = self.bot.get_user(int(message['author_id'])) if self.bot else None
        container.add_item(text_with_picture("\n".join(filter(None, header)), picture_url(author)))

        if message.get('note'):
            container.add_item(ui.TextDisplay(f"**{self._t('detail.note')}**\n{message['note']}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        content = message.get('content') or _embed_text(message)
        attachments = message.get('attachments') or []
        if content:
            if len(content) > MAX_CONTENT:
                content = content[:MAX_CONTENT] + "…"
            container.add_item(ui.TextDisplay(content))
        elif not attachments:
            container.add_item(ui.TextDisplay(f"*{self._t('library.no_text')}*"))
        if attachments:
            names = "\n".join(f"- `{(a.get('filename') or '?')[:80]}`" for a in attachments[:10])
            container.add_item(ui.TextDisplay(f"**{self._t('detail.attachments')}**\n{names}"))

        ids = [f"{self._t(f'detail.{key}')} : `{message[key]}`"
               for key in ("message_id", "author_id", "channel_id", "guild_id") if message.get(key)]
        container.add_item(Collapsible(CollapsibleItem(
            ui.TextDisplay("\n".join(ids)), label=self._t("detail.ids")[:100])))

        row = ui.ActionRow()
        if message.get('message_url'):
            row.add_item(ui.Button(style=discord.ButtonStyle.link, url=message['message_url'],
                                   label=self._t("detail.jump_to_message")[:80]))
        row.add_item(self._detail_button(
            "edit_note", message['id'],
            label=self._t("buttons.edit_note" if message.get('note') else "buttons.add_note")))
        row.add_item(OverflowMenu(OverflowMenuGroup(*[
            SavedMessagesDetailMenuAction(action, self.user_id, message['id'], self.page, locale=self.locale,
                                          query=self.query)
            for action in ("export", "delete")])))
        container.add_item(row)

        nav = ui.ActionRow()
        nav.add_item(self._detail_button("back", message['id']))
        self.add_item(nav)

    def _build_confirm(self, message: Dict[str, Any]) -> None:
        container = ui.Container(accent_colour=COLORS["error"])
        container.add_item(ui.TextDisplay(
            f"### {emojis.DELETE} {self._t('confirm.title')}\n{self._t('confirm.hint')}"))
        container.add_item(ui.TextDisplay("\n".join(f"> {line}" for line in self._list_line(message).split("\n"))))
        row = ui.ActionRow()
        row.add_item(self._detail_button("confirm", message['id']))
        row.add_item(self._detail_button("open", message['id'], label=self._t("buttons.keep")))
        container.add_item(row)
        self.add_item(container)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: owner only — owner_id is encoded in each item's
        custom_id and compared to interaction.user.id on click."""
        bot.add_dynamic_items(SavedMessagesListButton, SavedMessagesDetailButton,
                              SavedMessagesDetailMenuAction)


def _stamp(value, style: str) -> str:
    return f"<t:{int(value.timestamp())}:{style}>"


def _embed_text(message: Dict[str, Any]) -> str:
    """Title and description of the first embed: often all the text a bot's message has."""
    embed = next(iter(message.get('embeds') or []), None) or {}
    title, description = embed.get("title"), embed.get("description")
    return "\n".join(filter(None, (f"**{title}**" if title else None, description)))


def _suffix(query: str) -> str:
    return f":{encode_query(query)}" if query else ""


class SavedMessagesListButton(ui.DynamicItem[ui.Button], template=_CID_LIST_TEMPLATE):
    """A button of the /library list. Auth: owner only."""

    _STYLE = {"all": discord.ButtonStyle.primary}
    _EMOJI = {
        "prev": emojis.BACK,
        "next": emojis.NEXT,
        "search": emojis.SEARCH,
        "view": emojis.SEARCH,
    }
    _LABEL_KEY = {"search": "search", "view": "search", "all": "show_all"}

    def __init__(self, action: str, owner_id: int, page: int, *, locale: str = "en-US",
                 label: Optional[str] = None, disabled: bool = False, query: str = ""):
        if label is None and action in self._LABEL_KEY:
            label = t(f"{_P}.buttons.{self._LABEL_KEY[action]}", locale=locale)
        super().__init__(ui.Button(
            style=self._STYLE.get(action, discord.ButtonStyle.secondary),
            custom_id=f"moddy:svm:manage:{action}:{owner_id}:{page}{_suffix(query)}",
            emoji=discord.PartialEmoji.from_str(self._EMOJI[action]) if action in self._EMOJI else None,
            label=label[:80] if label else None,
            disabled=disabled,
        ))
        self.action = action
        self.owner_id = owner_id
        self.page = page
        self.query = query

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match: re.Match):
        # The label is only a filler: a discord.py button needs one or an emoji.
        return cls(match["action"], int(match["owner"]), int(match["page"]),
                   locale=i18n.get_user_locale(interaction), query=decode_query(match["query"]),
                   label=item.label)

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if await _reject_if_not_owner(interaction, self.owner_id):
            return
        if self.action == "pageinfo":
            return
        bot, locale = interaction.client, i18n.get_user_locale(interaction)
        if self.action in ("search", "view"):
            await interaction.response.send_modal(SearchModal(locale, bot, self.query))
            return
        await interaction.response.defer()  # ack first, then the DB reads
        query = "" if self.action == "all" else self.query
        await _show(interaction, await library_page(bot, interaction.user.id, locale, self.page, query))


class SavedMessagesDetailButton(ui.DynamicItem[ui.Button], template=_CID_DETAIL_TEMPLATE):
    """A button about one saved message. Auth: owner only."""

    _STYLE = {
        "edit_note": discord.ButtonStyle.primary,
        "delete":    discord.ButtonStyle.danger,
        "confirm":   discord.ButtonStyle.danger,
    }
    _EMOJI = {
        "back":      emojis.BACK,
        "edit_note": emojis.EDIT,
        "export":    emojis.DATA_OBJECT,
        "delete":    emojis.DELETE,
        "confirm":   emojis.DELETE,
    }
    _LABEL_KEY = {
        "open":      f"{_P}.buttons.open",
        "back":      f"{_P}.buttons.back",
        "edit_note": f"{_P}.buttons.edit_note",
        "export":    f"{_P}.buttons.export_json",
        "delete":    f"{_P}.buttons.delete",
        "confirm":   f"{_P}.buttons.delete",
    }

    def __init__(self, action: str, owner_id: int, saved_id: int, page: int, *, locale: str = "en-US",
                 query: str = "", label: Optional[str] = None):
        super().__init__(ui.Button(
            label=(label or t(self._LABEL_KEY[action], locale=locale))[:80],
            style=self._STYLE.get(action, discord.ButtonStyle.secondary),
            emoji=discord.PartialEmoji.from_str(self._EMOJI[action]) if action in self._EMOJI else None,
            custom_id=f"moddy:svm:manage:{action}:{owner_id}:{saved_id}:{page}{_suffix(query)}",
        ))
        self.action = action
        self.owner_id = owner_id
        self.saved_id = saved_id
        self.page = page
        self.query = query

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match: re.Match):
        return cls(match["action"], int(match["owner"]), int(match["msgid"]), int(match["page"]),
                   locale=i18n.get_user_locale(interaction), query=decode_query(match["query"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if await _reject_if_not_owner(interaction, self.owner_id):
            return

        bot, locale, owner_id = interaction.client, i18n.get_user_locale(interaction), interaction.user.id

        if self.action == "edit_note":
            # Unavoidable read before the modal (send_modal cannot follow a
            # defer): the form is pre-filled with the current note. One
            # primary-key lookup.
            message = await bot.db.get_saved_message(self.saved_id, owner_id)
            if not message:
                raise NotFound(description=t(f"{_P}.errors.not_found", locale=locale))
            await interaction.response.send_modal(
                EditNoteModal(locale, bot, message, owner_id, self.page, self.query))
            return

        if self.action == "export":
            await interaction.response.defer(ephemeral=True, thinking=True)
            message = await bot.db.get_saved_message(self.saved_id, owner_id)
            if not message:
                raise NotFound(description=t(f"{_P}.errors.not_found", locale=locale))
            if not message.get('raw_message_data'):
                raise Unavailable()
            data = json.dumps(message['raw_message_data'], indent=2, ensure_ascii=False)
            await interaction.followup.send(
                content=t(f"{_P}.success.exported", locale=locale),
                file=discord.File(io.BytesIO(data.encode('utf-8')),
                                  filename=f"message_{message['id']}_raw_data.json"),
                ephemeral=True)
            return

        await interaction.response.defer()  # ack first, then the DB work
        if self.action in ("open", "delete"):  # deleting asks first
            view = await message_page(bot, owner_id, locale, self.saved_id, self.page, self.query,
                                      confirm=self.action == "delete")
        else:
            if self.action == "confirm":
                # Already gone (deleted from another message): same result.
                await bot.db.delete_saved_message(self.saved_id, owner_id)
            view = await library_page(bot, owner_id, locale, self.page, self.query)
        await _show(interaction, view)


class SavedMessagesDetailMenuAction(ui.DynamicItem[OverflowMenuActionItem],
                                    template=_CID_DETAIL_MENU_TEMPLATE):
    """An action of the "..." menu of a saved message (export, delete).

    Auth: owner only, re-checked on every click by the shared button callback.
    """

    def __init__(self, action: str, owner_id: int, saved_id: int, page: int, *, locale: str = "en-US",
                 query: str = ""):
        super().__init__(OverflowMenuActionItem(
            label=t(SavedMessagesDetailButton._LABEL_KEY[action], locale=locale)[:80],
            style=(OverflowMenuActionItemStyle.danger if action == "delete"
                   else OverflowMenuActionItemStyle.default),
            emoji=discord.PartialEmoji.from_str(SavedMessagesDetailButton._EMOJI[action]),
            custom_id=f"moddy:svm:menu:{action}:{owner_id}:{saved_id}:{page}{_suffix(query)}",
        ))
        self.action = action
        self.owner_id = owner_id
        self.saved_id = saved_id
        self.page = page
        self.query = query

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: OverflowMenuActionItem,
                             match: re.Match):
        return cls(match["action"], int(match["owner"]), int(match["msgid"]), int(match["page"]),
                   locale=i18n.get_user_locale(interaction), query=decode_query(match["query"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await SavedMessagesDetailButton(
            self.action, self.owner_id, self.saved_id, self.page,
            locale=i18n.get_user_locale(interaction), query=self.query).callback(interaction)


class SavedMessages(commands.Cog):
    """Saved messages library system"""

    def __init__(self, bot):
        self.bot = bot

        # Create context menu command
        self.save_message_menu = app_commands.ContextMenu(
            name="Save Message",
            callback=self.save_message_context_menu
        )
        self.bot.tree.add_command(self.save_message_menu)

    async def save_message_context_menu(self, interaction: discord.Interaction, message: discord.Message):
        """Context menu to save a message"""
        locale = i18n.get_user_locale(interaction)

        # The "too many saved messages" limit is checked in the modal's
        # on_submit: send_modal must be the first response, so no DB read here.
        # Show modal to add optional note
        modal = AddNoteModal(locale, self.bot, message)
        await interaction.response.send_modal(modal)

    @app_commands.command(
        name="library",
        description="View your saved messages library"
    )
    @surfaces(private=True)
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(
        incognito="Make response visible only to you"
    )
    async def library_command(
        self,
        interaction: discord.Interaction,
        incognito: Optional[bool] = None
    ):
        """View saved messages library"""
        # Handle incognito setting
        if incognito is None:
            ephemeral = await resolve_default_incognito(self.bot, interaction.user.id)
        else:
            ephemeral = incognito

        await interaction.response.defer(ephemeral=ephemeral)  # DB reads below

        view = await library_page(self.bot, interaction.user.id, i18n.get_user_locale(interaction))
        await interaction.followup.send(view=view, ephemeral=ephemeral, allowed_mentions=NO_MENTIONS)

    async def cog_unload(self):
        """Remove context menu when cog is unloaded"""
        self.bot.tree.remove_command(self.save_message_menu.name, type=self.save_message_menu.type)


async def setup(bot):
    await bot.add_cog(SavedMessages(bot))
