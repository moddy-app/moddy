"""Counting as actions: ``/counting`` and "Set the count" in /config.

See docs/features/COUNTING.md and docs/guides/ACTIONS.md.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk
from core.counting import rules as core
from core.counting.rules import MAX_COUNT
from modules.counting import MODULE_ID

TOP_SIZE = 10

KEYWORDS = ("counting", "comptage", "compter", "count game", "infini", "conteo",
            "contagem", "zählen", "leaderboard", "classement")


class ShowParams(BaseModel):
    model_config = {"extra": "forbid"}

    member_id: Optional[int] = Field(None, ge=1, description=(
        "Discord id of the member to look at; leave out for the requester."))
    period: Literal["total", "week"] = Field("total", description=(
        "Leaderboard: since the start, or this week (from Monday, UTC)."))


@action("counting.show", module=MODULE_ID, params=ShowParams, risk=Risk.READ,
        keywords=KEYWORDS)
async def show_counting(ctx: ActionContext, p: ShowParams) -> ActionResult:
    db, guild_id = ctx.bot.db.counting, ctx.guild.id
    module = await ctx.bot.module_manager.get_module_instance(guild_id, MODULE_ID)
    settings = module.settings
    week = core.week_start()
    member_id = p.member_id or ctx.actor.id
    nothing = {"count": 0, "rank": None}

    state = await db.state(guild_id)
    if p.period == "week":
        top = await db.week_top(guild_id, week, limit=TOP_SIZE)
        participants = await db.week_participants(guild_id, week)
    else:
        top = await db.top(guild_id, limit=TOP_SIZE)
        participants = await db.participants(guild_id)
    total = await db.member(guild_id, member_id) if member_id else nothing
    weekly = await db.week_member(guild_id, member_id, week) if member_id else nothing
    result = ActionResult("ok", data={
        "current": state["current"], "next": state["current"] + 1, "goal": settings["goal"],
        "period": p.period, "participants": participants,
        "member_id": str(member_id) if member_id else None,
        "member_count": total["count"], "member_rank": total["rank"],
        "member_week_count": weekly["count"], "member_week_rank": weekly["rank"],
        "top": [{"member_id": str(r["user_id"]), "count": r["count"]} for r in top]})
    result.native = {
        "state": state, "top": top, "participants": participants, "period": p.period,
        "week": week, "goal": settings["goal"],
        # "Your position" reads the period shown.
        "member": weekly if p.period == "week" else total, "week_member": weekly,
        "milestone": core.next_milestone(settings["milestones"], total["count"])}
    return result


class SetCountParams(BaseModel):
    model_config = {"extra": "forbid"}

    current: int = Field(..., ge=0, le=MAX_COUNT, description=(
        "Last number counted: the next one will be this plus one."))


@action("counting.set_count", module=MODULE_ID, params=SetCountParams, risk=Risk.MEDIUM,
        member_perms=("manage_guild",), keywords=KEYWORDS)
async def set_count(ctx: ActionContext, p: SetCountParams) -> ActionResult:
    db, guild_id = ctx.bot.db.counting, ctx.guild.id
    before = await db.state(guild_id)
    await db.set_count(guild_id, p.current)
    done = {"current_before": before["current"], "current": p.current}
    return ActionResult("ok", done=done, data=dict(done),
                        human_key="actions.counting.set_count.human",
                        human_vars={"current": p.current, "next": p.current + 1})
