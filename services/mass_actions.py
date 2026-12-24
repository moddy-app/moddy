"""Mass actions as actions: preview, the five kinds, stop.

Two steps on purpose. ``mass.preview`` only reads and says who is concerned;
``mass.<kind>`` starts what that preview found (its ``plan``), so nobody can
start a mass action without having seen its size. Roles need Manage
Roles; everything else is for the server owner only. Humans only: a shade or the dashboard gets no
mass action from here. The work itself lives in
``services/mass_action_service.py``. See docs/features/MASS_ACTIONS.md.
"""

from __future__ import annotations

import logging
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from actions import guard, registry
from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk
from core.massactions.core import (
    ADD_ROLE, BAN, DELEGATED_KINDS, FILTERED_TARGETS, KICK, KINDS, LIST, LIST_KINDS, PERMISSION, REMOVE_ROLE,
    ROLE_KINDS, TARGETS, UNBAN_ALL, is_sensitive,
)
from services.mass_action_service import PlanError, build_plan, role_problem

logger = logging.getLogger("moddy.mass_actions")

HUMAN = ("human",)
#: Reading a very large server goes page by page. Under the 15 minutes an
#: interaction can still be answered.
PREVIEW_TIMEOUT_S = 13 * 60


class PreviewParams(BaseModel):
    model_config = {"extra": "forbid"}

    kind: Literal[KINDS] = Field(..., description="The mass action to prepare.")
    target: Optional[Literal[TARGETS]] = Field(None, description=(
        "Who: a pasted list, or a part of the server. Ban and kick only take a list."))
    role_id: Optional[int] = Field(None, ge=1, description="The role to give or take.")
    filter_role_id: Optional[int] = Field(None, ge=1, description=(
        "The role that mass_with_role / mass_without_role look at."))
    members: Optional[str] = Field(None, max_length=6000, description=(
        "Mentions or ids separated by spaces, commas or new lines."))
    member_ids: List[int] = Field(default_factory=list, max_length=25, description=(
        "Members picked in a list."))
    reason: Optional[str] = Field(None, max_length=300, description="Written in the audit log.")


def _owner_needed(ctx: ActionContext, kind: str, role=None) -> Optional[ActionResult]:
    """What only the server owner may do, whatever permissions someone holds
    (Administrator included): bans, kicks, and giving a role with staff permissions."""
    if ctx.guild is not None and ctx.actor.id == ctx.guild.owner_id:
        return None
    if kind not in DELEGATED_KINDS:
        return ActionResult.refused("mass_owner_only")
    if kind == ADD_ROLE and is_sensitive(role):
        return ActionResult.refused("mass_role_sensitive")
    return None


def static_refusal(kind: str, ctx: ActionContext, role=None) -> Optional[ActionResult]:
    """Who may run ``mass.<kind>``, checked before asking for anything."""
    return (_owner_needed(ctx, kind, role)
            or guard.check_static(registry.get(f"mass.{kind}"), ctx))


def _incoherent(p: PreviewParams) -> Optional[str]:
    """Options that contradict each other are refused, never ignored: ignoring
    one could touch far more members than meant."""
    if p.kind == UNBAN_ALL:
        return None
    if p.kind in LIST_KINDS and p.target != LIST:
        return "mass_list_only"
    if p.target is None:
        return "mass_list_empty"
    if (p.members or p.member_ids) and p.target != LIST:
        return "mass_list_unused"
    if p.target in FILTERED_TARGETS and p.filter_role_id is None:
        return "mass_filter_needed"
    if p.filter_role_id is not None and p.target not in FILTERED_TARGETS:
        return "mass_filter_unused"
    return None


@action("mass.preview", module=None, params=PreviewParams, risk=Risk.READ, surfaces=HUMAN,
        timeout_s=PREVIEW_TIMEOUT_S)
async def preview(ctx: ActionContext, p: PreviewParams) -> ActionResult:
    refusal = static_refusal(p.kind, ctx, ctx.guild.get_role(p.role_id or 0))
    if refusal is not None:
        return refusal
    code = _incoherent(p)
    role = None
    if code is None and p.kind in ROLE_KINDS:
        role = ctx.guild.get_role(p.role_id or 0)
        code = role_problem(ctx.guild, ctx.actor.member, role)
    if code is not None:
        return ActionResult.refused(code)
    if await ctx.bot.db.get_mass_action(guild_id=ctx.guild.id) is not None:
        return ActionResult.refused("mass_busy")
    try:
        plan = await build_plan(
            ctx.guild, ctx.actor.member, p.kind, target=p.target, role=role,
            filter_role_id=p.filter_role_id, members=p.members, member_ids=p.member_ids,
            reason=p.reason, on_progress=ctx.extras.get("on_progress"))
    except PlanError as exc:
        return ActionResult.refused(exc.code)
    if plan.ids:
        ctx.bot.mass_actions.plans.add(plan)
    counts = plan.counts
    return ActionResult("ok", native=plan, data={
        "concerned": len(plan.ids), "unchanged": counts.unchanged,
        "protected": counts.protected, "unknown": counts.unknown, "outside": counts.outside,
        "unreadable": len(counts.unreadable)})


