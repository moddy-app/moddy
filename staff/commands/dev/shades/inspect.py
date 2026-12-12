"""`/dev shades inspect <guild>` — one server's shade at a glance (P1-09 §5.6).

Config, current tier, today's budget, the last turns (outcome, model, cost —
**never their content**), refusals, blocks and the live conversations.
"""

from __future__ import annotations

import time

from staff.commands.dev.shades._shared import GROUP, GROUP_DESCRIPTION, llm_of, micros
from staff.framework import CommandType, SlashOption, StaffCommand, design, parse_guild_id, staff_command
from utils import emojis
from utils.i18n import t

MAX_TURNS = 8
MAX_BLOCKS = 5
MAX_CHANNELS = 50
REFUSED = ("refused", "blocked_output")


async def build_inspect(bot, guild_id: int, locale: str):
    """The inspect card (a ``BaseView``); every read is guarded (rule 13)."""
    from modules.shades import cached_settings
    from services.shades_service import is_observed
    from shades import conversations as conv
    from shades import is_available, telemetry

    L = lambda key, **kw: t(f"staff.dev.shades.inspect.{key}", locale=locale, **kw)  # noqa: E731
    guild = bot.get_guild(guild_id) if hasattr(bot, "get_guild") else None
    label = f"{guild.name} (`{guild_id}`)" if guild else f"`{guild_id}`"
    settings = cached_settings(bot, guild_id)
    state = getattr(settings, "state", None) or L("not_loaded")
    channels = getattr(settings, "channels", None)
    config_lines = [
        L("available", value=f"`{bool(is_available(guild_id))}`"),
        L("state", value=f"`{state}`"),
        L("observe", value=f"`{is_observed(guild_id)}`"),
        L("telemetry", value=f"`{'on' if telemetry.get().enabled else 'off'}`",
          content=f"`{guild_id in telemetry.get().content_guild_ids}`"),
    ]
    if channels is not None:
        config_lines.append(L("channels", ignored=f"`{len(channels.ignored)}`",
                              blind=f"`{len(channels.blind)}`",
                              confidential=f"`{len(channels.confidential)}`"))

    llm = llm_of(bot)
    tier_lines = []
    if llm is None:
        tier_lines.append(L("llm_unavailable"))
    else:
        try:
            state_ = await llm.tier_state(guild_id)
            ttl = await llm.forced_tier_ttl(guild_id) if hasattr(llm, "forced_tier_ttl") else None
            tier_lines.append(L("tier", tier=f"`{state_.tier}`",
                                forced=f" · {L('forced', minutes=f'`{(ttl or 0) // 60}`')}"
                                if getattr(state_, "forced", False) else ""))
            tier_lines.append(L("budget", spent=f"`{micros(state_.spent_micros)}`",
                                budget=f"`{micros(state_.budget_micros)}`",
                                premium=f"`{state_.premium}`"))
        except Exception as exc:  # noqa: BLE001
            tier_lines.append(L("read_failed", error=f"`{type(exc).__name__}`"))

    repo = getattr(getattr(bot, "db", None), "shades", None)
    turn_lines, refusals, block_lines = [], 0, []
    if repo is None:
        turn_lines.append(L("no_database"))
    else:
        try:
            turns = await repo.recent_turns_meta(guild_id, limit=MAX_TURNS)
            refusals = sum(1 for r in turns if r.get("outcome") in REFUSED)
            for r in turns:
                when = r.get("created_at")
                stamp = f"<t:{int(when.timestamp())}:R> · " if hasattr(when, "timestamp") else ""
                turn_lines.append(
                    f"{stamp}`{r.get('outcome')}` · `{r.get('model') or '-'}` · "
                    f"T`{r.get('tier') or '-'}` · `{micros(r.get('cost_micros'))}` · "
                    f"`{r.get('latency_ms') or 0} ms`"
                    + (f" · {L('flagged')} `{r.get('flag_reason')}`" if r.get("flagged") else ""))
            if not turns:
                turn_lines.append(L("no_turns"))
        except Exception as exc:  # noqa: BLE001
            turn_lines.append(L("read_failed", error=f"`{type(exc).__name__}`"))
        try:
            rows = await repo.active_blocks_in_guild(guild_id, limit=MAX_BLOCKS)
            for b in rows:
                until = b.get("expires_at")
                block_lines.append(
                    f"<@{b.get('user_id')}> · `{b.get('level') or b.get('source')}` · "
                    + (f"<t:{int(until.timestamp())}:R>" if hasattr(until, "timestamp")
                       else L("permanent")))
            if not rows:
                block_lines.append(L("no_blocks"))
        except Exception as exc:  # noqa: BLE001
            block_lines.append(L("read_failed", error=f"`{type(exc).__name__}`"))

    live = 0
    redis = getattr(bot, "redis", None)
    if guild is not None and redis is not None:
        settings_ = conv.default_settings()
        now = time.time()
        for channel in list(getattr(guild, "text_channels", []) or [])[:MAX_CHANNELS]:
            try:
                live += sum(1 for c in await conv.load(redis, channel.id)
                            if not conv.is_asleep(c, now, settings_))
            except Exception:  # noqa: BLE001 - one channel costs itself only
                continue

    fields = [
        {"name": L("config_title"), "value": "\n".join(config_lines)},
        {"name": L("tier_title"), "value": "\n".join(tier_lines)},
        {"name": L("turns_title", refusals=refusals), "value": "\n".join(turn_lines)},
        {"name": L("blocks_title"), "value": "\n".join(block_lines) or L("no_blocks")},
        {"name": L("conversations_title"), "value": L("conversations", count=f"`{live}`")},
    ]
    return design.panel("info", L("title"), label, emoji=emojis.SEARCH, fields=fields,
                        footer=L("footer"))


@staff_command
class ShadesInspectCommand(StaffCommand):
    command_type = CommandType.DEV
    group = GROUP
    group_description = GROUP_DESCRIPTION
    name = "inspect"
    description = "One server's shade: config, tier, budget, last turns (no content)."
    options = [SlashOption("guild", "string", "The server id.", required=True)]
    defer = True

    async def execute(self, ctx):
        guild_id = parse_guild_id(str(ctx.opt("guild") or ""))
        if not guild_id:
            await ctx.send(view=design.invalid_usage(ctx.locale, "d.shades inspect <guild_id>"))
            return
        await ctx.send(view=await build_inspect(ctx.bot, guild_id, ctx.locale))
