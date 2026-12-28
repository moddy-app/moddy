"""Cards of the counting game, after Manage's "Infini". Nothing on them is
clicked: no view to persist.

See docs/features/COUNTING.md.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import discord
from discord import ui

from config import COLORS
from utils.emojis import NUMBERS, TROPHY
from utils.i18n import t

_P = "modules.counting.messages"

#: The bar of a number whose author has no coloured role.
NO_COLOUR = 0x36393F
#: Every hundredth number stands out.
HUNDRED = 100


def _view(container: ui.Container) -> ui.LayoutView:
    view = ui.LayoutView(timeout=1)  # no component: nothing to listen to
    view.add_item(container)
    return view


def count_view(locale: str, *, user_id: int, number: int, colour: int = 0) -> ui.LayoutView:
    """A right number, posted again by Moddy under the member's name."""
    hundred = number % HUNDRED == 0
    line = t(f"{_P}.number", locale=locale, user=f"<@{user_id}>", number=number)
    accent = COLORS["warning"] if hundred else (colour or NO_COLOUR)
    container = ui.Container(accent_colour=discord.Colour(accent))
    container.add_item(ui.TextDisplay(f"{TROPHY} {line}" if hundred else line))
    return _view(container)


def board_view(locale: str, *, state: Dict[str, Any], top: List[Dict[str, Any]],
               member: Dict[str, Any], participants: int, user_id: int, now: int,
               server: str, icon_url: Optional[str] = None) -> ui.LayoutView:
    """``/counting``: the leaderboard."""
    tb = lambda key, **kw: t(f"commands.counting.{key}", locale=locale, **kw)  # noqa: E731

    def line(rank: int, who: int, count: int) -> str:
        return tb("line_one" if count == 1 else "line", rank=rank,
                  member=f"<@{who}>", count=count)

    head = [ui.TextDisplay(f"### {NUMBERS} {tb('title', server=server)}"),
            ui.TextDisplay(f"> {tb('participants', count=participants)}\n"
                           f"> {tb('reached', number=state['current'])}")]
    container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
    if icon_url:
        container.add_item(ui.Section(*head, accessory=ui.Thumbnail(icon_url)))
    else:
        for part in head:
            container.add_item(part)

    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.large))
    if top:
        lines = "\n".join(line(rank, row["user_id"], row["count"])
                          for rank, row in enumerate(top, start=1))
        container.add_item(ui.TextDisplay(f"**{tb('top', count=len(top))}**\n\n{lines}"))
    else:
        container.add_item(ui.TextDisplay(tb("empty")))

    own = (line(member["rank"], user_id, member["count"]) if member["rank"]
           else tb("you_none"))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    container.add_item(ui.TextDisplay(f"**{tb('you')}**\n> {own}"))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    container.add_item(ui.TextDisplay(
        f"-# {tb('requested', user=f'<@{user_id}>')} • <t:{now}:R>"))
    return _view(container)
