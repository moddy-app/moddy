"""Server backups (``/backup``): made, deleted, restored.

Written by Moddy itself (``services/server_backup_service.py``), not by a
gateway event. The backup code is never written here: whoever reads the log
channel could load the server elsewhere.
"""

from __future__ import annotations

from typing import Any, Dict

import discord

from serverlogs.renderer import escape, truncate
from utils.i18n import t


async def write(service, guild: discord.Guild, event: str, actor, info: Dict[str, Any]) -> None:
    entry = await service.open(guild, event, actor=actor)
    if entry is None:
        return
    entry.line("backup", f"`{escape(truncate(info['backup'], 100))}`")
    if info.get("elements"):
        entry.line("backup_elements", ", ".join(
            t(f"commands.backup.elements.{e}", locale=entry.locale) for e in info["elements"]))
    if info.get("status"):
        from utils.backup_views import failure_lines, result_lines
        report = info.get("report") or {}
        entry.line("status", t(f"commands.backup.result.{info['status']}", locale=entry.locale))
        entry.block("backup_applied", "\n".join(result_lines(report, entry.locale)))
        entry.block("backup_refused", "\n".join(failure_lines(report, entry.locale)))
    entry.actor(actor)
    await service.submit(guild, entry)