class StartParams(BaseModel):
    model_config = {"extra": "forbid"}

    plan: str = Field(..., max_length=32, description="The preview the moderator confirmed.")


async def _start(ctx: ActionContext, p: StartParams, kind: str) -> ActionResult:
    runner = ctx.bot.mass_actions
    plan = runner.plans.get(p.plan)
    if (plan is None or plan.kind != kind or plan.guild_id != ctx.guild.id
            or plan.actor_id != ctx.actor.id):
        return ActionResult.refused("mass_expired")
    # The server or the role may have changed since the preview.
    refusal = _owner_needed(ctx, kind, ctx.guild.get_role(plan.role_id or 0))
    if refusal is not None:
        return refusal
    if kind in ROLE_KINDS:
        code = role_problem(ctx.guild, ctx.actor.member, ctx.guild.get_role(plan.role_id))
        if code is not None:
            return ActionResult.refused(code)
    job = await runner.reserve(plan)
    if job is None:
        return ActionResult.refused("mass_busy")
    # The message carries the only Stop button: without it, nothing starts.
    message = await _post(ctx, job)
    if message is None:
        await ctx.bot.db.delete_mass_action(job.id)
        return ActionResult.failed("mass_no_message")
    runner.plans.pop(plan.token)
    await runner.launch(job, message)
    done = {"mass_action": job.id, "members": job.total, "target": plan.target}
    if plan.role_id:
        done["role_id"] = str(plan.role_id)
    if plan.filter_role_id:
        done["filter_role_id"] = str(plan.filter_role_id)
    if plan.reason:
        done["reason"] = plan.reason
    return ActionResult("ok", done=done, data=dict(done), native=job)


async def _post(ctx: ActionContext, job):
    post = ctx.extras.get("post")
    if post is None:
        return None
    try:
        return await post(job)
    except Exception as exc:  # noqa: BLE001 - whatever the reason, nothing starts
        logger.warning("mass action %s: message not posted: %r", job.id, exc)
        return None


def _declare(kind: str, risk: Risk) -> None:
    @action(f"mass.{kind}", module=None, params=StartParams, risk=risk,
            member_perms=(PERMISSION[kind],), bot_perms=(PERMISSION[kind],), surfaces=HUMAN,
            delegable=False, always_confirm=True, timeout_s=30.0)
    async def start(ctx: ActionContext, p: StartParams) -> ActionResult:
        return await _start(ctx, p, kind)


for _kind, _risk in ((ADD_ROLE, Risk.HIGH), (REMOVE_ROLE, Risk.HIGH), (KICK, Risk.CRITICAL),
                     (BAN, Risk.CRITICAL), (UNBAN_ALL, Risk.CRITICAL)):
    _declare(_kind, _risk)


class StopParams(BaseModel):
    model_config = {"extra": "forbid"}

    mass_action: int = Field(..., ge=1, description="The mass action to stop.")


@action("mass.stop", module=None, params=StopParams, risk=Risk.LOW, surfaces=HUMAN,
        delegable=False)
async def stop(ctx: ActionContext, p: StopParams) -> ActionResult:
    """Whoever could have started it may stop it, not only its author."""
    row = await ctx.bot.db.get_mass_action(action_id=p.mass_action, guild_id=ctx.guild.id)
    if row is None:
        return ActionResult.refused("mass_gone")
    refusal = _owner_needed(ctx, row["kind"], ctx.guild.get_role(row["role_id"] or 0))
    if refusal is not None:
        return refusal
    needed = PERMISSION[row["kind"]]
    if not getattr(ctx.actor.member.guild_permissions, needed, False):
        return ActionResult.refused("member_perms", permissions=[needed])
    job = await ctx.bot.mass_actions.cancel(p.mass_action, ctx.actor.id)
    if job is None:
        return ActionResult.refused("mass_gone")
    return ActionResult("ok", native=job, done={"mass_action": job.id, "position": job.position},
                        data={"mass_action": job.id, "position": job.position})
