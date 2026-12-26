"""The appeals of a case, for every screen that shows one.

A case can carry two kinds of appeals: those of an automod sanction
(``case_appeals``) and those of a manual sanction (``sanction_appeals``, sent
from the website). ``/cases``, ``/mycases``, ``!case`` and ``/mod case view`` show
them the same way, through this file.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

import discord

from utils import emojis
from utils.i18n import t
from utils.moderation_cases import CaseEvent, EventType

logger = logging.getLogger("moddy.case_appeals")

_P = "commands.cases.appeals"
#: What a filter offers ("transformed" and "cancelled" stay readable in a case).
FILTER_STATUSES = ("pending", "accepted", "refused")
#: How many appeals a case screen shows (a refused one can be sent again monthly).
MAX_SHOWN = 3
MAX_REASON = 300

_ICONS = {"pending": emojis.PENDING, "accepted": emojis.DONE, "refused": emojis.UNDONE}


def is_appeal_event(event: CaseEvent) -> bool:
    """The timeline keeps an appeal as a ``comment``, which nobody wrote."""
    return (event.type == EventType.COMMENT
            and str((event.payload or {}).get("kind") or "").startswith("appeal_"))


async def load_case_appeals(bot, case_id: str) -> List[Dict[str, Any]]:
    """Newest first. A failure costs the section, never the case."""
    try:
        return await bot.db.list_case_appeal_summaries(case_id)
    except Exception as exc:
        logger.warning("Could not load the appeals of case %s: %s", case_id, exc)
        return []


def _stamp(value: Optional[datetime], style: str = "R") -> str:
    return f"<t:{int(value.timestamp())}:{style}>" if value else "—"


def status_label(status: str, locale: str) -> str:
    return t(f"{_P}.status.{status}", locale=locale)


def list_tag(status: Optional[str], locale: str) -> str:
    """Suffix of a case in a list: `` • Appeal pending``, or nothing."""
    return f" • {status_label(status, locale)}" if status else ""


def _block(appeal: Dict[str, Any], locale: str, *, staff: bool) -> str:
    status = appeal["status"]
    icon = _ICONS.get(status)
    lines = [f"{icon + ' ' if icon else ''}**{status_label(status, locale)}** • "
             f"{_stamp(appeal.get('decided_at') or appeal.get('submitted_at'))}"]
    details = []
    if staff and appeal.get("decided_by"):
        details.append(t(f"{_P}.decided_by", locale=locale, user=f"<@{appeal['decided_by']}>"))
    if staff and appeal.get("thread_id"):
        url = f"https://discord.com/channels/{appeal['guild_id']}/{appeal['thread_id']}"
        details.append(f"[{t(f'{_P}.open_post', locale=locale)}]({url})")
    again = appeal.get("next_appeal_at")
    if status == "refused" and again and again > discord.utils.utcnow():
        details.append(t(f"{_P}.next", locale=locale, date=_stamp(again, "D")))
    if details:
        lines.append(f"-# {' • '.join(details)}")
    reason = " ".join((appeal.get("reason") or "").split())
    # The note of an automod reviewer is internal; the reason of a refusal is
    # written for the member and already shown on their appeal page.
    if reason and (staff or appeal["source"] == "server"):
        if len(reason) > MAX_REASON:
            reason = reason[:MAX_REASON - 1] + "…"
        lines.append(f"> {discord.utils.escape_markdown(reason)}")
    return "\n".join(lines)


def appeals_text(appeals: List[Dict[str, Any]], locale: str, *, staff: bool) -> Optional[str]:
    """One text for the whole section (a case screen has a component budget)."""
    if not appeals:
        return None
    blocks = [f"**{t(f'{_P}.title', locale=locale)}**"]
    blocks += [_block(a, locale, staff=staff) for a in appeals[:MAX_SHOWN]]
    hidden = len(appeals) - MAX_SHOWN
    if hidden > 0:
        blocks.append(f"-# {t('commands.cases.browser.more_items', locale=locale, count=hidden)}")
    return "\n".join(blocks)


def event_text(event: CaseEvent, locale: str) -> str:
    """The timeline line of an appeal event (see :func:`is_appeal_event`)."""
    payload = event.payload or {}
    kind = payload.get("kind")
    status = payload.get("status") if kind == "appeal_decision" else {
        "appeal_accepted": "accepted", "appeal_refused": "refused"}.get(kind)
    if status:
        return status_label(status, locale)
    return t(f"{_P}.sent", locale=locale)
