"""Cards of the counting game: a posted number, the winner of a week, a
member's scores and the leaderboard with its two periods (persistent).

See docs/features/COUNTING.md.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from config import COLORS
from utils.counting_icons import week_icon
from utils.emojis import FLAG, NUMBERS, TROPHY, USER
from utils.i18n import i18n, t
from utils.tool_card import progress_bar

_P = "modules.counting.messages"

#: Every hundredth number stands out.
HUNDRED = 100
#: The two leaderboards of ``/counting``.
PERIODS = ("total", "week")

_NO_PING = discord.AllowedMentions.none()


def _tb(locale: str, key: str, **values) -> str:
    return t(f"commands.counting.{key}", locale=locale, **values)


def _plain(*items: ui.Item, accent: str = "primary") -> ui.LayoutView:
    """A card with nothing to click."""
    container = ui.Container(accent_colour=discord.Colour(COLORS[accent]))
    for item in items:
        container.add_item(item)
    view = ui.LayoutView(timeout=1)
    view.add_item(container)
    return view


def count_view(locale: str, *, user_id: int, number: int,
               goal: Optional[int] = None) -> ui.LayoutView:
    """A right number, posted again by Moddy under the member's name."""
    reached = bool(goal) and number == goal
    hundred = number % HUNDRED == 0
    icon = FLAG if reached else TROPHY if hundred else NUMBERS
    blocks = [ui.TextDisplay(f"### {icon} `{number}`\n-# {USER} <@{user_id}>")]
    if reached:
        blocks.append(ui.TextDisplay(t(f"{_P}.goal_reached", locale=locale, goal=goal)))
    return _plain(*blocks, accent="success" if reached else "warning" if hundred else "primary")


def week_winner_view(locale: str, *, user_id: int, count: int,
                     role_id: Optional[int] = None) -> ui.LayoutView:
    """Posted in the counting channel on Monday. ``role_id``: the role given."""
    blocks = [
        ui.TextDisplay(f"### {TROPHY} {t(f'{_P}.week_title', locale=locale)}"),
        ui.TextDisplay(t(f"{_P}.week_body" + ("_one" if count == 1 else ""), locale=locale,
                         user=f"<@{user_id}>", count=count)),
    ]
    if role_id:
        blocks.append(ui.TextDisplay(
            "-# " + t(f"{_P}.week_role", locale=locale, role=f"<@&{role_id}>")))
    return _plain(*blocks, accent="warning")


def _score(locale: str, score: Dict[str, Optional[int]]) -> str:
    """``> `12` numbers · `#3```, or that nothing was counted."""
    if not score["rank"]:
        return "> " + _tb(locale, "member_none")
    key = "member_score_one" if score["count"] == 1 else "member_score"
    return "> " + _tb(locale, key, count=score["count"], rank=score["rank"])


def member_view(locale: str, *, member_id: int, member: Dict[str, Optional[int]],
                week: Dict[str, Optional[int]], milestone: Optional[Dict[str, int]] = None,
                avatar_url: Optional[str] = None) -> ui.LayoutView:
    """``/counting member:``: one member's scores."""
    head = [ui.TextDisplay(f"### {NUMBERS} {_tb(locale, 'member_title')}"),
            ui.TextDisplay(f"<@{member_id}>")]
    blocks: List[ui.Item] = ([ui.Section(*head, accessory=ui.Thumbnail(avatar_url))]
                             if avatar_url else head)
    blocks.append(ui.Separator(spacing=discord.SeparatorSpacing.small))
    blocks.append(ui.TextDisplay(f"**{_tb(locale, 'total')}**\n{_score(locale, member)}"))
    blocks.append(ui.TextDisplay(f"{week_icon()}**{_tb(locale, 'week')}**\n{_score(locale, week)}"))
    if milestone:
        count = member["count"] or 0
        blocks.append(ui.Separator(spacing=discord.SeparatorSpacing.small))
        blocks.append(ui.TextDisplay(
            f"**{_tb(locale, 'next_milestone')}** <@&{milestone['role_id']}>\n"
            f"{progress_bar(count, milestone['count'])} `{count}/{milestone['count']}`"))
    return _plain(*blocks)


def _goal_block(locale: str, current: int, goal: int) -> str:
    title = f"{FLAG} **{_tb(locale, 'goal_title')}**"
    if current >= goal:
        return f"{title}\n> {_tb(locale, 'goal_done', goal=goal)}"
    # Rounded down: never "100 %" before the number is written.
    return (f"{title}\n{progress_bar(current, goal)} `{current * 100 // goal} %`\n"
            f"-# {_tb(locale, 'goal_progress', current=current, goal=goal)}")


