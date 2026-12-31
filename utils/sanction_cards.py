"""The moderator's confirmation card, shared by the slash and ``!`` sanctions.

``/ban``, ``/kick``, ``/mute``, ``/warn`` and their text commands answer with
this exact card, so a server sees one look for one thing.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, List, Optional, Sequence

import discord
from discord import ui

from cogs.error_handler import BaseView
from utils import emojis, sanction_icons
from utils.i18n import t

CONFIRM_ACCENT = 0x38B04B
CASE_URL = "https://moddy.app/cases?{ref}"
_NS = "commands.moderation.confirm"


#: Lines under the reason: duration and case here; responsible, expiry, case and
#: "sent by" in the member's DM (``cogs/moderation_commands.py``).
CONFIRM_LINES_AFTER_REASON = 2
DM_LINES_AFTER_REASON = 4


def first_text(view: ui.LayoutView) -> ui.TextDisplay:
    """The text of a sanction card."""
    return next(item for item in view.walk_children() if isinstance(item, ui.TextDisplay))


def _label(line: str) -> str:
    return line.split(":** ", 1)[0] + ":** "


def reason_of(text: str, lines_after: int) -> str:
    """The reason written in the card of one member."""
    return "\n".join(text.split("\n")[1:-lines_after]).split(":** ", 1)[1]


def edited(text: str, lines_after: int, *, reason: Optional[str] = None,
           expiry: Optional[str] = None) -> str:
    """``text`` of a card for one member, with another reason and / or expiry.

    Counts the lines around the reason, which may hold several, so it works
    whatever language the card was written in.
    """
    lines = text.split("\n")
    if expiry is not None:  # the line above the case
        at = -2 if lines_after == CONFIRM_LINES_AFTER_REASON else -3
        lines[at] = _label(lines[at]) + expiry
    if reason is not None:
        lines[1:-lines_after] = [_label(lines[1]) + reason]
    return "\n".join(lines)


def expires_text(expires_at: Optional[datetime], locale: str) -> str:
    """Formatted expiry for the confirmation card."""
    if expires_at is None:
        return t(f"{_NS}.permanent", locale=locale)
    return f"<t:{int(expires_at.timestamp())}:R>"


def case_link(reference: str) -> str:
    return f"[``{reference}``]({CASE_URL.format(ref=reference)})"


def field(name: str, value: str, locale: str) -> str:
    """One quote line: ``> **Reason:** …``. ``name``: reason, duration, case_id."""
    return f"> **{t(f'{_NS}.{name}', locale=locale)}:** {value}"


def confirmation_card(lines: Sequence[str]) -> ui.LayoutView:
    """The green card: a heading line, then quote lines."""
    view = BaseView()
    view.add_item(ui.Container(
        ui.TextDisplay("\n".join(lines)),
        accent_colour=discord.Colour(CONFIRM_ACCENT),
    ))
    return view


def heading(text: str, icon: Optional[str] = None) -> str:
    """The title line: the sanction's own icon, or a check when one is lifted."""
    return f"### {icon or emojis.CHECK} {text}"


def sanction_confirmation(action: str, results: List[Any], reason: str,
                          expires_at: Optional[datetime], locale: str, *,
                          button: Optional[ui.Item] = None) -> ui.LayoutView:
    """``results``: ``{"user", "case"}`` per sanctioned member (``case`` may be None).

    ``button`` goes under the card of a single member.
    """
    action_label = t(f"{_NS}.action_{action}", locale=locale)
    exp_text = expires_text(expires_at, locale)

    if len(results) == 1:
        user, case = results[0]["user"], results[0]["case"]
        mention = getattr(user, "mention", None) or f"<@{user.id}>"
        view = confirmation_card([
            heading(f"{mention} **{action_label}**", sanction_icons.icon(action)),
            field("reason", reason, locale),
            field("duration", exp_text, locale),
            field("case_id", case_link(case["reference"] if case else "N/A"), locale),
        ])
        if button is not None:
            view.add_item(ui.ActionRow(button))
        return view

    lines = [
        heading(f"`{len(results)}` {t(f'{_NS}.users_sanctioned', locale=locale)} **{action_label}**",
                sanction_icons.icon(action)),
        field("reason", reason, locale),
        field("duration", exp_text, locale),
    ]
    for result in results:
        user, case = result["user"], result["case"]
        mention = getattr(user, "mention", None) or f"<@{user.id}>"
        lines.append(f"- {mention} → {case_link(case['reference'] if case else 'N/A')}")
    return confirmation_card(lines)
