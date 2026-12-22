"""The level card of ``/level``, and what every member card needs."""

from __future__ import annotations

import asyncio
import io
import logging
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord import ui

from economy.money import number
from levels import card
from utils.emojis import format_verification_badge, get_user_verification_badge
from utils.i18n import t

logger = logging.getLogger("moddy.utils.levels_views")

CARD_NAME = "level.png"
AVATAR_TIMEOUT_S = 4.0


# --------------------------------------------------------------------------- #
# /level
# --------------------------------------------------------------------------- #

def level_texts(info: Dict[str, Any], locale: str, show=("rank", "total_xp")) -> Tuple[List[card.Stat], str, str]:
    """``(figures, line under them, alt text of the picture)``."""
    here, rank = info["progress"], info["rank"]
    label = lambda key: t(f"commands.levels.card.{key}", locale=locale)  # noqa: E731
    stats = [card.Stat(label("level"), str(here.level))]
    if rank and "rank" in show:
        stats.append(card.Stat(label("rank"), f"#{number(rank)}",
                               card.MEDALS.get(rank, (255, 255, 255))))
    if "total_xp" in show:
        stats.append(card.Stat(label("total"), number(info["xp"])))
    if info["at_max"]:
        footer = label("max")
    else:
        footer = t("commands.levels.card.xp", locale=locale, current=number(here.current),
                   needed=number(here.needed), next=here.level + 1)
    alt = ", ".join([f"{stat.label} {stat.value}" for stat in stats] + [footer])
    return stats, footer, alt


async def read_background(bot, guild_id: int, config: Dict[str, Any]) -> Optional[bytes]:
    """The server's own picture, when ``config`` puts it behind the cards."""
    if config["card_background"] != "image":
        return None
    try:
        return await bot.db.levels.get_card_image(guild_id)
    except Exception as exc:  # noqa: BLE001 - drawn with the avatar instead
        logger.warning("No card background for %s: %s", guild_id, exc)
        return None


async def read_avatar(member: discord.Member) -> Optional[bytes]:
    try:
        return await asyncio.wait_for(
            member.display_avatar.replace(size=512, static_format="png", format="png").read(),
            timeout=AVATAR_TIMEOUT_S)
    except (discord.DiscordException, asyncio.TimeoutError, OSError) as exc:
        logger.debug("No avatar for the card of %s: %r", member.id, exc)
        return None


async def draw_level(bot, member: discord.Member, info: Dict[str, Any], config: Dict[str, Any],
                     locale: str) -> bytes:
    """The card of ``member``, in the style the server chose (``card_*`` of the
    normalized Levels config)."""
    background = await read_background(bot, member.guild.id, config)
    avatar = await read_avatar(member)
    show = config["card_show"]
    stats, footer, _ = level_texts(info, locale, show)
    ratio = 1.0 if info["at_max"] else info["progress"].ratio
    # Rounded down: "100 %" is for a finished level only.
    percent = t("commands.levels.card.percent", locale=locale, value=int(ratio * 100))
    # The server's colour, else the member's role colour, else one the card
    # takes from the picture.
    role = getattr(member, "color", None)
    color = (discord.Colour(config["card_color"]) if config["card_color"] is not None
             else role if role and role.value else None)
    return await asyncio.to_thread(
        card.render, name=member.display_name, username=member.name, stats=stats, ratio=ratio,
        badge=percent, footer=footer, avatar=avatar, show_username="username" in show,
        accent=color.to_rgb() if color else None, background=background,
        shade=config["card_shade"], plain=config["card_background"] == "color")


async def member_badge(bot, member: discord.Member) -> str:
    """The verification badge written after a name, or nothing."""
    try:
        row = await bot.db.get_user(member.id) or {}
    except Exception as exc:  # noqa: BLE001 - a badge never costs the card
        logger.debug("No badge for %s: %s", member.id, exc)
        return ""
    badge, _, _ = get_user_verification_badge(
        {"public_flags": member.public_flags.value}, row.get("attributes") or {},
        (row.get("data") or {}).get("verification") or {})
    return format_verification_badge(badge)


def level_file(png: bytes) -> discord.File:
    return discord.File(io.BytesIO(png), filename=CARD_NAME)


def build_level_view(member: discord.Member, info: Dict[str, Any], locale: str, *,
                     badge: str = "") -> ui.LayoutView:
    """The picture, sent with :func:`level_file`. The name is on it; a verified
    member also gets it as text, where the badge can be shown."""
    view = ui.LayoutView(timeout=None)
    container = ui.Container()
    if badge:
        name = discord.utils.escape_markdown(member.display_name)
        container.add_item(ui.TextDisplay(f"**{name}**{badge}"))
    container.add_item(ui.MediaGallery(discord.MediaGalleryItem(
        f"attachment://{CARD_NAME}", description=level_texts(info, locale)[2])))
    view.add_item(container)
    return view
