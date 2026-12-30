from __future__ import annotations

from core.managemigration.base import ConversionError
from modules.logs import LogsModule
from utils.bot_permissions import channel_missing

from . import apply_config, with_state


async def apply(bot, guild, conversion) -> None:
    if not conversion.config:
        return
    categories = {}
    for name, category in conversion.config["categories"].items():
        channels = []
        for channel_id in category["channel_ids"]:
            channel = guild.get_channel_or_thread(channel_id)
            # One unwritable channel must not cost every other category.
            if channel is None or (guild.me is not None and channel_missing(
                    channel, guild.me, LogsModule.CHANNEL_PERMISSIONS)):
                conversion.report.miss("channel_no_perms", id=str(channel_id))
                continue
            if guild.me is not None and channel_missing(channel, guild.me, ["manage_webhooks"]):
                conversion.report.miss("logs_no_webhook", id=str(channel_id))
            channels.append(channel_id)
        if channels:
            categories[name] = {**category, "channel_ids": channels}
    conversion.report.moved.pop("log_categories", None)
    if not categories:
        # Never "done": Manage would stop logging while nothing replaces it.
        raise ConversionError("logs_no_channel")
    await apply_config(bot, guild, "logs", with_state(
        conversion, {**conversion.config, "categories": categories}))
    conversion.report.count("log_categories", len(categories))


APPLIERS = {"logs": apply}
