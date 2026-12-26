from __future__ import annotations

from db.repositories.manage_migration_data import import_cases


async def apply(bot, guild, conversion) -> None:
    cases = conversion.rows.get("cases")
    if cases:
        await import_cases(bot.db.pool, guild.id, cases)


APPLIERS = {"sanctions": apply}
