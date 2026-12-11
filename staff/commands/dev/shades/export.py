"""`/dev shades export [channel] [count]` — a channel's shade turns, for debugging.

Two files (``shades/debug_export.py``): a readable ``.md`` (what happened in
each turn: verdicts, tool calls, model answers, what was sent, the prompt) and
the complete ``.json``. Plus the channel's recent messages (perception ring),
the live conversations and the switches in force.

**Members' messages are in it**: a dev command, answered ephemeral on slash.
Every read is guarded (rule 13): a missing piece is reported, never fatal.
"""

from __future__ import annotations

import io
import os
import re
import time
from datetime import datetime, timezone

import discord
from discord import ui

from cogs.error_handler import BaseView
from staff.commands.dev.shades._shared import GROUP, GROUP_DESCRIPTION, llm_of
from staff.framework import CommandType, SlashOption, StaffCommand, design, staff_command
from utils import emojis
from utils.i18n import t

DEFAULT_COUNT = 10
MAX_COUNT = 30
_ID = re.compile(r"(\d{15,22})")


def parse_channel_id(raw) -> int | None:
    """``123…``, ``<#123…>`` or a channel link → the id."""
    if isinstance(raw, int):
        return raw
    if raw is not None and hasattr(raw, "id"):
        return int(raw.id)
    matches = _ID.findall(str(raw or ""))
    return int(matches[-1]) if matches else None


class ExportCard(BaseView):
    """The card the two files hang on. Nothing interactive (no persistence needed)."""

    def __init__(self, locale: str = "en-US", *, label: str = "", turns: int = 0,
                 messages: int = 0, problems=(), names=()):
        super().__init__(timeout=None)
        L = lambda key, **kw: t(f"staff.dev.shades.export.{key}", locale=locale, **kw)  # noqa: E731
        container = design.make_container("developer")
        container.add_item(ui.TextDisplay(design.title_line(emojis.DOWNLOAD, L("title"))))
        container.add_item(ui.TextDisplay(L("body", channel=label, turns=f"`{turns}`",
                                            messages=f"`{messages}`")))
        if problems:
            container.add_item(ui.TextDisplay(L("problems", items=", ".join(
                f"`{p}`" for p in problems))))
        for name in names:
            container.add_item(ui.File(f"attachment://{name}"))
        container.add_item(ui.TextDisplay(f"-# {L('footer')}"))
        self.add_item(container)


async def gather(bot, guild_id: int, channel_id: int, count: int, author_id: int):
    """(export dict, problems) — every read guarded."""
    from shades import debug_export

    problems = []
    guild = bot.get_guild(guild_id) if (guild_id and hasattr(bot, "get_guild")) else None
    channel = None
    if hasattr(bot, "get_channel"):
        channel = bot.get_channel(channel_id)
    if guild is None and channel is not None:
        guild = getattr(channel, "guild", None)
    gid = getattr(guild, "id", None) or guild_id

    meta = {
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
    llm = llm_of(bot)
    if llm is not None:
        try:
            catalog = await llm.catalog()
            meta["catalog_version"] = catalog.version
            meta["reasoning"] = {
                f"{e.role}/T{e.tier}": (e.reasoning.payload() | {
                    "headroom": e.reasoning.headroom_tokens} if e.reasoning else "default")
                for e in catalog.entries() if e.role in ("turn", "gate", "judge")}
        except Exception:  # noqa: BLE001
            problems.append("catalog")

    turns = []
    repo = getattr(getattr(bot, "db", None), "shades", None)
    if repo is None:
        problems.append("database")
    else:
        try:
            turns = await repo.channel_turns(channel_id, limit=count)
        except Exception:  # noqa: BLE001
            problems.append("turns")

    ring, convs = [], []
    redis = getattr(bot, "redis", None)
    if redis is None:
        problems.append("redis")
    else:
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

    export = debug_export.build(meta=meta, turns=turns, ring=ring, conversations=convs)
    return export, problems


@staff_command
class ShadesExportCommand(StaffCommand):
    command_type = CommandType.DEV
    group = GROUP
    group_description = GROUP_DESCRIPTION
    name = "export"
    description = "Export a channel's last shade turns with every debug detail (.md + .json)."
    options = [
        SlashOption("channel", "string", "Channel id or #mention (default: this channel)."),
        SlashOption("count", "integer", f"How many turns (default {DEFAULT_COUNT}, max {MAX_COUNT})."),
    ]
    defer = True

    def parse_message(self, raw: str) -> dict:
        parts = (raw or "").split()
        channel = next((p for p in parts if _ID.search(p)), None)
        count = next((int(p) for p in parts if p.isdigit() and len(p) <= 3), None)
        return {"channel": channel, "count": count}

    async def execute(self, ctx):
        from shades import debug_export

        locale = ctx.locale
        if not ctx.is_slash and ctx.guild is not None:
            # The export holds members' messages and the whole prompt: never
            # posted in a server channel. The slash command answers privately.
            await ctx.send(view=design.warning(
                t("staff.dev.shades.export.title", locale=locale),
                t("staff.dev.shades.export.use_slash", locale=locale)))
            return
        channel_id = parse_channel_id(ctx.opt("channel")) or getattr(ctx.channel, "id", None)
        if not channel_id:
            await ctx.send(view=design.invalid_usage(locale, "d.shades export [channel] [count]"))
            return
        count = max(1, min(int(ctx.opt("count") or DEFAULT_COUNT), MAX_COUNT))
        guild_id = getattr(ctx.guild, "id", None) or 0
        export, problems = await gather(ctx.bot, guild_id, channel_id, count,
                                        getattr(ctx.author, "id", 0))
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        base = f"shades-debug-{channel_id}-{stamp}"
        md_name, json_name = f"{base}.md", f"{base}.json"
        files = [
            discord.File(io.BytesIO(debug_export.to_markdown(export).encode("utf-8")),
                         filename=md_name),
            discord.File(io.BytesIO(debug_export.to_json(export).encode("utf-8")),
                         filename=json_name),
        ]
        card = ExportCard(locale, label=f"<#{channel_id}>", turns=len(export["turns"]),
                          messages=len(export["channel_messages"]), problems=problems,
                          names=(md_name, json_name))
        await ctx.send(view=card, files=files)
