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
import re
from datetime import datetime, timezone

import discord
from discord import ui

from cogs.error_handler import BaseView
from staff.commands.dev.shades._shared import GROUP, GROUP_DESCRIPTION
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
    """(export dict, problems) — every read guarded (``services/shades_debug.py``)."""
    from services import shades_debug
    from shades import debug_export

    meta, problems = await shades_debug.collect_meta(bot, guild_id, channel_id, author_id)
    turns = []
    repo = getattr(getattr(bot, "db", None), "shades", None)
    if repo is None:
        problems.append("database")
    else:
        try:
            turns = await repo.channel_turns(channel_id, limit=count)
        except Exception:  # noqa: BLE001
            problems.append("turns")
    ring, convs, more = await shades_debug.channel_state(bot, channel_id)
    problems += more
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
