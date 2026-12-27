"""Custom messages (MDY-231): what is posted, and what a click on it shows.

The buttons and menus read the stored message again on every click, so they
outlive a restart and follow an edit. The message itself is written on the
dashboard; ``/message`` only leads there.

See docs/features/CUSTOM_MESSAGES.md.
"""

from __future__ import annotations

import logging
import re
from typing import Dict, Optional

import discord
from discord import ui

from actions.adapters.slash import reason_text, result_view, run_interaction
from cogs.error_handler import BaseView
from config import COLORS, DASHBOARD_URL
from core.custommessages import model
from moddy.ui import (Collapsible, CollapsibleItem, OverflowMenu,
                      OverflowMenuActionItem, OverflowMenuActionItemStyle, OverflowMenuGroup)
from utils.components_v2 import create_error_message
from utils.emojis import DONE, MESSAGE, WARNING
from utils.errors import ModdyError, build_error_card
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.custom_messages")

_CID = "moddy:msg"


def _tm(key: str, locale: str, **values) -> str:
    return t(f"commands.message.{key}", locale=locale, **values)


# -- the message ----------------------------------------------------------- #

def _emoji(value: Optional[str]) -> Optional[discord.PartialEmoji]:
    return discord.PartialEmoji.from_str(value) if value else None


def _action(action: model.Action, block: str, item: int, number: int) -> ui.Item:
    if action.url is not None:
        return OverflowMenuActionItem(
            label=action.label, description=action.description or None,
            emoji=_emoji(action.emoji), url=action.url,
            style=OverflowMenuActionItemStyle.link)
    return ReplyAction(block, item, number, label=action.label,
                       description=action.description or None, emoji=_emoji(action.emoji),
                       danger=action.danger)


def _button(button: model.Button, block: str, item: int) -> ui.Item:
    if button.menu is not None:
        return OverflowMenu(OverflowMenuGroup(*(
            _action(a, block, item, n) for n, a in enumerate(button.menu))))
    if button.url is not None:
        return ui.Button(style=discord.ButtonStyle.link, label=button.label or None,
                         url=button.url, emoji=_emoji(button.emoji),
                         disabled=button.disabled)
    return ReplyButton(block, item, label=button.label or None,
                       emoji=_emoji(button.emoji), disabled=button.disabled,
                       style=discord.ButtonStyle[button.style or "secondary"])


def _block(block, index: str) -> ui.Item:
    if block.type == "container":
        return _frame(block, f"{index}.0.")
    if block.type == "collapsible":
        return Collapsible(*(
            CollapsibleItem(*_blocks(part.blocks, f"{index}.{n}."), label=part.label,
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
        accessory = _button(block.button, index, 0) if image is None else ui.Thumbnail(
            image.url, description=image.description or None, spoiler=image.spoiler)
        return ui.Section(*(ui.TextDisplay(text) for text in block.texts), accessory=accessory)
    if block.type == "select":
        options = [discord.SelectOption(label=o.label, value=str(n),
                                        description=o.description or None, emoji=_emoji(o.emoji))
                   for n, o in enumerate(block.options)]
        return ui.ActionRow(ReplySelect(index, options=options,
                                        placeholder=block.placeholder or None))
    return ui.ActionRow(*(_button(b, index, n) for n, b in enumerate(block.buttons)))


def _blocks(blocks, prefix: str) -> list:
    """The items of a list of blocks, addressed from ``prefix``."""
    out = []
    for n, block in enumerate(blocks):
        item = _block(block, f"{prefix}{n}")
        # Discord draws its own line around a Collapsible: ours would double it.
        if block.type == "separator" and any(
                0 <= m < len(blocks) and blocks[m].type == "collapsible" for m in (n - 1, n + 1)):
            item.visible = False
        out.append(item)
    return out


def _frame(box, prefix: str) -> ui.Container:
    colour = None if box.accent_color is None else discord.Colour(box.accent_color)
    return ui.Container(*_blocks(box.blocks, prefix),
                        accent_colour=colour, spoiler=box.spoiler)


def items(message) -> list:
    """A message or one of its replies."""
    return [_frame(message, "")] if message.framed else _blocks(message.blocks, "")


def layout(message) -> ui.LayoutView:
    """What is posted: links, and buttons / menus that survive a restart."""
    view = BaseView()
    for item in items(message):
        view.add_item(item)
    return view


def effect_message(content: str, member, label: str, locale: str) -> ui.LayoutView:
    """What a click writes in a channel, with who clicked and on what."""
    view = ui.LayoutView(timeout=None)
    label = discord.utils.escape_mentions(discord.utils.escape_markdown(label))
    view.add_item(ui.TextDisplay(content))
    view.add_item(ui.TextDisplay("-# " + _tm("effects.attribution", locale,
                                             user=member.mention, label=label)))
    return view


# -- the replies ----------------------------------------------------------- #

#: A block, or a block inside a frame and / or a collapsible part ("3.1.0").
_AT = r"(?P<block>\d{1,2}(?:\.\d\.\d{1,2}){0,2})"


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


async def _answer(interaction: discord.Interaction, key: str) -> None:
    """Do what was clicked, and answer whoever clicked, only them."""
    row = await interaction.client.db.get_custom_message(
        interaction.guild_id, interaction.message.id)
    part = None
    if row is not None:
        try:
            part = model.answers(model.parse(row["payload"])).get(key)
        except model.InvalidMessage:
            logger.warning("Stored custom message is not readable", exc_info=True,
                           extra={"guild_id": interaction.guild_id})
    locale = i18n.get_user_locale(interaction)
    if part is None:
        await interaction.response.send_message(view=create_error_message(
            _tm("errors.gone_title", locale), _tm("errors.gone", locale)), ephemeral=True)
        return
    nobody = discord.AllowedMentions.none()
    if not part.effects:
        await interaction.response.send_message(
            view=layout(part.reply), ephemeral=True, allowed_mentions=nobody)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    result = await run_interaction(interaction, "custom_messages.press",
                                   message_id=interaction.message.id, key=key)
    view = pressed_view(*result.native, locale) if result.ok else result_view(result, locale)
    await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=nobody)


def pressed_view(part, pressed, locale: str) -> ui.LayoutView:
    """What a click really did, and what it could not finish, under the reply
    of ``part`` or on a card of its own."""
    lines = [_tm(f"effects.did_{kind}", locale, target=", ".join(targets))
             for kind, targets in _grouped(pressed.done)]
    stopped = pressed.problem is not None
    if stopped:
        lines.append(_tm("effects.stopped", locale,
                         reason=reason_text(pressed.problem, locale, ticks=True)))
    if part.reply is not None:
        view = layout(part.reply)
        view.add_item(ui.TextDisplay("\n".join(f"-# {line}" for line in lines)))
        return view
    icon, title = (WARNING, "partial_title") if stopped else (DONE, "done_title")
    text = "\n".join([f"### {icon} {_tm(f'effects.{title}', locale)}", *lines])
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(ui.TextDisplay(text), accent_colour=discord.Colour(
        COLORS["warning" if stopped else "success"])))
    return view


def _grouped(done) -> list:
    out: Dict[str, list] = {}
    for kind, target in done:
        out.setdefault(kind, []).append(target)
    return list(out.items())


class ReplyButton(ui.DynamicItem[ui.Button],
                  template=rf"{_CID}:btn:{_AT}:(?P<item>\d{{1,2}})"):
    def __init__(self, block: int, item: int, *,
                 label: Optional[str] = None, emoji=None,
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary,
                 disabled: bool = False):
        super().__init__(ui.Button(label=label, emoji=emoji, style=style, disabled=disabled,
                                   custom_id=f"{_CID}:btn:{block}:{item}"))
        self.key = f"{block}:{item}"

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["block"], int(match["item"]),
                   label=item.label, emoji=item.emoji, style=item.style)

    async def callback(self, interaction: discord.Interaction):
        await _guard(interaction, "custom_message_button",
                     _answer(interaction, self.key))


