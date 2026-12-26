"""Custom messages (MDY-231): the message itself, and the cards of ``/message``.

``layout`` is what gets posted: its reply buttons and menus read the stored
message again on every click, so they outlive a restart and follow an edit.
Everything else is the private composer: a preview of the message with Send /
Edit / Cancel under it, whose draft lives in the database too.

See docs/features/CUSTOM_MESSAGES.md.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Optional

import discord
from discord import ui

from actions import runner
from actions.adapters.slash import context_from_interaction, result_view
from cogs.error_handler import BaseModal, BaseView
from core.custommessages import model
from moddy.ui import (Collapsible, CollapsibleItem, ColorPicker, OverflowMenu,
                      OverflowMenuActionItem, OverflowMenuActionItemStyle, OverflowMenuGroup)
from utils.components_v2 import create_error_message
from utils.emojis import DONE, EDIT, SAVE, SEND, UNDONE
from utils.errors import MissingPermissions, ModdyError, NotYours, build_error_card
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.custom_messages")

_CID = "moddy:msg"
_DRAFT = r"(?P<draft>[0-9a-f]{32})"
#: Drafts being sent right now: a double click sends once.
_busy: set = set()


def _tm(key: str, locale: str, **values) -> str:
    return t(f"commands.message.{key}", locale=locale, **values)


# -- the message ----------------------------------------------------------- #

def _emoji(value: Optional[str]) -> Optional[discord.PartialEmoji]:
    return discord.PartialEmoji.from_str(value) if value else None


def _action(action: model.Action, block: str, item: int, number: int,
            draft_id: Optional[str]) -> ui.Item:
    if action.url is not None:
        return OverflowMenuActionItem(
            label=action.label, description=action.description or None,
            emoji=_emoji(action.emoji), url=action.url,
            style=OverflowMenuActionItemStyle.link)
    return ReplyAction(block, item, number, draft_id, label=action.label,
                       description=action.description or None, emoji=_emoji(action.emoji),
                       danger=action.danger)


def _button(button: model.Button, block: str, item: int, draft_id: Optional[str]) -> ui.Item:
    if button.menu is not None:
        return OverflowMenu(OverflowMenuGroup(*(
            _action(a, block, item, n, draft_id) for n, a in enumerate(button.menu))))
    if button.url is not None:
        return ui.Button(style=discord.ButtonStyle.link, label=button.label or None,
                         url=button.url, emoji=_emoji(button.emoji))
    return ReplyButton(block, item, draft_id, label=button.label or None,
                       emoji=_emoji(button.emoji),
                       style=discord.ButtonStyle[button.style or "secondary"])


def _block(block, index: str, draft_id: Optional[str]) -> ui.Item:
    if block.type == "collapsible":
        return Collapsible(*(
            CollapsibleItem(*_blocks(part.blocks, f"{index}.{n}.", draft_id), label=part.label,
                            description=part.description or None, expanded=part.expanded)
            for n, part in enumerate(block.items)))
    if block.type == "text":
        return ui.TextDisplay(block.content)
    if block.type == "separator":
        spacing = discord.SeparatorSpacing.large if block.large else discord.SeparatorSpacing.small
        return ui.Separator(visible=block.line, spacing=spacing)
    if block.type == "gallery":
        return ui.MediaGallery(*(
            discord.MediaGalleryItem(i.url, description=i.description or None, spoiler=i.spoiler)
            for i in block.images))
    if block.type == "section":
        image = block.thumbnail
        accessory = _button(block.button, index, 0, draft_id) if image is None else ui.Thumbnail(
            image.url, description=image.description or None, spoiler=image.spoiler)
        return ui.Section(*(ui.TextDisplay(text) for text in block.texts), accessory=accessory)
    if block.type == "select":
        options = [discord.SelectOption(label=o.label, value=str(n),
                                        description=o.description or None, emoji=_emoji(o.emoji))
                   for n, o in enumerate(block.options)]
        return ui.ActionRow(ReplySelect(index, draft_id, options=options,
                                        placeholder=block.placeholder or None))
    return ui.ActionRow(*(_button(b, index, n, draft_id) for n, b in enumerate(block.buttons)))


def _blocks(blocks, prefix: str, draft_id: Optional[str]) -> list:
    """The items of a list of blocks, addressed from ``prefix``."""
    out = []
    for n, block in enumerate(blocks):
        item = _block(block, f"{prefix}{n}", draft_id)
        # Discord draws its own line around a Collapsible: ours would double it.
        if block.type == "separator" and any(
                0 <= m < len(blocks) and blocks[m].type == "collapsible" for m in (n - 1, n + 1)):
            item.visible = False
        out.append(item)
    return out


def container(message, draft_id: Optional[str] = None) -> ui.Container:
    """A message or one of its replies. ``draft_id``: a preview of ``/message``."""
    colour = None if message.accent_color is None else discord.Colour(message.accent_color)
    return ui.Container(*_blocks(message.blocks, "", draft_id),
                        accent_colour=colour, spoiler=message.spoiler)


def layout(message) -> ui.LayoutView:
    """What is posted: links, and buttons / menus that survive a restart."""
    view = BaseView()
    view.add_item(container(message))
    return view


# -- the replies ----------------------------------------------------------- #

#: A block, or a block inside a collapsible part ("3.1.0").
_AT = r"(?:(?P<draft>[0-9a-f]{32}):)?(?P<block>\d{1,2}(?:\.\d\.\d{1,2})?)"


async def _guard(interaction: discord.Interaction, source: str, work) -> None:
    """A dynamic item has no view behind it after a restart: route errors by hand."""
    try:
        await work
    except ModdyError as error:
        view = build_error_card(error, i18n.get_user_locale(interaction))
        send = (interaction.followup.send if interaction.response.is_done()
                else interaction.response.send_message)
        await send(view=view, ephemeral=True)
    except Exception as error:  # noqa: BLE001 - the central handler takes it
        from cogs.error_handler import report_component_error

        await report_component_error(interaction, error, source)


async def _answer(interaction: discord.Interaction, draft_id: Optional[str], key: str) -> None:
    """Send the reply behind a click, to the person who clicked only."""
    if draft_id is None:
        row = await interaction.client.db.get_custom_message(
            interaction.guild_id, interaction.message.id)
    else:
        row = await open_draft(interaction, draft_id)
        if row is None:
            return
    reply = None
    if row is not None:
        try:
            reply = model.replies(model.parse(row["payload"])).get(key)
        except model.InvalidMessage:
            logger.warning("Stored custom message is not readable", exc_info=True,
                           extra={"guild_id": interaction.guild_id})
    if reply is None:
        locale = i18n.get_user_locale(interaction)
        await interaction.response.send_message(view=create_error_message(
            _tm("errors.gone_title", locale), _tm("errors.gone", locale)), ephemeral=True)
        return
    await interaction.response.send_message(
        view=layout(reply), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


class ReplyButton(ui.DynamicItem[ui.Button],
                  template=rf"{_CID}:btn:{_AT}:(?P<item>\d{{1,2}})"):
    def __init__(self, block: int, item: int, draft_id: Optional[str] = None, *,
                 label: Optional[str] = None, emoji=None,
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary):
        where = f"{draft_id}:{block}" if draft_id else f"{block}"
        super().__init__(ui.Button(label=label, emoji=emoji, style=style,
                                   custom_id=f"{_CID}:btn:{where}:{item}"))
        self.draft_id, self.key = draft_id, f"{block}:{item}"

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["block"], int(match["item"]), match["draft"],
                   label=item.label, emoji=item.emoji, style=item.style)

    async def callback(self, interaction: discord.Interaction):
        await _guard(interaction, "custom_message_button",
                     _answer(interaction, self.draft_id, self.key))


class ReplyAction(ui.DynamicItem[OverflowMenuActionItem],
                  template=rf"{_CID}:act:{_AT}:(?P<item>\d{{1,2}}):(?P<action>\d)"):
    """An action of a "…" menu that answers."""

    def __init__(self, block: int, item: int, action: int, draft_id: Optional[str] = None, *,
                 label: str = "…", description: Optional[str] = None, emoji=None,
                 danger: bool = False):
        where = f"{draft_id}:{block}" if draft_id else f"{block}"
        super().__init__(OverflowMenuActionItem(
            label=label, description=description, emoji=emoji,
            custom_id=f"{_CID}:act:{where}:{item}:{action}",
            style=(OverflowMenuActionItemStyle.danger if danger
                   else OverflowMenuActionItemStyle.default)))
        self.draft_id, self.key = draft_id, f"{block}:{item}:{action}"

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["block"], int(match["item"]), int(match["action"]), match["draft"],
                   label=item.label, description=item.description, emoji=item.emoji,
                   danger=item.style is OverflowMenuActionItemStyle.danger)

    async def callback(self, interaction: discord.Interaction):
        await _guard(interaction, "custom_message_action",
                     _answer(interaction, self.draft_id, self.key))


class ReplySelect(ui.DynamicItem[ui.Select], template=rf"{_CID}:sel:{_AT}"):
    def __init__(self, block: int, draft_id: Optional[str] = None, *,
                 options: Optional[list] = None, placeholder: Optional[str] = None):
        where = f"{draft_id}:{block}" if draft_id else f"{block}"
        super().__init__(ui.Select(
            custom_id=f"{_CID}:sel:{where}", placeholder=placeholder,
            options=options or [discord.SelectOption(label="…", value="0")]))
        self.draft_id, self.block = draft_id, block

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        select = cls(match["block"], match["draft"])
        select.item = item          # keeps the values Discord sent
        return select

    async def callback(self, interaction: discord.Interaction):
        await _guard(interaction, "custom_message_select",
                     _answer(interaction, self.draft_id, f"{self.block}:{self.item.values[0]}"))


# -- the composer ---------------------------------------------------------- #

def draft_card(draft_id: str, draft: Dict[str, Any], locale: str) -> ui.LayoutView:
    """The preview of a draft and its controls."""
    message = model.parse(draft["payload"])
    editing = draft.get("message_id") is not None
    view = BaseView()
    view.add_item(container(message, draft_id))
    key = "card.preview_edit" if editing else "card.preview_send"
    channel = f"<#{draft['channel_id']}>"
    note = f"-# {_tm(key, locale, channel=channel)}"
    simple = model.simple_fields(message) is not None
    slots = [] if simple else model.text_slots(message)
    if not simple:
        note += f"\n-# {_tm('card.advanced', locale)}"
    view.add_item(ui.TextDisplay(note))
    if slots:
        view.add_item(ui.ActionRow(DraftTextSelect(draft_id, slots, locale=locale)))
    row = ui.ActionRow(SendDraftButton(draft_id, locale=locale, editing=editing))
    if simple:
        row.add_item(EditDraftButton(draft_id, locale=locale))
    row.add_item(CancelDraftButton(draft_id, locale=locale))
    view.add_item(row)
    return view


def _notice(title: str, body: str, *, url: Optional[str] = None,
            locale: str = "en-US") -> ui.LayoutView:
    """The card that replaces the composer once it is done with."""
    from config import COLORS

    view = ui.LayoutView(timeout=None)
    box = ui.Container(ui.TextDisplay(f"### {title}\n{body}"),
                       accent_colour=discord.Colour(COLORS["success" if url else "neutral"]))
    view.add_item(box)
    if url:
        box.add_item(ui.ActionRow(ui.Button(
            style=discord.ButtonStyle.link, label=_tm("card.open", locale), url=url)))
    return view


def done_card(data: Dict[str, Any], locale: str, *, editing: bool) -> ui.LayoutView:
    key = "edited" if editing else "sent"
    return _notice(f"{DONE} {_tm(f'done.{key}_title', locale)}",
                   _tm(f"done.{key}", locale, channel=f"<#{data['channel_id']}>"),
                   url=data["url"], locale=locale)


def expired_card(locale: str) -> ui.LayoutView:
    return create_error_message(_tm("errors.expired_title", locale),
                                _tm("errors.expired", locale))


def invalid_card(error: model.InvalidMessage, locale: str,
                 text: Optional[str] = None) -> ui.LayoutView:
    """What is wrong, and the text that was typed so it is not lost."""
    body = _tm(f"invalid.{error.code}", locale)
    if text:
        # The modal is gone: hand the text back rather than losing it.
        body += f"\n\n-# {_tm('errors.text_back', locale)}\n" \
                f"```\n{text[:1500].replace('```', chr(39) * 3)}\n```"
    return create_error_message(_tm("errors.invalid_title", locale), body)


async def open_draft(interaction: discord.Interaction, draft_id: str) -> Optional[Dict[str, Any]]:
    """The draft behind a click, or ``None`` (already answered) when it is gone.

    Its author only, who still manages the server.
    """
    draft = await interaction.client.db.get_message_draft(draft_id)
    locale = i18n.get_user_locale(interaction)
    if draft is None or draft["guild_id"] != interaction.guild_id:
        await interaction.response.send_message(view=expired_card(locale), ephemeral=True)
        return None
    if draft["user_id"] != interaction.user.id:
        raise NotYours()
    if not interaction.permissions.manage_guild:
        raise MissingPermissions(["manage_guild"])
    return draft


# -- modals ---------------------------------------------------------------- #

def _input(modal: ui.Modal, locale: str, key: str, *, paragraph: bool = False,
           required: bool = False, default: str = "", max_length: int = 400) -> ui.TextInput:
    field = ui.TextInput(
        style=discord.TextStyle.paragraph if paragraph else discord.TextStyle.short,
        required=required, default=default or None, max_length=max_length)
    hint = _tm(f"modal.{key}_hint", locale)
    modal.add_item(ui.Label(text=_tm(f"modal.{key}", locale), description=hint, component=field))
    return field


class MessageModal(BaseModal):
    """The simple editor: one text, one picture, one link button, the colour.

    ``channel_id`` starts a new draft; ``draft_id`` rewrites the one on screen.
    """

    def __init__(self, locale: str, *, channel_id: Optional[int] = None,
                 draft_id: Optional[str] = None, fields: Optional[Dict[str, Any]] = None,
                 spoiler: bool = False):
        super().__init__(title=_tm("modal.title", locale), timeout=None)
        fields = fields or {}
        self.locale, self.channel_id, self.draft_id = locale, channel_id, draft_id
        self.spoiler = spoiler
        self.content = _input(self, locale, "content", paragraph=True, required=True,
                              default=fields.get("content", ""), max_length=model.MAX_TEXT)
        self.image = _input(self, locale, "image", default=fields.get("image_url", ""),
                            max_length=model.MAX_URL)
        self.label = _input(self, locale, "label", default=fields.get("label", ""),
                            max_length=model.MAX_LABEL)
        self.url = _input(self, locale, "url", default=fields.get("url", ""),
                          max_length=model.MAX_BUTTON_URL)
        self.colour = ColorPicker(custom_id=f"{_CID}:modal:color", required=False,
                                  default=fields.get("accent_color"))
        self.add_item(ui.Label(text=_tm("modal.color", locale), component=self.colour))

    async def on_submit(self, interaction: discord.Interaction):
        colour = self.colour.value
        try:
            message = model.from_simple(
                content=self.content.value, image_url=self.image.value, label=self.label.value,
                url=self.url.value, spoiler=self.spoiler,
                accent_color=None if colour is None else colour.value)
        except model.InvalidMessage as error:
            await interaction.response.send_message(
                view=invalid_card(error, self.locale, self.content.value), ephemeral=True)
            return
        db = interaction.client.db
        if self.draft_id is None:
            draft_id = await db.create_message_draft(
                interaction.guild_id, interaction.user.id, self.channel_id, message.stored())
            await interaction.response.send_message(
                view=draft_card(draft_id, await db.get_message_draft(draft_id), self.locale),
                ephemeral=True)
            return
        draft = await open_draft(interaction, self.draft_id)
        if draft is None:
            return
        await db.set_message_draft(self.draft_id, message.stored())
        draft["payload"] = message.stored()
        await interaction.response.edit_message(
            view=draft_card(self.draft_id, draft, self.locale))


class TextModal(BaseModal):
    """One text of a message whose other blocks the simple editor cannot hold."""

    def __init__(self, locale: str, draft_id: str, block: int, item: int, current: str):
        super().__init__(title=_tm("modal.text_title", locale), timeout=None)
        self.locale, self.draft_id, self.block, self.item = locale, draft_id, block, item
        self.content = _input(self, locale, "content", paragraph=True, required=True,
                              default=current, max_length=model.MAX_TEXT)

    async def on_submit(self, interaction: discord.Interaction):
        draft = await open_draft(interaction, self.draft_id)
        if draft is None:
            return
        try:
            message = model.with_text(model.parse(draft["payload"]), self.block, self.item,
                                      self.content.value)
        except model.InvalidMessage as error:
            await interaction.response.send_message(
                view=invalid_card(error, self.locale, self.content.value), ephemeral=True)
            return
        await interaction.client.db.set_message_draft(self.draft_id, message.stored())
        draft["payload"] = message.stored()
        await interaction.response.edit_message(
            view=draft_card(self.draft_id, draft, self.locale))


# -- buttons --------------------------------------------------------------- #

class SendDraftButton(ui.DynamicItem[ui.Button], template=rf"{_CID}:send:{_DRAFT}"):
    def __init__(self, draft_id: str, *, locale: str = "en-US", editing: bool = False):
        super().__init__(ui.Button(
            label=_tm("card.save" if editing else "card.send", locale),
            emoji=discord.PartialEmoji.from_str(SAVE if editing else SEND),
            style=discord.ButtonStyle.success, custom_id=f"{_CID}:send:{draft_id}"))
        self.draft_id = draft_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["draft"])

    async def callback(self, interaction: discord.Interaction):
        draft = await open_draft(interaction, self.draft_id)
        if draft is None:
            return
        locale = i18n.get_user_locale(interaction)
        await interaction.response.defer()
        if self.draft_id in _busy:
            return
        _busy.add(self.draft_id)
        try:
            await self._post(interaction, draft, locale)
        finally:
            _busy.discard(self.draft_id)

    async def _post(self, interaction, draft: Dict[str, Any], locale: str) -> None:
        editing = draft.get("message_id") is not None
        from services.custom_message_service import resolve_channel

        ctx = context_from_interaction(interaction)
        ctx.channel = await resolve_channel(interaction.guild, draft["channel_id"])
        params: Dict[str, Any] = {"message": draft["payload"]}
        if editing:
            params["message_id"] = draft["message_id"]
        result = await runner.run("custom_messages.edit" if editing else "custom_messages.send", ctx, params)
        if not result.ok:
            # The draft stays: fix the permission or the message and click again.
            await interaction.followup.send(view=result_view(result, locale), ephemeral=True)
            return
        await interaction.client.db.delete_message_draft(self.draft_id)
        await interaction.edit_original_response(
            view=done_card(result.data, locale, editing=editing))


class EditDraftButton(ui.DynamicItem[ui.Button], template=rf"{_CID}:edit:{_DRAFT}"):
    def __init__(self, draft_id: str, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=_tm("card.edit", locale), emoji=discord.PartialEmoji.from_str(EDIT),
            style=discord.ButtonStyle.secondary, custom_id=f"{_CID}:edit:{draft_id}"))
        self.draft_id = draft_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["draft"])

    async def callback(self, interaction: discord.Interaction):
        draft = await open_draft(interaction, self.draft_id)
        if draft is None:
            return
        message = model.parse(draft["payload"])
        await interaction.response.send_modal(MessageModal(
            i18n.get_user_locale(interaction), draft_id=self.draft_id,
            fields=model.simple_fields(message), spoiler=message.spoiler))


class CancelDraftButton(ui.DynamicItem[ui.Button], template=rf"{_CID}:drop:{_DRAFT}"):
    def __init__(self, draft_id: str, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=_tm("card.cancel", locale), emoji=discord.PartialEmoji.from_str(UNDONE),
            style=discord.ButtonStyle.secondary, custom_id=f"{_CID}:drop:{draft_id}"))
        self.draft_id = draft_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["draft"])

    async def callback(self, interaction: discord.Interaction):
        draft = await open_draft(interaction, self.draft_id)
        if draft is None:
            return
        await interaction.client.db.delete_message_draft(self.draft_id)
        locale = i18n.get_user_locale(interaction)
        await interaction.response.edit_message(view=_notice(
            _tm("done.cancelled_title", locale), _tm("done.cancelled", locale), locale=locale))


class DraftTextSelect(ui.DynamicItem[ui.Select], template=rf"{_CID}:text:{_DRAFT}"):
    def __init__(self, draft_id: str, slots: Optional[list] = None, *, locale: str = "en-US"):
        options = [
            discord.SelectOption(
                label=model.summary({"blocks": [{"content": s["text"]}]}, 90)
                or _tm("card.text_number", locale, number=n),
                value=f"{s['block']}:{s['item']}")
            for n, s in enumerate(slots or [], start=1)][:25]
        super().__init__(ui.Select(
            placeholder=_tm("card.pick_text", locale), custom_id=f"{_CID}:text:{draft_id}",
            options=options or [discord.SelectOption(label="…", value="0:0")]))
        self.draft_id = draft_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        select = cls(match["draft"])
        select.item = item          # keeps the values Discord sent
        return select

    async def callback(self, interaction: discord.Interaction):
        draft = await open_draft(interaction, self.draft_id)
        if draft is None:
            return
        where, number = self.item.values[0].split(":")
        block, number = int(where) if where.isdigit() else where, int(number)
        slots = model.text_slots(model.parse(draft["payload"]))
        current = next((s["text"] for s in slots
                        if s["block"] == block and s["item"] == number), None)
        locale = i18n.get_user_locale(interaction)
        if current is None:
            await interaction.response.send_message(view=expired_card(locale), ephemeral=True)
            return
        await interaction.response.send_modal(
            TextModal(locale, self.draft_id, block, number, current))


class CustomMessagePersistence(BaseView):
    """Marker view: registers the composer's buttons at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(SendDraftButton, EditDraftButton, CancelDraftButton,
                              DraftTextSelect, ReplyButton, ReplySelect, ReplyAction)
