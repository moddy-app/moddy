"""Copy Manage's ticket transcripts into ``legacy_transcripts`` (idempotent)."""

from __future__ import annotations

import logging

from core.managemigration.base import moment, snowflake
from services.manage_client import ManageError

logger = logging.getLogger("moddy.managemigration")

MAX_BYTES = 8 * 1024 * 1024


async def import_transcripts(bot, guild, kind: str, report) -> None:
    """Failures are counted in the report and never stop the module."""
    client = bot.manage_migration.client
    try:
        listed = await client.list_transcripts(guild.id)
    except ManageError:
        report.miss("transcripts_unavailable")
        return
    done = failed = large = 0
    for item in listed:
        try:
            if item.get("kind") != kind:
                continue
            manage_id = int(item["id"])
            if await bot.db.has_legacy_transcript(guild.id, kind, manage_id):
                continue
            if int(item.get("size") or 0) > MAX_BYTES:
                large += 1
                continue
            html = await client.get_transcript(guild.id, manage_id)
            if len(html.encode("utf-8")) > MAX_BYTES:
                large += 1
                continue
            await bot.db.save_legacy_transcript(
                guild_id=guild.id, kind=kind, manage_id=manage_id, html=html,
                number=item.get("number"), channel_id=snowflake(item.get("channelId")),
                channel_name=item.get("channelName"), user_id=snowflake(item.get("userId")),
                category_label=item.get("categoryLabel"),
                claimed_by=snowflake(item.get("claimedBy")),
                closed_by=snowflake(item.get("closedBy")),
                opened_at=moment(item.get("openedAt")), closed_at=moment(item.get("closedAt")))
            done += 1
        except Exception:  # noqa: BLE001 - one transcript never stops the others
            logger.warning("Transcript of %s not imported", guild.id, exc_info=True)
            failed += 1
    if done:
        report.count("transcripts", done)
    if large:
        report.miss("transcripts_too_large", count=large)
    if failed:
        report.miss("transcripts_failed", count=failed)
