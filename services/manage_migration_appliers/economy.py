from __future__ import annotations

from db.repositories.manage_migration_data import import_balances
from modules.economy import read_emoji

from . import apply_config, with_state
from .levels import present_flags


async def apply(bot, guild, conversion) -> None:
    if not conversion.config:
        return
    config = conversion.config
    symbol = config["currency_emoji"]
    if symbol and read_emoji(symbol, guild) is None:
        config = {**config, "currency_emoji": None}
        conversion.report.miss("economy_symbol", symbol=symbol)
    if guild.me is not None and not guild.me.guild_permissions.manage_roles and config["items"]:
        config = {**config, "items": []}
        conversion.report.moved.pop("items", None)
        conversion.report.miss("no_manage_roles")
    await apply_config(bot, guild, "economy", with_state(conversion, config))
    rows = conversion.rows.get("balances")
    if rows:
        await import_balances(bot.db.pool, guild.id, await present_flags(guild, rows))


APPLIERS = {"economy": apply}
