"""Cards of the Levels module: the level card and the leaderboard (persistent pages)."""

from __future__ import annotations

import asyncio
import io
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord import ui

from cogs.error_handler import BaseView
from config import COLORS
from levels import card
from utils.emojis import BACK, NEXT
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.utils.levels_views")

CARD_NAME = "level.png"
AVATAR_TIMEOUT_S = 4.0


def number(value: int) -> str:
    """``12 480``: thousands apart, readable in every language."""
    return f"{value:,}".replace(",", " ")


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


async def draw_level(bot, member: discord.Member, info: Dict[str, Any], config: Dict[str, Any],
                     locale: str) -> bytes:
    """The card of ``member``, in the style the server chose (``card_*`` of the
    normalized Levels config)."""
    background = None
    if config["card_background"] == "image":
        try:
            background = await bot.db.levels.get_card_image(member.guild.id)
        except Exception as exc:  # noqa: BLE001 - drawn with the avatar instead
            logger.warning("No card background for %s: %s", member.guild.id, exc)
    try:
        avatar: Optional[bytes] = await asyncio.wait_for(
            member.display_avatar.replace(size=512, static_format="png", format="png").read(),
            timeout=AVATAR_TIMEOUT_S)
    except (discord.DiscordException, asyncio.TimeoutError, OSError) as exc:
        logger.debug("No avatar for the level card of %s: %r", member.id, exc)
        avatar = None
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


# --------------------------------------------------------------------------- #
# /leaderboard
# --------------------------------------------------------------------------- #

class LeaderboardPageButton(
    ui.DynamicItem[ui.Button],
    template=r"moddy:levels:board:(?P<way>back|next):(?P<owner>[0-9]+):(?P<page>[0-9]+)",
):
    """Turns the page. Whoever ran the command turns it for everyone; anyone
    else gets their own copy, privately."""

    def __init__(self, way: str, owner_id: int, page: int, *, disabled: bool = False,
                 locale: str = "en-US"):
        super().__init__(ui.Button(
            label=t(f"commands.levels.board.{way}", locale=locale),
            emoji=discord.PartialEmoji.from_str(BACK if way == "back" else NEXT),
            style=discord.ButtonStyle.secondary, disabled=disabled,
            custom_id=f"moddy:levels:board:{way}:{owner_id}:{page}"))
        self.owner_id, self.page = owner_id, page

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: "re.Match"):
        return cls(match["way"], int(match["owner"]), int(match["page"]))

    async def callback(self, interaction: discord.Interaction):
        from actions.adapters.slash import result_view, run_interaction

        locale = i18n.get_user_locale(interaction)
        mine = interaction.user.id == self.owner_id
        if mine:
            await interaction.response.defer()
        else:
            await interaction.response.defer(ephemeral=True, thinking=True)
        result = await run_interaction(interaction, "levels.leaderboard", page=max(1, self.page))
        if not result.ok:
            await interaction.followup.send(view=result_view(result, locale), ephemeral=True)
            return
        view = LeaderboardView(result.native, interaction.user.id, interaction.guild.name, locale)
        no_ping = discord.AllowedMentions.none()
        if mine:
            await interaction.edit_original_response(view=view, allowed_mentions=no_ping)
        else:
            await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=no_ping)


class LeaderboardView(BaseView):
    """One page of the server's levels. Persistent through its page buttons."""

    __persistent__ = True

    def __init__(self, board: Optional[Dict[str, Any]] = None, owner_id: int = 0,
                 guild_name: str = "", locale: str = "en-US"):
        super().__init__()  # timeout=None
        if board is None:
            return  # registration shell: the buttons are dynamic items
        tb = lambda key, **kw: t(f"commands.levels.board.{key}", locale=locale, **kw)  # noqa: E731
        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
        container.add_item(ui.TextDisplay(f"### {tb('title')}\n-# {guild_name}"))
        if not board["rows"]:
            container.add_item(ui.TextDisplay(tb("empty")))
            self.add_item(container)
            return
        container.add_item(ui.TextDisplay("\n".join(
            tb("line", rank=row["rank"], member=f"<@{row['member_id']}>",
               level=f"`{row['level']}`", xp=f"`{number(row['xp'])}`")
            for row in board["rows"])))
        footer = tb("page", page=f"`{board['page']}`", pages=f"`{board['pages']}`")
        if board["own_rank"]:
            footer = tb("own_rank", rank=f"`#{board['own_rank']}`") + " · " + footer
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(f"-# {footer}"))
        self.add_item(container)
        if board["pages"] > 1:
            page = board["page"]
            self.add_item(ui.ActionRow(
                LeaderboardPageButton("back", owner_id, page - 1, disabled=page <= 1,
                                      locale=locale),
                LeaderboardPageButton("next", owner_id, page + 1,
                                      disabled=page >= board["pages"], locale=locale)))

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(LeaderboardPageButton)
