from __future__ import annotations

import asyncio
import base64
import logging

from core.tools import welcome_image as wimg
from utils.bot_permissions import channel_missing

from . import apply_config, with_state

logger = logging.getLogger("moddy.managemigration")


async def _picture(bot, row) -> bytes:
    encoded = row.get("base64")
    if encoded:
        raw = base64.b64decode(str(encoded).split(",")[-1])
        if len(raw) > wimg.MAX_UPLOAD_BYTES:
            raise ValueError("picture too large")
        return raw
    # Public hosts only: the address was typed by a server admin.
    response = await bot.public_api.request("GET", str(row["url"]),
                                            max_bytes=wimg.MAX_UPLOAD_BYTES)
    return response.body


async def apply(bot, guild, conversion) -> None:
    if not conversion.config:
        return
    entry = dict(conversion.config["messages"][0])
    image = dict(entry["image"])
    channel = guild.get_channel(entry["channel_id"])
    if channel is not None and guild.me is not None \
            and channel_missing(channel, guild.me, ["attach_files"]):
        image["enabled"] = False
        conversion.report.miss("welcome_no_attach", id=str(channel.id))
    for row in conversion.rows.get("backgrounds", []):
        try:
            raw = await _picture(bot, row)
            stored = await asyncio.to_thread(wimg.prepare_background, raw)
            await bot.db.put_welcome_image(
                guild.id, row["entry_id"], data=stored.data, sha256=stored.sha256,
                mime=stored.mime, width=stored.width, height=stored.height)
            image.update(background_type="image", background_image=stored.sha256)
        except Exception as error:  # noqa: BLE001 - the message moves without it
            logger.info("Welcome background of %s not moved: %r", guild.id, error)
            conversion.report.miss("welcome_background")
    entry["image"] = image
    await apply_config(bot, guild, "welcome_channel",
                       with_state(conversion, {**conversion.config, "messages": [entry]}))


APPLIERS = {"welcome": apply}
