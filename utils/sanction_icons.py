"""The icons of the sanctions and of their status, everywhere in the bot.

- ``icon(action)``: one white shape per sanction, from the server-log icons, at the
  size of Moddy's other icons, with a ``_dark`` twin for the light theme.
- ``case_status_icon`` / ``sanction_status_icon``: a small coloured status in the
  style of an issue tracker. A temporary sanction fills up as its time goes by.

Uploaded to the app from ``assets/emojis/sanctions``; until then, or if Discord
refuses, the usual icons are used. A redrawn icon needs a new name: an uploaded one
is never replaced. Read them when the message is built, never at import time.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Dict

from utils import emojis
from utils.app_emojis import AppEmojis

#: Sanction action -> icon. ``revoke_access`` keeps its usual icon.
NAMES = {action: f"sanction_{action}" for action in ("warn", "mute", "kick", "ban", "restrict")}
#: Other names of the same sanctions.
_SAME = {"timeout": "mute"}

#: Status -> what is shown until the icon is uploaded.
STATUS: Dict[str, str] = {
    "case_open": emojis.GREEN_STATUS,
    "case_closed": emojis.RED_STATUS,
    "sanction_active": emojis.GREEN_STATUS,        # no end date
    "sanction_active_25": emojis.GREEN_STATUS,     # a quarter of its time has gone
    "sanction_active_50": emojis.GREEN_STATUS,
    "sanction_active_75": emojis.GREEN_STATUS,
    "sanction_expired": emojis.RED_STATUS,
    "sanction_revoked": emojis.RED_STATUS,
}


def use(found: Callable[[str], object]) -> None:
    """Put the uploaded icons in place, ``found`` giving the emoji of a name (or ``None``)."""
    for action, name in NAMES.items():
        white, dark = found(name), found(f"{name}_dark")
        if white is None:
            continue
        # Changed in place: every screen reads this one dictionary.
        emojis.SANCTION_ACTION_EMOJIS[action] = str(white)
        if dark is not None:
            emojis.LIGHT_TO_DARK[white.id] = (dark.name, dark.id)
    for name in STATUS:
        status = found(name)
        if status is not None:
            STATUS[name] = str(status)


async def load(bot) -> None:
    """Upload the missing ones. Never raises."""
    names = [*STATUS, *NAMES.values(), *(f"{name}_dark" for name in NAMES.values())]
    app = AppEmojis(bot, "sanctions", names)
    uploaded = {name: await app.get(name) for name in names}
    use(uploaded.get)


def icon(action: str) -> str:
    """The icon of a sanction (``warn``, ``mute`` / ``timeout``, ``kick``, ``ban``…)."""
    return emojis.SANCTION_ACTION_EMOJIS.get(_SAME.get(action, action), emojis.SANCTION_ACTION_EMOJI_DEFAULT)


def case_status_icon(status: str) -> str:
    """Half-filled while the case is open, ticked once closed."""
    return STATUS["case_open" if status == "open" else "case_closed"]


def sanction_status_icon(sanction) -> str:
    """Green while it applies (filling up until its end date), grey once over."""
    if not sanction.is_active:
        return STATUS[f"sanction_{sanction.status.value}"]
    start, end = sanction.created_at, sanction.expires_at
    if start is None or end is None or end <= start:
        return STATUS["sanction_active"]
    gone = (datetime.now(timezone.utc) - start) / (end - start)
    return STATUS[f"sanction_active_{min(3, max(1, round(gone * 4))) * 25}"]