def next_monday(week) -> int:
    """When the weekly leaderboard starts again, as a Discord timestamp."""
    return int(datetime.combine(week + timedelta(days=7), time.min, timezone.utc).timestamp())


class CountingBoardButton(
    ui.DynamicItem[ui.Button],
    template=r"moddy:counting:board:(?P<period>total|week):(?P<owner>[0-9]+)",
):
    """Shows the other period. Whoever ran the command switches it for everyone;
    anyone else gets their own copy, privately."""

    def __init__(self, period: str, owner_id: int, *, locale: str = "en-US",
                 disabled: bool = False):
        super().__init__(ui.Button(
            label=_tb(locale, period), style=discord.ButtonStyle.secondary, disabled=disabled,
            custom_id=f"moddy:counting:board:{period}:{owner_id}"))
        self.period, self.owner_id = period, owner_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: "re.Match"):
        return cls(match["period"], int(match["owner"]))

    async def callback(self, interaction: discord.Interaction):
        mine = interaction.user.id == self.owner_id
        if mine:
            await interaction.response.defer()
        else:
            await interaction.response.defer(ephemeral=True, thinking=True)
        ok, view = await load_board(interaction, self.period)
        if mine and ok:
            await interaction.edit_original_response(view=view, allowed_mentions=_NO_PING)
        else:
            await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=_NO_PING)


class CountingBoardView(BaseView):
    """The leaderboard of ``/counting``. Persistent through its buttons."""

    __persistent__ = True

    def __init__(self, board: Optional[Dict[str, Any]] = None, owner_id: int = 0,
                 locale: str = "en-US", *, server: str = "", icon_url: Optional[str] = None):
        super().__init__()  # timeout=None
        if board is None:
            return  # registration shell: the buttons are dynamic items
        period, current = board["period"], board["state"]["current"]

        def line(rank: int, who: int, count: int) -> str:
            return _tb(locale, "line_one" if count == 1 else "line", rank=rank,
                       member=f"<@{who}>", count=count)

        container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
        head = [ui.TextDisplay(f"### {NUMBERS} {_tb(locale, 'title', server=server)}"),
                ui.TextDisplay(f"{_tb(locale, 'reached', number=current)}\n"
                               f"{_tb(locale, 'participants', count=board['participants'])}")]
        if icon_url:
            container.add_item(ui.Section(*head, accessory=ui.Thumbnail(icon_url)))
        else:
            for part in head:
                container.add_item(part)
        if board.get("goal"):
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(ui.TextDisplay(_goal_block(locale, current, board["goal"])))

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        ranking = f"**{_tb(locale, period)}**"
        if period == "week":
            ranking = week_icon() + ranking + " · " + _tb(locale, "week_reset",
                                   time=f"<t:{next_monday(board['week'])}:R>")
        lines = "\n".join(line(rank, row["user_id"], row["count"])
                          for rank, row in enumerate(board["top"], start=1))
        empty = _tb(locale, "week_empty" if period == "week" else "empty")
        container.add_item(ui.TextDisplay(f"{ranking}\n{lines or empty}"))

        member = board["member"]
        own = (line(member["rank"], owner_id, member["count"]) if member["rank"]
               else _tb(locale, "you_none"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay("-# " + _tb(locale, "you", line=own)))
        self.add_item(container)
        self.add_item(ui.ActionRow(*(
            CountingBoardButton(key, owner_id, locale=locale, disabled=key == period)
            for key in PERIODS)))

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: anyone; the owner switches the message, others get a copy."""
        bot.add_dynamic_items(CountingBoardButton)


def board_view(locale: str, board: Dict[str, Any], owner_id: int, *, server: str,
               icon_url: Optional[str] = None) -> ui.LayoutView:
    return CountingBoardView(board, owner_id, locale, server=server, icon_url=icon_url)


async def load_board(interaction: discord.Interaction, period: str = "total"):
    """``(ok, message)``: a leaderboard, or why there is none."""
    from actions.adapters.slash import result_view, run_interaction

    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "counting.show", period=period)
    if not result.ok:
        return False, result_view(result, locale)
    guild = interaction.guild
    return True, board_view(locale, result.native, interaction.user.id, server=guild.name,
                            icon_url=guild.icon.url if guild.icon else None)
