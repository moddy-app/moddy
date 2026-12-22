"""``/leaderboard``: levels or money, one message with arrows (persistent)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord import ui

from cogs.error_handler import BaseView
from config import COLORS
from economy.money import Currency, currency_of, number
from utils.emojis import BACK, LEADERBOARD, NEXT, SAVINGS, TROPHY
from utils.i18n import i18n, t

#: What a leaderboard ranks: the module it belongs to.
KINDS = ("levels", "economy")


async def active_kinds(bot, guild_id: int) -> List[str]:
    """The leaderboards this server has."""
    found = []
    for kind in KINDS:
        module = await bot.module_manager.get_module_instance(guild_id, kind)
        if module is not None and module.enabled:
            found.append(kind)
    return found


async def load(interaction: discord.Interaction, kind: str, page: int = 1
               ) -> Tuple[bool, ui.LayoutView]:
    """``(ok, message)``: a page of the leaderboard, or why there is none."""
    from actions.adapters.slash import result_view, run_interaction

    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, f"{kind}.leaderboard", page=max(1, page))
    if not result.ok:
        return False, result_view(result, locale)
    board = result.native
    currency = (await currency_of(interaction.client, board["config"], locale)
                if kind == "economy" else None)
    others = [k for k in await active_kinds(interaction.client, interaction.guild_id) if k != kind]
    return True, LeaderboardView(board, interaction.user.id, locale,
                                 kind=kind, currency=currency, others=others)


class LeaderboardButton(
    ui.DynamicItem[ui.Button],
    template=(r"moddy:board:(?P<way>back|next|show):(?P<kind>levels|economy):"
              r"(?P<owner>[0-9]+):(?P<page>[0-9]+)"),
):
    """Turns the page (or shows the other leaderboard). Whoever ran the
    command turns it for everyone; anyone else gets their own copy, privately."""

    ICONS = {"levels": LEADERBOARD, "economy": SAVINGS}

    def __init__(self, way: str, kind: str, owner_id: int, page: int, *,
                 label: Optional[str] = None, disabled: bool = False):
        super().__init__(ui.Button(
            label=label, style=discord.ButtonStyle.secondary, disabled=disabled,
            emoji=discord.PartialEmoji.from_str(
                self.ICONS[kind] if way == "show" else BACK if way == "back" else NEXT),
            custom_id=f"moddy:board:{way}:{kind}:{owner_id}:{page}"))
        self.kind, self.owner_id, self.page = kind, owner_id, page

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: "re.Match"):
        return cls(match["way"], match["kind"], int(match["owner"]), int(match["page"]))

    async def callback(self, interaction: discord.Interaction):
        mine = interaction.user.id == self.owner_id
        if mine:
            await interaction.response.defer()
        else:
            await interaction.response.defer(ephemeral=True, thinking=True)
        ok, view = await load(interaction, self.kind, self.page)
        no_ping = discord.AllowedMentions.none()
        if mine and ok:
            await interaction.edit_original_response(view=view, allowed_mentions=no_ping)
        else:
            await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=no_ping)


class LeaderboardView(BaseView):
    """One page of a leaderboard. Persistent through its buttons."""

    __persistent__ = True

    def __init__(self, board: Optional[Dict[str, Any]] = None, owner_id: int = 0,
                 locale: str = "en-US", *, kind: str = "levels",
                 currency: Optional[Currency] = None, others: Optional[List[str]] = None):
        super().__init__()  # timeout=None
        if board is None:
            return  # registration shell: the buttons are dynamic items
        tb = lambda key, **kw: t(f"commands.leaderboard.{key}", locale=locale, **kw)  # noqa: E731

        def line(row: Dict[str, Any]) -> str:
            who = {"rank": row["rank"], "member": f"<@{row['member_id']}>"}
            if kind == "economy":
                return tb("economy.line", **who, amount=currency.amount(row["balance"]))
            level = f"`{row['level']}`"
            if row.get("level_name"):
                level += f" · {discord.utils.escape_markdown(row['level_name'])}"
            return tb("levels.line", **who, level=level, xp=f"`{number(row['xp'])}`")

        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
        container.add_item(ui.TextDisplay(f"### {TROPHY} {tb(f'{kind}.title')}"))
        container.add_item(ui.TextDisplay(
            "\n".join(map(line, board["rows"])) or tb(f"{kind}.empty")))
        if board["own_rank"]:
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(ui.TextDisplay(
                "-# " + tb("own_rank", rank=f"`#{board['own_rank']}`")))
        self.add_item(container)

        buttons: List[ui.Item] = []
        page, pages = board["page"], board["pages"]
        if pages > 1:
            buttons += [
                LeaderboardButton("back", kind, owner_id, page - 1, disabled=page <= 1),
                # The page indicator, disabled by design.
                ui.Button(label=f"{page}/{pages}", disabled=True,
                          style=discord.ButtonStyle.secondary,
                          custom_id="moddy:board:indicator"),
                LeaderboardButton("next", kind, owner_id, page + 1, disabled=page >= pages)]
        buttons += [LeaderboardButton("show", other, owner_id, 1, label=tb(f"{other}.button"))
                    for other in others or ()]
        if buttons:
            self.add_item(ui.ActionRow(*buttons))

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(LeaderboardButton)
