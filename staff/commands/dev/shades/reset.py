"""`/dev shades reset [guild]` — wipe a server's Shades state for testing.

Clears what a test session leaves behind and what makes the shade act
differently afterwards:

- every Shades block on the server (database, team blocks included), the
  AI suspension of the server is **not** touched (``/mod shades``);
- the read-only marks (``shades/suspicion.py``), abuse counters, guardrail
  hits / pauses, the watcher's counters, breaker and channel pauses, the
  cached refusals;
- what the shade remembers of each channel: the message ring, the
  conversations (transcript, summary, busy mode, pending).

Never touched: the configuration, memory notes, turn records (the Debug
button / export still work), quotas, credits.
"""

from __future__ import annotations

import logging
from typing import Iterable, List

from staff.commands.dev.shades._shared import GROUP, GROUP_DESCRIPTION
from staff.framework import (CommandType, SlashOption, StaffCommand, design, parse_guild_id,
                             staff_command)
from utils.i18n import t

logger = logging.getLogger("moddy.staff.shades.reset")


def guild_patterns(guild_id: int) -> List[str]:
    """Redis patterns of one server's sanctions and marks (per member)."""
    g = guild_id
    return [f"shades:suspect:{g}:*", f"shades:suspect:notice:{g}:*",
            f"shades:abuse:*:{g}:*", f"shades:block:{g}:*", f"shades:blocked_notice:{g}:*",
            f"shades:guard:hits:{g}:*", f"shades:guard:pause:{g}:*",
            f"shades:watch:count:{g}:*", f"shades:refusal:{g}:*"]


def guild_keys(guild_id: int) -> List[str]:
    return [f"shades:watch:breaker:{guild_id}"]


def channel_keys(channel_id: int) -> List[str]:
    """What the shade keeps of one channel (the conversations are scanned)."""
    c = channel_id
    return [f"shades:buf:{c}", f"shades:conv:{c}", f"shades:busy:{c}",
            f"shades:watch:channel:{c}", f"shades:cfgerr:{c}"]


def channel_patterns(channel_id: int) -> List[str]:
    return [f"shades:conv:{channel_id}:*", f"shades:pending:new:{channel_id}:*"]


async def _scan_delete(redis, patterns: Iterable[str]) -> int:
    deleted = 0
    for pattern in patterns:
        batch = []
        async for key in redis.scan_iter(match=pattern, count=500):
            batch.append(key)
            if len(batch) >= 500:
                deleted += int(await redis.delete(*batch) or 0)
                batch = []
        if batch:
            deleted += int(await redis.delete(*batch) or 0)
    return deleted


async def _channel_ids(bot, redis, guild_id: int) -> List[int]:
    ids = set()
    try:
        from shades import perception
        for raw in await redis.smembers(perception.guild_rings_key(guild_id)) or ():
            ids.add(int(raw if isinstance(raw, (int, str)) else raw.decode()))
    except Exception as exc:  # noqa: BLE001 - the guild's channels below still count
        logger.debug("ring index read failed: %s", exc)
    guild = bot.get_guild(guild_id) if hasattr(bot, "get_guild") else None
    for channel in list(getattr(guild, "channels", None) or ()) + \
            list(getattr(guild, "threads", None) or ()):
        ids.add(channel.id)
    return sorted(ids)


async def reset_guild(bot, guild_id: int, *, by: int) -> dict:
    """Wipe the server's Shades test state; returns what was cleared."""
    out = {"keys": 0, "channels": 0, "blocks": 0, "errors": []}
    redis = getattr(bot, "redis", None)
    if redis is None:
        out["errors"].append("redis")
    else:
        try:
            out["keys"] += await _scan_delete(redis, guild_patterns(guild_id))
            out["keys"] += int(await redis.delete(*guild_keys(guild_id)) or 0)
            channels = await _channel_ids(bot, redis, guild_id)
            out["channels"] = len(channels)
            for channel_id in channels:
                out["keys"] += int(await redis.delete(*channel_keys(channel_id)) or 0)
                out["keys"] += await _scan_delete(redis, channel_patterns(channel_id))
        except Exception as exc:  # noqa: BLE001 - say it, keep the database part
            logger.warning("Shades reset (redis) failed for %s: %s", guild_id, exc)
            out["errors"].append("redis")
    try:
        from shades import blocks
        users = {row["user_id"] for row in await blocks.list_guild_blocks(bot, guild_id, limit=500)}
        for user_id in users:
            result = await blocks.unblock(bot, user_id=user_id, guild_id=guild_id,
                                          lifted_by=by, as_team=True)
            if getattr(result, "error", None):
                out["errors"].append("database")
                break
            out["blocks"] += int(getattr(result, "lifted", 0) or 0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades reset (blocks) failed for %s: %s", guild_id, exc)
        out["errors"].append("database")
    return out


@staff_command
class ShadesResetCommand(StaffCommand):
    command_type = CommandType.DEV
    group = GROUP
    group_description = GROUP_DESCRIPTION
    name = "reset"
    description = "Testing: clear a server's Shades blocks, read-only marks and channel history."
    options = [SlashOption("guild", "string", "The server id (default: this server).")]
    defer = True

    def parse_message(self, raw: str) -> dict:
        parts = (raw or "").split()
        return {"guild": parts[0] if parts else None}

    async def execute(self, ctx):
        locale = ctx.locale
        guild_id = (parse_guild_id(str(ctx.opt("guild") or ""))
                    or getattr(ctx.guild, "id", None))
        if not guild_id:
            await ctx.send(view=design.invalid_usage(locale, "d.shades reset [guild_id]"))
            return
        out = await reset_guild(ctx.bot, guild_id, by=getattr(ctx.author, "id", 0))
        body = t("staff.dev.shades.reset.done", locale=locale, guild=f"`{guild_id}`",
                 blocks=f"`{out['blocks']}`", channels=f"`{out['channels']}`",
                 keys=f"`{out['keys']}`")
        if out["errors"]:
            body += "\n" + t("staff.dev.shades.reset.partial", locale=locale,
                             parts=", ".join(f"`{e}`" for e in sorted(set(out["errors"]))))
            await ctx.send(view=design.warning(t("staff.dev.shades.reset.title", locale=locale),
                                               body))
            return
        await ctx.send(view=design.success(t("staff.dev.shades.reset.title", locale=locale), body))
