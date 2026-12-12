"""Gathers what a shade debug file holds (``/dev shades export`` and the
temporary team Debug button under the shade's messages).

Every read is guarded (rule 13): a missing piece is listed in ``problems``,
never fatal. The content is members' messages and the whole prompt: only
the Moddy team ever receives it, privately.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

#: Permissions the shade needs in a channel, shown in the debug file.
CHANNEL_PERMISSIONS = ("view_channel", "send_messages", "read_message_history",
                       "send_messages_in_threads", "add_reactions", "embed_links",
                       "attach_files", "use_external_emojis", "manage_messages",
                       "manage_channels")


def _llm(bot):
    gateway = getattr(bot, "gateway", None)
    return getattr(gateway, "llm", None) if gateway is not None else None


def _guild_and_channel(bot, guild_id: int, channel_id: int):
    guild = bot.get_guild(guild_id) if (guild_id and hasattr(bot, "get_guild")) else None
    channel = bot.get_channel(channel_id) if hasattr(bot, "get_channel") else None
    if guild is None and channel is not None:
        guild = getattr(channel, "guild", None)
    return guild, channel


async def collect_meta(bot, guild_id: int, channel_id: int,
                       author_id: int) -> Tuple[Dict[str, Any], List[str]]:
    """Where, when, which build, which switches, which shade, which models."""
    problems: List[str] = []
    guild, channel = _guild_and_channel(bot, guild_id, channel_id)
    gid = getattr(guild, "id", None) or guild_id
    meta: Dict[str, Any] = {
        "guild_id": gid, "guild_name": getattr(guild, "name", None),
        "channel_id": channel_id, "channel_name": getattr(channel, "name", None),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generated_by": author_id,
        "commit": (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "")[:12] or None,
    }
    try:
        from shades import guardrails
        meta["guard_mode"] = guardrails.mode()
    except Exception:  # noqa: BLE001
        problems.append("guard_mode")
    try:
        from modules.shades import cached_settings
        settings = cached_settings(bot, gid) if gid else None
        if settings is not None:
            meta["module_state"] = getattr(settings, "state", None)
            dump = getattr(settings, "model_dump", None)
            meta["settings"] = dump(mode="json") if dump else None
    except Exception:  # noqa: BLE001
        problems.append("settings")
    try:
        from services.shades_service import shade_for
        shade = shade_for(bot, gid)
        meta["shade"] = f"{shade.name} ({shade.id})"
    except Exception:  # noqa: BLE001
        problems.append("shade")
    llm = _llm(bot)
    if llm is not None:
        try:
            catalog = await llm.catalog()
            meta["catalog_version"] = catalog.version
            meta["reasoning"] = {
                f"{e.role}/T{e.tier}": (e.reasoning.payload() | {
                    "headroom": e.reasoning.headroom_tokens} if e.reasoning else "default")
                for e in catalog.entries() if e.role in ("turn", "gate", "judge")}
            meta["models"] = {f"{e.role}/T{e.tier}": f"{e.provider}:{e.model}"
                              for e in catalog.entries()
                              if e.role in ("turn", "gate", "judge", "moderation")}
        except Exception:  # noqa: BLE001
            problems.append("catalog")
    return meta, problems


async def _check(problems: List[str], name: str, coro) -> Any:
    try:
        return await coro
    except Exception:  # noqa: BLE001
        problems.append(name)
        return None


async def collect_live(bot, guild_id: int, channel_id: int,
                       user_id: Optional[int]) -> Tuple[Dict[str, Any], List[str]]:
    """The switches that silence a shade, read **now** (at the click)."""
    problems: List[str] = []
    live: Dict[str, Any] = {}
    guild, channel = _guild_and_channel(bot, guild_id, channel_id)
    redis = getattr(bot, "redis", None)
    try:
        from shades import is_available
        live["shades_available_here"] = is_available(guild_id)
    except Exception:  # noqa: BLE001
        problems.append("available")
    try:
        from modules.shades import cached_settings
        settings = cached_settings(bot, guild_id)
        parent = getattr(channel, "parent_id", None)
        parent = parent if isinstance(parent, int) else None
        if settings is not None:
            live["channel_read"] = settings.perceives(channel_id, parent_id=parent)
            live["channel_blind"] = settings.is_blind(channel_id, parent_id=parent)
            live["channel_confidential"] = settings.is_confidential(channel_id, parent_id=parent)
        else:
            live["module"] = "inactive (no cached settings)"
    except Exception:  # noqa: BLE001
        problems.append("channel_settings")
    me = getattr(guild, "me", None)
    if channel is not None and me is not None and hasattr(channel, "permissions_for"):
        try:
            perms = channel.permissions_for(me)
            live["bot_permissions"] = {p: bool(getattr(perms, p, False))
                                       for p in CHANNEL_PERMISSIONS}
        except Exception:  # noqa: BLE001
            problems.append("permissions")
    elif channel is None:
        live["channel"] = "not in cache (deleted, or Moddy cannot see it)"
    if redis is not None:
        from shades import guardrails, watch
        live["breaker_tripped"] = await _check(problems, "breaker", watch.tripped(redis, guild_id))
        live["channel_paused"] = await _check(problems, "channel_paused",
                                              watch.channel_paused(redis, channel_id))
        if user_id:
            live["member_guard_paused"] = await _check(
                problems, "guard_paused", guardrails.is_paused(redis, guild_id, user_id))
    else:
        live["redis"] = "unavailable"
    from shades import blocks, privacy
    live["guild_ai_suspended"] = await _check(problems, "suspension",
                                              blocks.is_guild_suspended(guild_id, bot=bot))
    if user_id:
        live["member_blocked"] = await _check(problems, "blocked",
                                              blocks.is_blocked(user_id, guild_id, bot=bot))
        if live["member_blocked"]:
            live["member_blocks"] = await member_blocks(bot, user_id, guild_id, problems)
        live["member_opted_out"] = await _check(problems, "opted_out",
                                                privacy.is_opted_out(user_id, guild_id, bot=bot))
    llm = _llm(bot)
    if llm is not None:
        state = await _check(problems, "tier", llm.tier_state(guild_id))
        if state is not None:
            live["tier"] = {k: v for k, v in getattr(state, "__dict__", {}).items()
                            if not k.startswith("_")} or str(state)
        if hasattr(llm, "guild_key_paused"):
            live["own_key_paused"] = await _check(problems, "own_key",
                                                  llm.guild_key_paused(guild_id))
    else:
        live["llm"] = "gateway.llm unavailable"
    return live, problems


async def member_blocks(bot, user_id: int, guild_id: int,
                        problems: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """The member's blocks in force: who, why, level, until when."""
    repo = getattr(getattr(bot, "db", None), "shades", None)
    if repo is None:
        return []
    try:
        rows = await repo.active_blocks_for(user_id, guild_id)
    except Exception:  # noqa: BLE001
        if problems is not None:
            problems.append("blocks")
        return []
    keep = ("id", "guild_id", "source", "level", "reason", "author_id", "created_at",
            "expires_at")
    return [{k: row.get(k) for k in keep if k in row} for row in rows]


