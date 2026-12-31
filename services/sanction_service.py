"""One way to apply a member sanction, whatever asked for it.

``/ban``, ``/kick``, ``/mute``, ``/warn`` (their modal) and the ``!`` text
commands (through ``services/moderation_actions.py``) all end up here, so a
sanction gives the same case, the same audit log reason and the same DM on
both surfaces.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Sequence

import discord

logger = logging.getLogger("moddy.sanctions")

#: Discord's longest timeout.
TIMEOUT_MAX = timedelta(days=28)


@dataclass
class SanctionOutcome:
    user: Any
    case: Optional[dict]
    discord_ok: bool
    expires_at: Optional[datetime] = None
    #: The member's DM, when it could be delivered.
    dm: Any = None

    @property
    def reference(self) -> Optional[str]:
        return (self.case or {}).get("reference")


def mark_initiated(bot, guild_id: int, user_id: int, action: str) -> None:
    """Tell ``cogs/case_sync.py`` to skip the audit log echo of our own action."""
    store = getattr(bot, "_moddy_initiated_sanctions", None)
    if store is None:
        store = bot._moddy_initiated_sanctions = {}
    store[(guild_id, user_id, action)] = time.time()


async def appeals_offered(bot, guild, action: str) -> bool:
    """Whether this server lets members appeal ``action``."""
    from services.sanction_appeal_service import get_service

    return await get_service(bot).offers(guild.id, action)


async def take_back(message) -> None:
    """Delete a DM announcing a sanction Discord then refused."""
    if message is None:
        return
    try:
        await message.delete()
    except discord.HTTPException as exc:
        logger.warning("Could not take back a sanction DM: %s", exc)


async def drop_stale_bans(bot, guild: discord.Guild, user_id: int) -> None:
    """Revoke the ban sanctions of someone Discord does not hold banned.

    Call it right before a TEMPORARY ban: an unban Moddy never saw leaves the
    old sanction active, and a permanent one would keep the new ban from ever
    being lifted. Never raises.
    """
    try:
        await guild.fetch_ban(discord.Object(id=user_id))
        return  # still banned: every sanction stands
    except discord.NotFound:
        pass
    except Exception as exc:  # noqa: BLE001 - never stop the ban for this
        logger.warning("Could not read the ban of %s in guild %s: %s", user_id, guild.id, exc)
        return
    try:
        await bot.cases.revoke_sanction(
            "guild", subject_id=user_id, action="ban", scope_id=guild.id)
    except Exception as exc:  # noqa: BLE001 - the new ban matters more
        logger.error("Could not revoke the stale bans of %s in %s: %s", user_id, guild.id, exc)


async def apply_sanction(
    bot,
    guild: discord.Guild,
    moderator,
    user,
    action: str,
    *,
    reason: str,
    duration: Optional[timedelta] = None,
    expires_at: Optional[datetime] = None,
    group_id=None,
    notify_dm: bool = True,
    attachments: Sequence[Any] = (),
) -> SanctionOutcome:
    """``ban`` / ``kick`` / ``mute`` / ``warn``: case, Discord action, DM.

    The caller has already checked the permissions and the hierarchy.
    """
    from cogs.moderation_commands import _build_discord_reason, _guild_locale, _send_sanction_dm

    mark_initiated(bot, guild.id, user.id, action)
    if duration is not None and expires_at is None:
        expires_at = datetime.now(timezone.utc) + duration
    if action == "ban" and expires_at is not None:
        await drop_stale_bans(bot, guild, user.id)

    # Kick is a plain Discord action — it is no longer recorded as a case.
    case = None
    if action != "kick":
        try:
            case = await bot.cases.record_sanction(
                "guild",
                subject_id=user.id,
                action=action,
                reason=reason,
                issuer_type="discord_user",
                issuer_id=moderator.id,
                scope_id=guild.id,
                expires_at=expires_at,
                group_id=group_id,
            )
        except Exception as exc:
            logger.error("Failed to record case for %s in guild %s: %s", user.id, guild.id, exc)

    if case and attachments:
        await attach_evidence(bot, case["id"], moderator.id, attachments)

    reference = case["reference"] if case else "N/A"
    discord_reason = _build_discord_reason(reference, moderator, expires_at, reason)

    async def send_dm():
        dm_locale = await _guild_locale(bot, guild)
        return await _send_sanction_dm(
            bot, guild, moderator.id, action, user, reason, expires_at,
            reference, dm_locale, list(attachments) or None,
        )

    # A banned or kicked member often shares no server with Moddy any more:
    # their DM leaves before the action, and is taken back if Discord refuses it.
    early = notify_dm and (action == "ban" or (
        action == "kick" and isinstance(user, discord.Member)))
    dm = await send_dm() if early else None
    discord_ok = await _discord_action(guild, user, action, discord_reason, duration)

    if early and not discord_ok:
        await take_back(dm)
        dm = None
    elif notify_dm and discord_ok and not early:
        dm = await send_dm()

    return SanctionOutcome(user=user, case=case, discord_ok=discord_ok,
                           expires_at=expires_at, dm=dm)


async def update_dm(bot, guild, moderator_id: int, action: str, user_id: int, message_id: int,
                    *, reason: Optional[str] = None, expiry: Optional[str] = None) -> bool:
    """Change the reason / expiry in a sanction DM already sent. Never raises.

    The new wording is recorded as its own notification: it is the moderator's,
    and what a member may report must be what they read.
    """
    from notifications.models import NotificationContent, NotificationSource, RecipientType
    from utils import sanction_icons
    from utils.guild_language import guild_locale
    from utils.sanction_cards import DM_LINES_AFTER_REASON, edited, first_text

    try:
        user = bot.get_user(user_id) or await bot.fetch_user(user_id)
        channel = user.dm_channel or await user.create_dm()
        message = await channel.fetch_message(message_id)
        # The card as it was sent, with its proofs and its appeal link.
        view = discord.ui.LayoutView.from_message(message, timeout=None)
        text = first_text(view)
        text.content = edited(text.content, DM_LINES_AFTER_REASON,
                              reason=reason, expiry=expiry)
        record = await bot.notifications.record(
            content=NotificationContent(
                title=text.content.split("\n", 1)[0].removeprefix("### "), body=text.content,
                icon=sanction_icons.icon(action), template_id=f"moderation.dm.{action}"),
            source=NotificationSource.guild(guild.id, actor_id=moderator_id),
            recipient_type=RecipientType.DISCORD_USER, recipient_id=user_id,
            locale=await guild_locale(bot, guild))
        try:
            await message.edit(view=view)
        except discord.HTTPException as exc:
            await bot.notifications.mark_failed(record, str(exc))
            raise
        await bot.notifications.mark_delivered(record, message)
        return True
    except discord.HTTPException as exc:
        logger.info("Could not update the sanction DM of %s: %s", user_id, exc)
    except Exception as exc:  # noqa: BLE001 - the case itself is saved
        logger.warning("Could not update the sanction DM of %s: %s", user_id, exc, exc_info=True)
    return False


async def attach_evidence(bot, case_id, author_id: int, attachments: Sequence[Any]) -> int:
    """Record files as ``evidence`` timeline events on the case. Returns how many."""
    saved = 0
    for att in list(attachments)[:10]:
        content_type = getattr(att, "content_type", None) or ""
        if content_type.startswith("image/"):
            kind = "image"
        elif content_type.startswith("video/"):
            kind = "video"
        else:
            kind = "evidence"
        try:
            await bot.db.add_event(
                case_id,
                "evidence",
                author_type="discord_user",
                author_id=author_id,
                payload={"url": att.url, "kind": kind},
            )
            saved += 1
        except Exception as exc:
            logger.error("Failed to attach evidence to case %s: %s", case_id, exc)
    return saved


async def _discord_action(guild, user, action: str, reason: str,
                          duration: Optional[timedelta]) -> bool:
    """Execute the Discord-level sanction; returns True on success."""
    try:
        if action == "ban":
            await guild.ban(discord.Object(id=user.id), reason=reason[:512],
                            delete_message_seconds=0)
        elif action == "mute":
            if not isinstance(user, discord.Member):
                return False
            effective = min(duration, TIMEOUT_MAX) if duration else TIMEOUT_MAX
            await user.timeout(effective, reason=reason[:512])
        elif action == "kick":
            if not isinstance(user, discord.Member):
                return False
            await user.kick(reason=reason[:512])
        # warn: no Discord action — case + DM only
        return True
    except discord.Forbidden:
        logger.warning("Missing permissions to %s %s in guild %s", action, user.id, guild.id)
        return False
    except Exception as exc:
        logger.error("Error applying %s to %s: %s", action, user.id, exc)
        return False
