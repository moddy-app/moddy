"""Recruitment: config, past and pending applications, then what Discord shows."""

from __future__ import annotations

import logging

import discord

from utils.guild_language import guild_locale
from utils.i18n import t

from . import apply_config, with_state

logger = logging.getLogger("moddy.managemigration")

MODULE_ID = "recruitment"


async def apply(bot, guild, conversion) -> None:
    config = conversion.config
    await apply_config(bot, guild, MODULE_ID, with_state(conversion))
    rows = conversion.rows.get("applications") or []
    inserted = []
    failed = 0
    for row in rows:
        try:
            stored = await bot.db.import_recruitment_application(guild.id, row)
        except Exception:  # noqa: BLE001 - one application never stops the others
            logger.warning("Application of %s not imported", guild.id, exc_info=True)
            failed += 1
            continue
        if stored is not None:
            inserted.append(stored)
    conversion.report.moved.pop("recruitment_applications", None)
    if rows:
        conversion.report.count("recruitment_applications", len(rows) - failed)
    if failed:
        conversion.report.miss("recruitment_applications_failed", count=failed)
    if conversion.paused:
        return
    module = await bot.module_manager.get_module_instance(guild.id, MODULE_ID)
    if module is not None:
        await module.after_config_change(None)
    positions = {p["id"]: p for p in config["positions"]}
    for application in inserted:
        position = positions.get(application["position_id"])
        if application["status"] == "pending" and position:
            if not await _post(bot, guild, application, position):
                conversion.report.miss("recruitment_post_failed", position=position["name"])


async def _post(bot, guild, application, position) -> bool:
    """A pending application gets its forum post, so the team can answer it."""
    from services.recruitment_service import dashboard_url
    from utils.recruitment_views import answer_views, build_post

    forum = guild.get_channel(position.get("forum_channel_id") or 0)
    if not isinstance(forum, discord.ForumChannel):
        return False
    locale = await guild_locale(bot, guild)
    application_id = str(application["id"])
    options = {}
    if forum.flags.require_tag and forum.available_tags:
        options["applied_tags"] = [forum.available_tags[0]]
    try:
        created = await forum.create_thread(
            name=t("modules.recruitment.card.thread_name", locale=locale,
                   name=application["form"]["member"]["name"], position=position["name"])[:100],
            view=build_post(application, locale=locale,
                            dashboard_url=dashboard_url(guild.id, application_id)),
            allowed_mentions=discord.AllowedMentions.none(), **options)
        await bot.db.set_recruitment_post(application_id, thread_id=created.thread.id,
                                          message_id=created.message.id)
        for view in answer_views(application, locale=locale):
            await created.thread.send(view=view,
                                      allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        logger.info("Application %s not posted", application_id, exc_info=True)
        return False
    return True


APPLIERS = {"recruitment": apply}