class ReplyAction(ui.DynamicItem[OverflowMenuActionItem],
                  template=rf"{_CID}:act:{_AT}:(?P<item>\d{{1,2}}):(?P<action>\d)"):
    """An action of a "…" menu that answers."""

    def __init__(self, block: int, item: int, action: int, *,
                 label: str = "…", description: Optional[str] = None, emoji=None,
                 danger: bool = False):
        super().__init__(OverflowMenuActionItem(
            label=label, description=description, emoji=emoji,
            custom_id=f"{_CID}:act:{block}:{item}:{action}",
            style=(OverflowMenuActionItemStyle.danger if danger
                   else OverflowMenuActionItemStyle.default)))
        self.key = f"{block}:{item}:{action}"

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["block"], int(match["item"]), int(match["action"]),
                   label=item.label, description=item.description, emoji=item.emoji,
                   danger=item.style is OverflowMenuActionItemStyle.danger)

    async def callback(self, interaction: discord.Interaction):
        await _guard(interaction, "custom_message_action",
                     _answer(interaction, self.key))


class ReplySelect(ui.DynamicItem[ui.Select], template=rf"{_CID}:sel:{_AT}"):
    def __init__(self, block: int, *,
                 options: Optional[list] = None, placeholder: Optional[str] = None):
        super().__init__(ui.Select(
            custom_id=f"{_CID}:sel:{block}", placeholder=placeholder,
            options=options or [discord.SelectOption(label="…", value="0")]))
        self.block = block

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        select = cls(match["block"])
        select.item = item          # keeps the values Discord sent
        return select

    async def callback(self, interaction: discord.Interaction):
        await _guard(interaction, "custom_message_select",
                     _answer(interaction, f"{self.block}:{self.item.values[0]}"))


# -- /message ---------------------------------------------------------------- #

def dashboard_card(guild_id: int, locale: str) -> ui.LayoutView:
    """Messages are written on the dashboard: this only leads there."""
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(
        ui.TextDisplay(f"### {MESSAGE} {_tm('open.title', locale)}\n{_tm('open.body', locale)}"),
        ui.ActionRow(ui.Button(style=discord.ButtonStyle.link, label=_tm("open.button", locale),
                               url=f"{DASHBOARD_URL}/servers/{guild_id}/messages")),
        accent_colour=discord.Colour(COLORS["primary"])))
    return view


class CustomMessagePersistence(BaseView):
    """Marker view: registers the buttons and menus that answer at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(ReplyButton, ReplySelect, ReplyAction)
