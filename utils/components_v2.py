"""
Components V2 Helper for Discord.py
Utilities for creating structured messages using Discord's Components V2
"""

import re

import discord
from discord.ui import LayoutView, Container, TextDisplay, Separator, Section, Thumbnail
from discord import SeparatorSpacing
from typing import List, Optional, Dict

from utils.emojis import EMOJIS


def one_line(text: Optional[str], limit: int = 90) -> str:
    """Someone's text as the one-line preview of a list: no markdown, no half-cut emoji."""
    text = " ".join(discord.utils.remove_markdown(text or "").split())
    text = re.sub(r"^(?:(?:#{1,3}|-#|[-*+>]|\d+\.)\s+)+", "", text)
    if len(text) > limit:
        text = re.sub(r"<[^<>\s]*$", "", text[:limit - 1]).rstrip() + "…"
    return text


def last_that_fit(blocks: List[str], budget: int) -> List[str]:
    """The last blocks holding in ``budget`` characters (a message holds 4,000), order kept."""
    kept = []
    for block in reversed(blocks):
        budget -= len(block) + 1
        if budget < 0:
            break
        kept.append(block)
    return kept[::-1]


def picture_url(entity) -> Optional[str]:
    """Avatar of a user or icon of a server, ``None`` when there is none to show."""
    asset = getattr(entity, "display_avatar", None) or getattr(entity, "icon", None)
    url = getattr(asset, "url", None)
    return url if isinstance(url, str) else None


def text_with_picture(text: str, url: Optional[str]) -> discord.ui.Item:
    """``text`` with the picture on its right, or the text alone without one."""
    return Section(TextDisplay(text), accessory=Thumbnail(url)) if url else TextDisplay(text)


def create_simple_message(
    title: str,
    description: str,
    fields: Optional[List[Dict[str, str]]] = None,
    color: Optional[int] = None,
    footer: Optional[str] = None
) -> LayoutView:
    """
    Create a simple message using Components V2

    Args:
        title: Message title
        description: Message description
        fields: List of dictionaries with 'name' and 'value' keys
        color: Not used in V2, kept for compatibility
        footer: Optional footer text

    Returns:
        LayoutView ready to send
    """
    view = LayoutView()
    container = Container()

    # Add title and description
    header = f"**{title}**\n{description}"
    container.add_item(TextDisplay(header))

    # Add fields if present
    if fields:
        # Add separator before fields
        container.add_item(Separator(spacing=SeparatorSpacing.small))

        for field in fields:
            field_text = f"**{field['name']}**\n{field['value']}"
            container.add_item(TextDisplay(field_text))

    # Add footer if present
    if footer:
        container.add_item(Separator(spacing=SeparatorSpacing.small))
        container.add_item(TextDisplay(f"*{footer}*"))

    view.add_item(container)
    return view


def create_error_message(title: str, description: str, fields: Optional[List[Dict[str, str]]] = None, **options) -> LayoutView:
    """
    Create an expected-error card (Components V2).

    Delegates to ``utils.errors.build_error_card`` so every error shares one
    look. ``options`` (``severity``, ``accent``, ``icon``, ``hint``, ``buttons``)
    customise the card; an ``icon`` replaces the default one.
    """
    from utils.errors import build_error_card

    options.setdefault("severity", "error")
    return build_error_card(title, description, fields=fields, **options)


def create_success_message(title: str, description: str, fields: Optional[List[Dict[str, str]]] = None, footer: Optional[str] = None) -> LayoutView:
    """
    Create a success message using Components V2

    Args:
        title: Success title
        description: Success description
        fields: Optional list of fields
        footer: Optional footer text

    Returns:
        LayoutView ready to send
    """
    view = LayoutView()
    container = Container()

    success_text = f"{EMOJIS['done']} **{title}**\n{description}"
    container.add_item(TextDisplay(success_text))

    if fields:
        container.add_item(Separator(spacing=SeparatorSpacing.small))
        for field in fields:
            field_text = f"**{field['name']}**\n{field['value']}"
            container.add_item(TextDisplay(field_text))

    if footer:
        container.add_item(Separator(spacing=SeparatorSpacing.small))
        container.add_item(TextDisplay(f"*{footer}*"))

    view.add_item(container)
    return view


def create_info_message(title: str, description: str, fields: Optional[List[Dict[str, str]]] = None, footer: Optional[str] = None) -> LayoutView:
    """
    Create an info message using Components V2

    Args:
        title: Info title
        description: Info description
        fields: Optional list of fields
        footer: Optional footer text

    Returns:
        LayoutView ready to send
    """
    view = LayoutView()
    container = Container()

    info_text = f"{EMOJIS['info']} **{title}**\n{description}"
    container.add_item(TextDisplay(info_text))

    if fields:
        container.add_item(Separator(spacing=SeparatorSpacing.small))
        for field in fields:
            field_text = f"**{field['name']}**\n{field['value']}"
            container.add_item(TextDisplay(field_text))

    if footer:
        container.add_item(Separator(spacing=SeparatorSpacing.small))
        container.add_item(TextDisplay(f"*{footer}*"))

    view.add_item(container)
    return view