async def block_expiry(bot, user_id: int, guild_id: int) -> Optional[int]:
    """Epoch seconds when the member's latest-ending block ends (None: none / forever)."""
    ends = []
    for row in await member_blocks(bot, user_id, guild_id):
        expires = row.get("expires_at")
        if expires is None:
            return None
        ends.append(int(expires.timestamp()) if hasattr(expires, "timestamp") else int(expires))
    return max(ends) if ends else None


async def channel_state(bot, channel_id: int) -> Tuple[list, list, List[str]]:
    """(perception ring newest first, live conversations, problems)."""
    problems: List[str] = []
    ring, convs = [], []
    redis = getattr(bot, "redis", None)
    if redis is None:
        return ring, convs, ["redis"]
    try:
        from shades import perception
        ring = await perception.recent(redis, channel_id)
    except Exception:  # noqa: BLE001
        problems.append("channel_messages")
    try:
        from shades import conversations as conv
        settings_ = conv.default_settings()
        now = time.time()
        convs = [c for c in await conv.load(redis, channel_id)
                 if not conv.is_asleep(c, now, settings_)]
    except Exception:  # noqa: BLE001
        problems.append("conversations")
    return ring, convs, problems


async def collect_turn(bot, debug_id: str, clicker_id: int
                       ) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Everything about one turn (the Debug button); None when it expired."""
    from shades import debug_button, debug_export

    redis = getattr(bot, "redis", None)
    snapshot, row_id = await debug_button.load(redis, debug_id)
    if snapshot is None:
        return None, []
    guild_id = int(snapshot.get("guild_id") or 0)
    channel_id = int(snapshot.get("channel_id") or 0)
    meta, problems = await collect_meta(bot, guild_id, channel_id, clicker_id)
    live, more = await collect_live(bot, guild_id, channel_id, snapshot.get("author_id"))
    problems += more
    turn = None
    repo = getattr(getattr(bot, "db", None), "shades", None)
    if row_id and repo is not None:
        try:
            turn = await repo.get_turn(row_id)
        except Exception:  # noqa: BLE001
            problems.append("turn")
    elif repo is None:
        problems.append("database")
    ring, convs, more = await channel_state(bot, channel_id)
    problems += more
    report = debug_export.build_single(debug_id=debug_id, meta=meta, snapshot=snapshot,
                                       live=live, turn=turn, ring=ring, conversations=convs)
    return report, problems
