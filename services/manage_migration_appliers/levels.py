from __future__ import annotations

from db.repositories.manage_migration_data import import_levels
from utils.members import fetch_all_members

from . import apply_config, with_state


async def present_flags(guild, rows: list) -> list:
    """The rows with who is still there; unknown (list incomplete) = present."""
    members = await fetch_all_members(guild)
    if members is None:
        return rows
    here = {member.id for member in members}
    return [{**row, "present": row["member_id"] in here} for row in rows]


async def apply(bot, guild, conversion) -> None:
    if not conversion.config:
        return
    config = conversion.config
    if guild.me is not None and not guild.me.guild_permissions.manage_roles \
            and any(level["role_ids"] for level in config["levels"]):
        config = {**config, "levels": [{**lv, "role_ids": []} for lv in config["levels"]]}
        conversion.report.moved.pop("reward_roles", None)
        conversion.report.miss("no_manage_roles")
    if config["announce_channel_id"]:
        channel = guild.get_channel(config["announce_channel_id"])
        from modules.levels import ANNOUNCE_PERMISSIONS
        from utils.bot_permissions import channel_missing
        if channel is None or (guild.me is not None
                               and channel_missing(channel, guild.me, ANNOUNCE_PERMISSIONS)):
            conversion.report.miss("channel_no_perms", id=str(config["announce_channel_id"]))
            config = {**config, "announce": [], "announce_channel_id": None}
    await apply_config(bot, guild, "levels", with_state(conversion, config))
    rows = conversion.rows.get("members")
    if rows:
        await import_levels(bot.db.pool, guild.id, await present_flags(guild, rows))


APPLIERS = {"levels": apply}
