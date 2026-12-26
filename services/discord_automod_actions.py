"""Anti-raid lockdown as actions: start it by hand, lift it.

The /config screen, the button under the raid alert and the dashboard all call
these, so the permission check and the ``action_runs`` audit are the same
everywhere. Detection starting a lockdown on its own goes straight to the
service (no one asked for it). See docs/guides/ACTIONS.md.
"""

from __future__ import annotations

from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk
from core.nativeautomod import rules as core
from services.antiraid_service import get_service
from utils.bot_permissions import missing_guild_permissions

MODULE_ID = "discord_automod"

_SURFACES = ("human", "dashboard")
KEYWORDS = ("raid", "antiraid", "lockdown", "verrouillage", "invites", "bloqueo")


async def _settings(ctx: ActionContext) -> dict:
    stored = await ctx.bot.module_manager.get_module_config(ctx.guild.id, MODULE_ID)
    return core.normalize_config(stored)["antiraid"]["lockdown"]


def lockdown_permissions(settings: dict) -> list:
    """What Moddy needs to run a lockdown with these settings."""
    needed = []
    if settings["lock_channels"]:
        needed.append("manage_roles")
    if settings["pause_invites"]:
        needed.append("manage_guild")
    if settings["kick_new_joins"]:
        needed.append("kick_members")
    return needed


@action("discord_automod.lockdown_start", module=None, params=NoParams, risk=Risk.HIGH,
        member_perms=("manage_guild",), surfaces=_SURFACES, delegable=False,
        keywords=KEYWORDS, timeout_s=300.0)
async def lockdown_start(ctx: ActionContext, p: NoParams) -> ActionResult:
    settings = await _settings(ctx)
    needed = lockdown_permissions(settings)
    if not needed:
        return ActionResult.refused("lockdown_empty")
    missing = missing_guild_permissions(ctx.guild, needed)
    if missing:
        return ActionResult.refused("bot_perms", permissions=missing)
    service = get_service(ctx.bot)
    report = await service.start_lockdown(ctx.guild, settings, reason="manual", by=ctx.actor.id)
    if report is None:
        return ActionResult.refused("lockdown_active")
    if report.empty:
        if report.failed or settings["pause_invites"]:
            return ActionResult.failed("discord_forbidden")
        return ActionResult.refused("lockdown_empty")
    await service.announce_lockdown(ctx.guild, report, by=ctx.actor.id)
    result = ActionResult(
        "ok", done={"locked": report.locked, "failed": report.failed,
                    "invites_paused": report.invites_paused},
        human_key="actions.discord_automod.lockdown_start.human",
        human_vars={"locked": report.locked})
    result.native = report
    return result


@action("discord_automod.lockdown_lift", module=None, params=NoParams, risk=Risk.HIGH,
        member_perms=("manage_guild",), surfaces=_SURFACES, delegable=False,
        keywords=KEYWORDS, timeout_s=300.0)
async def lockdown_lift(ctx: ActionContext, p: NoParams) -> ActionResult:
    service = get_service(ctx.bot)
    report = await service.lift_lockdown(ctx.guild)
    if report is None:
        return ActionResult.refused("lockdown_none")
    await service.announce_lift(ctx.guild, report, by=ctx.actor.id)
    result = ActionResult(
        "ok", done={"reopened": report.reopened, "failed": report.failed},
        human_key="actions.discord_automod.lockdown_lift.human",
        human_vars={"reopened": report.reopened})
    result.native = report
    return result
