"""The icons of the staff modules (Team and Recruitment).

- ``icon(name)``: small coloured statuses in the style of an issue tracker, for what
  happened to someone (promotion, demotion...), an absence, a position, an application;
  and white Material Symbols (Outlined, filled) for the module and the types of questions:
  ``construction``, ``checklist``, ``toggle_on``, ``calendar_month``,
  ``linear_scale``;
- ``chat_ended`` (Material ``comments_disabled``): the button that ends a conversation
  with Brocoli. No icon until it is uploaded.

Uploaded to the app from ``assets/emojis/team``; until then, or if Discord refuses, the
usual icons are used. A redrawn icon needs a new name: an uploaded one is never
replaced. Read them when the message is built, never at import time.
"""

from __future__ import annotations

from typing import Callable, Dict

from utils import emojis
from utils.app_emojis import AppEmojis

#: Coloured, the same on both themes -> what is shown until the icon is uploaded.
STATUS: Dict[str, str] = {
    "team_open": emojis.GREEN_STATUS,
    "team_closed": emojis.RED_STATUS,
    "team_draft": emojis.YELLOW_STATUS,
    "team_pending": emojis.PENDING,
    "team_accepted": emojis.DONE,
    "team_refused": emojis.UNDONE,
    "team_cancelled": emojis.UNDONE,
    "team_ended": emojis.DONE,
    "team_promoted": emojis.DONE,
    "team_demoted": emojis.WARNING,
    "team_added": emojis.ADD,
    "team_removed": emojis.UNDONE,
    "team_dismissed": emojis.UNDONE,
}

#: White, with a ``_dark`` twin for the light theme.
WHITE: Dict[str, str] = {
    "team_tools": emojis.GROUPS,
    "team_conditions": emojis.CHECK,
    "question_choice": emojis.CHECK,
    "question_yes_no": emojis.TOGGLE_ON,
    "question_date": emojis.TIME,
    "question_scale": emojis.STAR,
    "chat_ended": "",
}

#: Already in Moddy's set: the same Material icons, never uploaded twice.
SHARED: Dict[str, str] = {"question_text": emojis.TEXT, "question_number": emojis.NUMBERS,
                          "question_link": emojis.LINK}

#: What happened, or where something stands -> icon.
_NAMES = {
    # rank events
    "hired": "team_added", "post_added": "team_added", "promoted": "team_promoted",
    "demoted": "team_demoted", "post_removed": "team_removed", "dismissed": "team_dismissed",
    # absences and applications
    "pending": "team_pending", "approved": "team_accepted", "accepted": "team_accepted",
    "refused": "team_refused", "cancelled": "team_cancelled", "withdrawn": "team_cancelled",
    "ended": "team_ended", "expired": "team_cancelled",
    # conditions
    "met": "team_accepted", "unmet": "team_refused", "unknown": "team_draft",
    "confirm": "team_accepted",
    # positions
    "open": "team_open", "closed": "team_closed", "draft": "team_draft",
    "tools": "team_tools", "conditions": "team_conditions",
}


def use(found: Callable[[str], object]) -> None:
    """Put the uploaded icons in place, ``found`` giving the emoji of a name (or ``None``)."""
    for name in STATUS:
        emoji = found(name)
        if emoji is not None:
            STATUS[name] = str(emoji)
    for name in WHITE:
        white, dark = found(name), found(f"{name}_dark")
        if white is None:
            continue
        WHITE[name] = str(white)
        if dark is not None:
            emojis.LIGHT_TO_DARK[white.id] = (dark.name, dark.id)
    from modules.staff import StaffModule

    StaffModule.MODULE_EMOJI = WHITE["team_tools"]


async def load(bot) -> None:
    """Upload the missing ones. Never raises."""
    names = [*STATUS, *WHITE, *(f"{name}_dark" for name in WHITE)]
    app = AppEmojis(bot, "team", names)
    uploaded = {name: await app.get(name) for name in names}
    use(uploaded.get)


def icon(name: str) -> str:
    """The icon of an event, a status or a module part (``promoted``, ``pending``,
    ``open``, ``tools``, ``question_date``...)."""
    name = _NAMES.get(name, name)
    return STATUS.get(name) or WHITE.get(name) or SHARED.get(name) or ""
