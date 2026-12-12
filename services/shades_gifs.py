"""GIF banks wired (PLAN §10.2, P2-14): ``gif.send`` handler, admin add / remove.

Rules in ``shades/gifs.py``; table ``shade_gifs`` (``bot.db.gifs``). Imported
on first use (RAM budget).

- :func:`send`: the shade named a tag; the code checks the frequency, the
  serious flag and this turn's moderation actions, picks a GIF of the enabled
  banks not sent lately, and posts its link as a plain message (the only
  link preview a shade shows, PLAN §8.4 g).
- :func:`add_guild_gif`: an admin's GIF (``/config``): stable host only, then
  downloaded (bounded) and checked by SafeSearch through the gateway before it
  is usable. SafeSearch unavailable → stays ``pending`` (never used).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Optional

import discord

from actions.spec import ActionContext, ActionResult
from shades import gifs

logger = logging.getLogger("moddy.services.shades_gifs")

MAX_DOWNLOAD = 8 * 1024 * 1024
DOWNLOAD_TIMEOUT_S = 10.0
CALL_TYPE = "shades_gif_safesearch"


async def _settings(bot, guild_id: int):
    from modules.shades import get_settings
    from shades.expression import settings_of

    return settings_of(await get_settings(bot, guild_id)).gifs


async def send(ctx: ActionContext, params) -> ActionResult:
    from shades.native_actions import turn_state

    state = turn_state(ctx)
    if state is None or ctx.channel is None or ctx.guild is None:
        return ActionResult.refused("surface")
    if any(str(a).startswith("moderation.") for a in state.done):
        return ActionResult.refused("gif_serious")
    settings = await _settings(ctx.bot, ctx.guild.id)
    redis = getattr(ctx.bot, "redis", None)
    why = await gifs.blocked(redis, frequency=settings.frequency, guild_id=ctx.guild.id,
                             channel_id=ctx.channel.id)
    if why:
        return ActionResult.refused(why)
    repo = getattr(getattr(ctx.bot, "db", None), "gifs", None)
    if repo is None:
        return ActionResult.refused("gif_none")
    try:
        rows = await repo.candidates(ctx.guild.id, params.tag, settings.banks)
    except Exception as exc:  # noqa: BLE001 - database down: no GIF
        logger.info("gif candidates failed for guild %s: %s", ctx.guild.id, exc)
        return ActionResult.refused("gif_none")
    rows = gifs.usable_rows(rows, guild_id=ctx.guild.id, tag=params.tag, banks=settings.banks)
    row = gifs.pick(rows, await gifs.recent(redis, ctx.guild.id))
    if row is None:
        return ActionResult.refused("gif_none")
    message = await ctx.channel.send(content=row["url"],
                                     allowed_mentions=discord.AllowedMentions.none())
    await gifs.record_sent(redis, frequency=settings.frequency, guild_id=ctx.guild.id,
                           channel_id=ctx.channel.id, gif_id=row["id"])
    return ActionResult("ok", done={"gif_id": row["id"], "tag": params.tag,
                                    "message_id": getattr(message, "id", None)},
                        data={"sent": True, "note": "The GIF is posted; do not describe it."})


# --------------------------------------------------------------------------- #
# Admin side (/config, dashboard contract in SHADES_INTEGRATION.md)
# --------------------------------------------------------------------------- #

@dataclass
class AddResult:
    status: str                      # approved | rejected | pending | error code
    gif_id: Optional[int] = None


async def _download(url: str) -> Optional[tuple]:
    """(bytes, mime) of an image on an allowed host, bounded; None on any failure."""
    import aiohttp

    try:
        timeout = aiohttp.ClientTimeout(total=DOWNLOAD_TIMEOUT_S)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, allow_redirects=False) as resp:
                mime = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
                if resp.status != 200 or not mime.startswith("image/"):
                    return None
                data = await resp.content.read(MAX_DOWNLOAD + 1)
                if len(data) > MAX_DOWNLOAD:
                    return None
                return data, mime
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        logger.info("gif download failed (%s): %s", url[:80], exc)
        return None


async def moderate(bot, guild_id: int, url: str) -> tuple:
    """(state, likelihoods): SafeSearch through the gateway; unavailable → pending."""
    gateway = getattr(bot, "gateway", None)
    vision = getattr(gateway, "vision", None)
    available = getattr(gateway, "google_vision_available", None)
    if vision is None or (callable(available) and not available()):
        return "pending", None
    image = await _download(url)
    if image is None:
        return "rejected", {"reason": "download"}
    from gateway.errors import GatewayError
    from gateway.spec import QuotaTarget

    try:
        result = await vision.safe_search(image[0], mime=image[1], call_type=CALL_TYPE,
                                          quota=[QuotaTarget.guild(guild_id, CALL_TYPE)],
                                          metadata={"guild_id": guild_id})
    except GatewayError as exc:
        logger.info("gif SafeSearch unavailable (guild %s): %s", guild_id, exc)
        return "pending", None
    likelihoods = result.as_dict() if hasattr(result, "as_dict") else dict(result)
    return gifs.verdict_of(likelihoods), likelihoods


async def add_guild_gif(bot, guild_id: int, *, url: str, tags: str, description: str,
                        added_by: int) -> AddResult:
    try:
        url = gifs.check_url(url)
    except gifs.GifError as exc:
        return AddResult(exc.code)
    tag_list = gifs.parse_tags(tags)
    if not tag_list:
        return AddResult("gif_tags")
    repo = getattr(getattr(bot, "db", None), "gifs", None)
    if repo is None:
        return AddResult("gif_db")
    try:
        if await repo.count_guild(guild_id) >= gifs.MAX_GUILD_GIFS:
            return AddResult("gif_full")
        row = await repo.add_guild(guild_id=guild_id, url=url, tags=tag_list,
                                   description=(description or "").strip()[:gifs.MAX_DESCRIPTION],
                                   added_by=added_by)
        if row is None:
            return AddResult("gif_duplicate")
        state, likelihoods = await moderate(bot, guild_id, url)
        await repo.set_state(row["id"], state, likelihoods)
    except Exception as exc:  # noqa: BLE001 - database down
        logger.warning("gif add failed for guild %s: %s", guild_id, exc)
        return AddResult("gif_db")
    return AddResult(state, row["id"])


async def remove_guild_gif(bot, guild_id: int, gif_id: int) -> bool:
    repo = getattr(getattr(bot, "db", None), "gifs", None)
    try:
        return bool(repo) and await repo.delete_guild(guild_id, gif_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("gif remove failed for guild %s: %s", guild_id, exc)
        return False


async def list_guild(bot, guild_id: int) -> Optional[list]:
    repo = getattr(getattr(bot, "db", None), "gifs", None)
    if repo is None:
        return None
    try:
        return await repo.list_guild(guild_id)
    except Exception:  # noqa: BLE001
        return None
