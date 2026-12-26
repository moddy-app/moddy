from __future__ import annotations

from . import apply_config, with_state


async def apply(bot, guild, conversion) -> None:
    if not conversion.config:
        return
    if conversion.paused:
        stored = await bot.module_manager.get_module_config(guild.id, "auto_role") or {}
        active = any(stored.get(key) for key in ("member_roles", "bot_roles", "tag_roles"))
        if active and stored.get("state") != "paused":
            # The other half is on: what was off in Manage must not start now,
            # nor pause the rest.
            conversion.report.moved.pop("roles", None)
            conversion.report.miss("autorole_part_off")
            conversion.paused = False
            conversion.config = None
            return
    await apply_config(bot, guild, "auto_role", with_state(conversion))


APPLIERS = {"autorole": apply, "tagrole": apply}