def create_warning_message(title: str, description: str, fields: Optional[List[Dict[str, str]]] = None, **options) -> LayoutView:
    """
    Create a warning card (Components V2).

    Delegates to ``utils.errors.build_error_card`` so every error shares one
    look. ``options`` (``severity``, ``accent``, ``icon``, ``hint``, ``buttons``)
    customise the card; an ``icon`` replaces the default one.
    """
    from utils.errors import build_error_card

    options.setdefault("severity", "warning")
    return build_error_card(title, description, fields=fields, **options)


def create_staff_info_message(
    title: str,
    user_name: str,
    user_id: int,
    fields: List[Dict[str, str]],
    footer: Optional[str] = None
) -> LayoutView:
    """
    Create a staff information message using Components V2

    Args:
        title: Message title
        user_name: User's display name
        user_id: User's ID
        fields: List of information fields
        footer: Optional footer text

    Returns:
        LayoutView ready to send
    """
    view = LayoutView()
    container = Container()

    # Header with user info
    header = f"**{title}**\n*{user_name}* (`{user_id}`)"
    container.add_item(TextDisplay(header))

    # Add separator
    container.add_item(Separator(spacing=SeparatorSpacing.small))

    # Add fields
    for field in fields:
        field_text = f"**{field['name']}**\n{field['value']}"
        container.add_item(TextDisplay(field_text))

    # Add footer if present
    if footer:
        container.add_item(Separator(spacing=SeparatorSpacing.small))
        container.add_item(TextDisplay(f"*{footer}*"))

    view.add_item(container)
    return view


def create_section_with_thumbnail(
    title: str,
    thumbnail_url: str,
    description: Optional[str] = None,
) -> Section:
    """
    Create a ui.Section with a Thumbnail accessory (image on the right).

    Intended to be added directly to a Container via container.add_item().

    Args:
        title: Primary text (supports markdown)
        thumbnail_url: URL of the image to show as thumbnail
        description: Optional secondary text below the title

    Returns:
        Section with Thumbnail accessory
    """
    items = [TextDisplay(title)]
    if description:
        items.append(TextDisplay(description))
    return Section(*items, accessory=Thumbnail(media=thumbnail_url))


def _violation_links(locale: str) -> "discord.ui.ActionRow":
    """The two links a sanctioned subject needs: the detail, and the way to
    contest it. Same pair everywhere so the exit is always in the same place."""
    from utils.i18n import t

    row = discord.ui.ActionRow()
    row.add_item(discord.ui.Button(
        label=t("global_sanctions.notice.button_details", locale=locale),
        url="https://moddy.app/violations",
        style=discord.ButtonStyle.link
    ))
    row.add_item(discord.ui.Button(
        label=t("global_sanctions.notice.button_appeal", locale=locale),
        url="https://moddy.app/support",
        style=discord.ButtonStyle.link
    ))
    return row


def create_suspension_message(locale: str = "en-US", *, guild: bool = False) -> LayoutView:
    """
    Build the "no access to Moddy" panel shown to a suspended subject.

    A suspension is the heaviest global sanction (a ``ban`` sanction on a
    ``global`` case — see ``utils/global_sanctions.py``). It can target the
    user themselves or the server they are acting in, hence ``guild``.

    Args:
        locale: Discord locale of the viewer
        guild: True when the *server* is suspended, not the user

    Returns:
        LayoutView with the suspension notice and an appeal button
    """
    from utils.i18n import t

    suffix = "guild" if guild else "user"

    view = LayoutView()
    container = Container(accent_colour=discord.Colour(0xED4245))
    container.add_item(TextDisplay(
        f"### {EMOJIS['undone']} {t(f'global_sanctions.suspended.{suffix}.title', locale=locale)}\n"
        f"{t(f'global_sanctions.suspended.{suffix}.description', locale=locale)}\n"
        f"-# {t('global_sanctions.suspended.appeal_hint', locale=locale)}"
    ))
    view.add_item(container)

    view.add_item(_violation_links(locale))

    return view


def create_limited_message(locale: str = "en-US", *, guild: bool = False) -> LayoutView:
    """
    Build the "reduced service" panel shown to a limited subject.

    A limitation is a ``restrict`` sanction on a ``global`` case: premium is
    off, no **new** module can be configured, and the automod AI stops running.

    Args:
        locale: Discord locale of the viewer
        guild: True when the *server* is limited, not the user
    """
    from utils.i18n import t

    suffix = "guild" if guild else "user"

    view = LayoutView()
    container = Container(accent_colour=discord.Colour(0xF28500))
    container.add_item(TextDisplay(
        f"### {EMOJIS['warning']} {t(f'global_sanctions.limited.{suffix}.title', locale=locale)}\n"
        f"{t(f'global_sanctions.limited.{suffix}.description', locale=locale)}\n"
        f"-# {t('global_sanctions.limited.appeal_hint', locale=locale)}"
    ))
    view.add_item(container)

    view.add_item(_violation_links(locale))

    return view
