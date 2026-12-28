"""Counting as actions: ``/counting`` and "Set the count" in /config.

See docs/features/COUNTING.md and docs/guides/ACTIONS.md.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk
from core.counting.rules import MAX_COUNT
from modules.counting import MODULE_ID

TOP_SIZE = 10

KEYWORDS = ("counting", "comptage", "compter", "count game", "infini", "conteo",
            "contagem", "zählen", "leaderboard", "classement")


@action("counting.show", module=MODULE_ID, params=NoParams, risk=Risk.READ,
        keywords=KEYWORDS)
async def show_counting(ctx: ActionContext, p: NoParams) -> ActionResult:
    db, guild_id = ctx.bot.db.counting, ctx.guild.id
    state = await db.state(guild_id)
    top = await db.top(guild_id, limit=TOP_SIZE)
    participants = await db.participants(guild_id)
    own = (await db.member(guild_id, ctx.actor.id) if ctx.actor.id
           else {"count": 0, "rank": None})
    result = ActionResult("ok", data={
        "current": state["current"], "next": state["current"] + 1,
        "participants": participants,
        "your_count": own["count"], "your_rank": own["rank"],
        "top": [{"member_id": str(r["user_id"]), "count": r["count"]} for r in top]})
    result.native = {"state": state, "top": top, "member": own, "participants": participants}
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
