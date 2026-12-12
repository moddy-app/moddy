"""Shared helpers for the ``/mod shades`` sub-group (PLAN §8.7 a, a bis)."""

from __future__ import annotations

import logging
from typing import List, Optional

from utils.i18n import t

logger = logging.getLogger("moddy.staff.shades")

GROUP = "shades"
GROUP_DESCRIPTION = "Shades: team blocks and AI suspensions"
# Blocks across every shade and AI suspensions of a whole server: a
# fine-grained node on top of the Moderator role.
PERMISSION = "shades_manage"

#: Longest timed block / suspension (longer, or empty → permanent).
MAX_DURATION_S = 365 * 86400
#: Server admins notified of a suspension (owner first).
MAX_NOTIFIED_ADMINS = 5


def parse_duration_option(text: Optional[str]):
    """Seconds, None (permanent) or False (unreadable)."""
    if not text or not str(text).strip():
        return None
    from automod.actions import parse_duration

    seconds = parse_duration(str(text))
    if not seconds or seconds < 60 or seconds > MAX_DURATION_S:
        return False
    return seconds


def duration_label(seconds: Optional[int], locale: str) -> str:
    if not seconds:
        return t("staff.mod.shades.permanent", locale=locale)
    from automod.actions import format_duration

    return format_duration(seconds, locale)


def _admins(guild) -> List[object]:
    people, seen = [], set()
    owner = getattr(guild, "owner", None)
    if owner is not None:
        people.append(owner)
        seen.add(owner.id)
    for member in getattr(guild, "members", []) or []:
        if len(people) >= MAX_NOTIFIED_ADMINS:
            break
        if member.bot or member.id in seen:
            continue
        if member.guild_permissions.administrator:
            people.append(member)
            seen.add(member.id)
    return people


async def notify_admins(bot, guild, *, suspended: bool, actor_id: int,
                        duration_s: Optional[int] = None) -> int:
    """Tell the server's admins, through the notification system (rule 11).

    The source is the Moddy team (``NotificationSource.official("moddy_team")``,
    an official service: no new service needed).
    Returns how many DMs were delivered. Never raises.
    """
    service = getattr(bot, "notifications", None)
    if service is None or guild is None:
        return 0
    from notifications.models import NotificationContent, NotificationSource
    from utils.emojis import MODDY_SQUARE_MIN
    from utils.guild_language import guild_locale

    try:
        locale = await guild_locale(bot, guild)
    except Exception:  # noqa: BLE001
        locale = "en-US"
    key = "suspended" if suspended else "unsuspended"
    delivered = 0
    for admin in _admins(guild):
        try:
            result = await service.send_dm(
                admin,
                content=NotificationContent(
                    title=t(f"shades.notify.{key}.title", locale=locale),
                    body=t(f"shades.notify.{key}.body", locale=locale, guild="{guild}",
                           duration="{duration}"),
                    icon=MODDY_SQUARE_MIN,
                    accent_color=0xED4245 if suspended else 0x57F287,
                    footer=t("shades.notify.footer", locale=locale),
                    template_id=f"shades.{key}",
                ),
                source=NotificationSource.official("moddy_team", actor_id=actor_id),
                variables={"guild": guild.name,
                           "duration": duration_label(duration_s, locale)},
                locale=locale,
            )
            delivered += int(bool(getattr(result, "delivered", False)))
        except Exception as exc:  # noqa: BLE001
            logger.info("Shades suspension notice to %s failed: %s", admin.id, exc)
    return delivered
