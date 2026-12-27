"""Surveillance as actions: open (from its setup card), pause, resume, end.

Who may run them is the module's rule (Manage Server or a configured role),
checked here: no Discord permission says it. Humans only: watching a person is
never something a shade or the dashboard starts. See
docs/features/SURVEILLANCE.md.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk
from services.surveillance_service import SurveillanceError

KEYWORDS = ("surveillance", "watch", "surveiller")
_HUMAN = frozenset({"human"})


class OpenParams(BaseModel):
    model_config = {"extra": "forbid"}

    user_id: int = Field(..., ge=1, description="The member to watch.")
    draft_id: int = Field(..., ge=1, description="The setup card's draft.")
    mode: Literal["ping", "forum"]
    ping: bool = False
    actions: List[str] = Field(default_factory=list, max_length=20)


class MemberParams(BaseModel):
    model_config = {"extra": "forbid"}

    user_id: int = Field(..., ge=1, description="The watched member.")


def refused(error: SurveillanceError) -> ActionResult:
    return ActionResult("refused", reason=f"modules.surveillance.errors.{error.code}",
                        reason_vars=dict(error.values))


async def allowed(ctx: ActionContext) -> bool:
    service = ctx.bot.surveillance
    module = await ctx.bot.module_manager.get_module_instance(ctx.guild.id, "surveillance")
    if module is not None:
        return module.can_manage(ctx.actor.member)
    perms = getattr(ctx.actor.member, "guild_permissions", None)
    return service is not None and bool(perms and perms.manage_guild)


@action("surveillance.open", module="surveillance", params=OpenParams, risk=Risk.HIGH,
        targets=("user_id",), unranked_targets=("user_id",), surfaces=_HUMAN, delegable=False, private_content=True,
        keywords=KEYWORDS, timeout_s=30.0)
async def open_surveillance(ctx: ActionContext, p: OpenParams) -> ActionResult:
    if not await allowed(ctx):
        return ActionResult.refused("surveillance_staff_only")
    # Watching only reads, so Moddy's own role does not matter (hence unranked):
    # the requester's does.
    target = ctx.guild.get_member(p.user_id)
    module = await ctx.bot.module_manager.get_module_instance(ctx.guild.id, "surveillance")
    if p.user_id == ctx.actor.id:
        return ActionResult.refused("target_self", param="user_id")
    if target is None or not module.outranks(ctx.actor.member, target):
        return ActionResult.refused("hierarchy_member", param="user_id")
    row = await ctx.bot.db.get_surveillance(p.draft_id)
    if (row is None or row["status"] != "draft" or row["guild_id"] != ctx.guild.id
            or row["target_id"] != p.user_id or row["opened_by"] != ctx.actor.id):
        return refused(SurveillanceError("expired"))
    try:
        started = await ctx.bot.surveillance.start(
            ctx.guild, row, mode=p.mode, ping=p.ping, actions=p.actions,
            actor=ctx.actor.member)
    except SurveillanceError as e:
        return refused(e)
    result = ActionResult("ok", data={"id": started["id"]}, done={"user_id": p.user_id},
                          human_key="actions.surveillance.open.human",
                          human_vars={"user": p.user_id})
    result.native = started
    return result


async def _change(ctx: ActionContext, user_id: int, verb: str) -> ActionResult:
    if not await allowed(ctx):
        return ActionResult.refused("surveillance_staff_only")
    service = ctx.bot.surveillance
    try:
        if verb == "end":
            row = await service.end(ctx.guild, user_id, ctx.actor.member)
        else:
            row = await service.set_paused(ctx.guild, user_id, verb == "pause",
                                           ctx.actor.member)
    except SurveillanceError as e:
        return refused(e)
    result = ActionResult("ok", done={"user_id": user_id},
                          human_key=f"actions.surveillance.{verb}.human",
                          human_vars={"user": user_id})
    result.native = row
    return result


@action("surveillance.pause", module=None, params=MemberParams, risk=Risk.MEDIUM,
        surfaces=_HUMAN, delegable=False, keywords=KEYWORDS)
async def pause_surveillance(ctx: ActionContext, p: MemberParams) -> ActionResult:
    return await _change(ctx, p.user_id, "pause")


@action("surveillance.resume", module="surveillance", params=MemberParams, risk=Risk.MEDIUM,
        surfaces=_HUMAN, delegable=False, keywords=KEYWORDS)
async def resume_surveillance(ctx: ActionContext, p: MemberParams) -> ActionResult:
    return await _change(ctx, p.user_id, "resume")


@action("surveillance.end", module=None, params=MemberParams, risk=Risk.MEDIUM,
        surfaces=_HUMAN, delegable=False, keywords=KEYWORDS)
async def end_surveillance(ctx: ActionContext, p: MemberParams) -> ActionResult:
    return await _change(ctx, p.user_id, "end")
