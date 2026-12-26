"""Temporary voice: config, then the channels that are live right now."""

from __future__ import annotations

import logging

from services.manage_client import ManageError

from . import apply_config, with_state

logger = logging.getLogger("moddy.managemigration")

MODULE_ID = "temp_voice"


async def apply(bot, guild, conversion) -> None:
    await apply_config(bot, guild, MODULE_ID, with_state(conversion))
    rows = conversion.rows.get("channels") or []
    conversion.report.moved.pop("voice_channels", None)
    if not rows:
        return
    service = bot.temp_voice
    settings = None if conversion.paused else await service.settings(guild.id)
    if settings is None:
        conversion.report.miss("voice_channels_left", count=len(rows))
        return
    granted = await _grant(bot, guild, rows)
    done = 0
    for row in rows:
        channel = guild.get_channel(row["channel_id"])
        if channel is None:
            conversion.report.miss("channel_deleted", id=str(row["channel_id"]))
            continue
        perms = channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.manage_channels) and channel.id not in granted:
            conversion.report.miss("channel_no_perms", id=str(channel.id))
            continue
        try:
            if await _take(bot, guild, service, settings, channel, row, conversion):
                done += 1
        except Exception:  # noqa: BLE001 - one channel never stops the others
            logger.warning("Voice channel %s of %s not taken over", channel.id, guild.id,
                           exc_info=True)
            conversion.report.miss("voice_channel_failed", id=str(channel.id))
    await service.hydrate()
    if done:
        conversion.report.count("voice_channels", done)


async def _grant(bot, guild, rows) -> set:
    """Ask Manage to open its channels to Moddy. Best effort."""
    try:
        answer = await bot.manage_migration.client.grant_tickets(
            guild.id, guild.me.id, [r["channel_id"] for r in rows])
    except ManageError:
        return set()
    return {int(c) for c in answer.get("granted") or []}


async def _take(bot, guild, service, settings, channel, row, conversion) -> bool:
    record = await bot.db.tv_create_channel(
        channel_id=channel.id, guild_id=guild.id, owner_id=row["owner_id"], name=row["name"],
        user_limit=row["user_limit"], locked=row["locked"], hidden=row["hidden"],
        creator_channel_id=row["creator_channel_id"])
    if record is None:  # already taken
        return False
    for member in row["members"]:
        await bot.db.tv_set_access(channel.id, member["user_id"], member["kind"])
    if row["waiting_channel_id"]:
        await bot.db.tv_update_channel(channel.id, waiting_channel_id=row["waiting_channel_id"])
    if not any(not m.bot for m in channel.members):
        await bot.db.tv_mark_empty(channel.id)
    try:
        await service.post_panel(guild, await bot.db.tv_get_channel(channel.id), channel,
                                 settings)
    except Exception:  # noqa: BLE001 - the channel is taken, only its panel is missing
        logger.info("No panel in voice channel %s", channel.id, exc_info=True)
        conversion.report.miss("voice_panel_failed", id=str(channel.id))
    return True


APPLIERS = {"voice": apply}
