"""What Moddy knows about a member, for the conditions of a position.

Each fact is read on its own: one that cannot be (module off, database error,
nothing tracked) is left out, and its condition shows as not verified instead of
refusing anybody. The pure evaluation is ``core/recruitment/requirements.py``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

from utils.guild_tags import guild_has_tag, wears_tag

logger = logging.getLogger("moddy.recruitment.requirements")


def _days_since(value: Optional[datetime]) -> Optional[int]:
    if value is None:
        return None
    return max(0, (datetime.now(timezone.utc) - value).days)


async def _module(bot, guild_id: int, module_id: str):
    """The running module of this server, or ``None``."""
    manager = getattr(bot, "module_manager", None)
    if manager is None:
        return None
    module = await manager.get_module_instance(guild_id, module_id)
    return module if module is not None and module.enabled else None


async def _level(bot, guild, member) -> Optional[int]:
    from modules.levels import normalize_config, scale_of

    module = await _module(bot, guild.id, "levels")
    if module is None:
        return None
    scale = scale_of(normalize_config(module.config))
    if not scale.last:
        return None
    return scale.level_for((await bot.db.levels.get(guild.id, member.id))["xp"])


async def _balance(bot, guild, member) -> Optional[int]:
    from core.economy.money import scope_of
    from modules.economy import normalize_config

    module = await _module(bot, guild.id, "economy")
    if module is None:
        return None
    scope = scope_of(normalize_config(module.config)["currency"], guild.id)
    return (await bot.db.economy.get(guild.id, scope, member.id))["balance"]


async def _invites(bot, guild, member) -> Optional[int]:
    if not await invites_tracked(bot, guild.id):
        return None
    return await bot.db.count_recruitment_invites(guild.id, member.id)


async def invites_tracked(bot, guild_id: int) -> bool:
    activity = getattr(bot, "activity_rewards", None)
    return bool(activity is not None and await activity.rewarding(guild_id, "invite"))


async def currency_info(bot, guild_id: int, locale: str) -> Optional[Dict[str, Any]]:
    """``{name, emoji}`` of the server's money, ``None`` when Economy is off."""
    from core.economy.money import currency_of
    from modules.economy import normalize_config

    try:
        module = await _module(bot, guild_id, "economy")
        if module is None:
            return None
        currency = await currency_of(bot, normalize_config(module.config), locale)
        return {"name": currency.name, "emoji": currency.symbol}
    except Exception as exc:
        logger.debug("No currency for %s: %s", guild_id, exc)
        return None


async def unavailable_types(bot, guild) -> Dict[str, str]:
    """Types that cannot be verified here -> ``module_off`` / ``no_tag`` /
    ``not_tracked``."""
    out: Dict[str, str] = {}
    try:
        for kind, module_id in (("level", "levels"), ("balance", "economy"),
                                ("altguard", "altguard")):
            if await _module(bot, guild.id, module_id) is None:
                out[kind] = "module_off"
        if not guild_has_tag(guild):
            out["server_tag"] = "no_tag"
        if not await invites_tracked(bot, guild.id):
            out["invites"] = "not_tracked"
    except Exception as exc:
        logger.warning("Could not tell which conditions work in %s: %s", guild.id, exc)
    return out


async def collect(bot, guild, member, types: Iterable[str],
                  *, position_id: str) -> Dict[str, Any]:
    """The facts needed by these condition types (absent = unknown)."""
    types = set(types)
    facts: Dict[str, Any] = {}

    async def read(key: str, coroutine) -> None:
        try:
            value = await coroutine
        except Exception as exc:
            logger.warning("Could not read %s of %s in %s: %s", key, member.id, guild.id, exc)
            return
        if value is not None:
            facts[key] = value

    async def read_days(key: str, coroutine) -> None:
        """"Never" (``None``) is an answer here, not a missing one."""
        try:
            facts[key] = _days_since(await coroutine)
        except Exception as exc:
            logger.warning("Could not read %s of %s in %s: %s", key, member.id, guild.id, exc)

    if "level" in types:
        await read("level", _level(bot, guild, member))
    if "balance" in types:
        await read("balance", _balance(bot, guild, member))
    if "invites" in types:
        await read("invites", _invites(bot, guild, member))
    if "server_days" in types and getattr(member, "joined_at", None):
        facts["server_days"] = _days_since(member.joined_at)
    if "account_days" in types and getattr(member, "created_at", None):
        facts["account_days"] = _days_since(member.created_at)
    if types & {"role", "not_role"}:
        facts["roles"] = {role.id for role in getattr(member, "roles", []) or []}
    if "boosting" in types:
        facts["boosting"] = getattr(member, "premium_since", None) is not None
    if "server_tag" in types and guild_has_tag(guild):
        facts["server_tag"] = wears_tag(member, guild.id)
    if "altguard" in types:
        async def verified():
            if await _module(bot, guild.id, "altguard") is None:
                return None
            return await bot.db.is_altguard_verified(guild.id, member.id)
        await read("altguard", verified())
    if "no_sanction" in types:
        await read_days("sanction_days",
                        bot.db.last_recruitment_blocking_sanction(guild.id, member.id))
    if "cooldown" in types:
        await read_days("refused_days",
                        bot.db.last_recruitment_refusal(guild.id, member.id, position_id))
    return facts
