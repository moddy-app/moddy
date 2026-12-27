"""The DM sent to someone who has just joined the Moddy Team.

Sent once on the way in (``m.rank`` or the member panel), not when roles change.
Its button opens their page on moddy.app/team (``staff/commands/team/page.py``).
"""

from __future__ import annotations

import logging
from typing import List

from discord import ui

from cogs.error_handler import BaseView
from notifications.models import ContentAuthor, NotificationContent, NotificationSource
from staff.commands.team.page import StaffPageOpenButton
from staff.framework import badges, design
from staff.framework.context import resolve_message_locale
from utils import emojis
from utils.i18n import t
from utils.staff_role_permissions import BADGE_ONLY_ROLES, get_role_display_name

logger = logging.getLogger("moddy.staff.welcome")


def build(bot, user_id: int, roles: List[str], locale: str):
    """``(view, content)``: the card, and the same words for the other platforms."""
    title = t("staff.welcome.title", locale=locale)
    mention = f"@{getattr(bot.user, 'display_name', 'Moddy')}"
    held = " · ".join(f"{badges.role_badge(r)} **{get_role_display_name(r, locale)}**".strip()
                      for r in roles)
    paragraphs = [
        t("staff.welcome.intro", locale=locale),
        f"**{t('staff.welcome.roles', locale=locale)}**\n{held}",
        t("staff.welcome.tools", locale=locale, bot=mention),
        t("staff.welcome.page", locale=locale),
    ]
    # Max comes with the TEAM attribute, which badge roles alone do not give.
    if set(roles) - BADGE_ONLY_ROLES:
        paragraphs.insert(2, f"{emojis.MAX_BADGE} {t('staff.welcome.max', locale=locale)}")

    view = BaseView()
    container = design.make_container("primary")
    container.add_item(ui.TextDisplay(design.title_line(emojis.WAVING_HAND, title)))
    for text in paragraphs:
        container.add_item(ui.TextDisplay(text))
    container.add_item(ui.ActionRow(StaffPageOpenButton(user_id, locale=locale)))
    view.add_item(container)

    content = NotificationContent(
        title=title, body="\n\n".join(paragraphs), icon=emojis.WAVING_HAND,
        accent_color=0x3661FF, template_id="staff.welcome")
    return view, content


async def welcome_staff_member(bot, user_id: int, roles: List[str], actor_id: int) -> None:
    """Send it. Never raises: the person is already in the team."""
    try:
        user = bot.get_user(user_id) or await bot.fetch_user(user_id)
        locale = resolve_message_locale(bot, user_id, None)
        view, content = build(bot, user_id, roles, locale)
        await bot.notifications.send_dm(
            user, content=content, view=view, locale=locale,
            source=NotificationSource.service(
                "moddy_team", author=ContentAuthor.MODDY, actor_id=actor_id))
    except Exception as exc:  # noqa: BLE001 - closed DMs or no service: the rank stands
        logger.info("Welcome DM to %s not sent: %s", user_id, exc)
