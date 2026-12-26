"""AutoMod and anti-raid: save the module's config, then let it write its rules
into Discord (what its own screen does)."""

from __future__ import annotations

from . import apply_config

MODULE_ID = "discord_automod"
#: Statuses of ``reconcile`` (services/discord_automod_service.py) that leave a
#: protection without its Discord rule.
REFUSED = ("limit", "forbidden", "rejected")


def _active(config: dict) -> bool:
    """Something is switched on. Both Manage modules share one module state: one
    of them being off must not pause the other."""
    for group in ("protections", "filters"):
        if any(rule.get("enabled") for rule in (config.get(group) or {}).values()):
            return True
    raid = config.get("antiraid") or {}
    return any((raid.get(key) or {}).get("enabled")
               for key in ("mass_join", "young_accounts", "suspicious"))


async def apply(bot, guild, conversion) -> None:
    config = {**conversion.config,
              "state": "active" if _active(conversion.config) else "paused"}
    await apply_config(bot, guild, MODULE_ID, config)
    module = await bot.module_manager.get_module_instance(guild.id, MODULE_ID)
    if module is None:
        return
    # The rules live in Discord: a refusal there means the server is not protected.
    for rule, status in (await module.apply_rules() or {}).items():
        if status in REFUSED:
            conversion.report.miss("automod_rule_refused", protection=rule, reason=status)


APPLIERS = {"automod": apply, "antiraid": apply}
