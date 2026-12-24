"""Levels as actions: ``/level``, ``/leaderboard`` and the staff ``/levels`` commands.

The commands call these through the slash adapter (``cogs/levels.py``), so the
module state, the permissions and the ``action_runs`` audit (who gave XP to
whom, and how much) are the same for every surface. See docs/guides/ACTIONS.md.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk
from core.levels.scale import XP_CEILING
from modules.levels import MODULE_ID, level_name, scale_of

PAGE_SIZE = 10

KEYWORDS = ("level", "niveau", "nivel", "nível", "xp", "rank", "rang", "leaderboard",
            "classement", "ranking", "rangliste")


async def _config(ctx: ActionContext) -> dict:
    return (await ctx.bot.module_manager.get_module_instance(ctx.guild.id, MODULE_ID)).config


async def _member(ctx: ActionContext, member_id: int):
    from utils.members import get_or_fetch_member
    return await get_or_fetch_member(ctx.guild, member_id)


class ShowLevelParams(BaseModel):
    model_config = {"extra": "forbid"}

    member_id: Optional[int] = Field(None, ge=1, description=(
        "Discord id of the member to look at; leave out for the requester."))


@action("levels.show", module=MODULE_ID, params=ShowLevelParams, risk=Risk.READ,
        keywords=KEYWORDS)
async def show_level(ctx: ActionContext, p: ShowLevelParams) -> ActionResult:
    member_id = p.member_id or ctx.actor.id
    row = await ctx.bot.db.levels.get(ctx.guild.id, member_id)
    config = await _config(ctx)
    here = scale_of(config).progress(row["xp"])
    data = {"member_id": str(member_id), "level": here.level,
            "level_name": level_name(config, here.level), "xp": row["xp"],
            "rank": row["rank"], "max_level_reached": here.at_max}
    if here.needed:
        data["xp_to_next_level"] = here.needed - here.current
    result = ActionResult("ok", data=data)
    result.native = {"progress": here, "config": config, **row}
    return result


class LeaderboardParams(BaseModel):
    model_config = {"extra": "forbid"}

    page: int = Field(1, ge=1, le=100_000, description=f"Page of {PAGE_SIZE} members, from 1.")


@action("levels.leaderboard", module=MODULE_ID, params=LeaderboardParams, risk=Risk.READ,
        keywords=KEYWORDS)
async def leaderboard(ctx: ActionContext, p: LeaderboardParams) -> ActionResult:
    db = ctx.bot.db.levels
    config = await _config(ctx)
    scale = scale_of(config)
    total = await db.count(ctx.guild.id)
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(p.page, pages)   # the list may have shrunk since the page was drawn
    offset = (page - 1) * PAGE_SIZE
    rows = [{"rank": offset + index, "member_id": row["member_id"], "xp": row["xp"],
             "level": scale.level_for(row["xp"])}
            for index, row in enumerate(
                await db.top(ctx.guild.id, limit=PAGE_SIZE, offset=offset), start=1)]
    for row in rows:
        row["level_name"] = level_name(config, row["level"])
    own = await db.get(ctx.guild.id, ctx.actor.id) if ctx.actor.id else {"rank": None}
    result = ActionResult("ok", data={
        "page": page, "pages": pages, "ranked_members": total, "your_rank": own["rank"],
        "members": [{**row, "member_id": str(row["member_id"])} for row in rows]})
    result.native = {"page": page, "pages": pages, "rows": rows, "own_rank": own["rank"]}
    return result


class EditXpParams(BaseModel):
    model_config = {"extra": "forbid"}

    member_id: int = Field(..., ge=1, description="Discord id of the member to change.")
    operation: Literal["add", "remove", "set"] = Field(..., description=(
        "add or remove an amount, or set the exact value."))
    amount: int = Field(..., ge=0, le=XP_CEILING, description="How much, in the chosen unit.")
    unit: Literal["xp", "levels"] = Field("xp", description=(
        "xp points, or whole levels (the member then starts at the beginning of the level)."))


# No ``targets``: XP is not a sanction, a manager may correct anyone's level,
# their own included. The reward roles still follow Moddy's own hierarchy.
@action("levels.edit_xp", module=MODULE_ID, params=EditXpParams, risk=Risk.MEDIUM,
        member_perms=("manage_guild",), keywords=KEYWORDS)
async def edit_xp(ctx: ActionContext, p: EditXpParams) -> ActionResult:
    module = await ctx.bot.module_manager.get_module_instance(ctx.guild.id, MODULE_ID)
    scale = scale_of(module.config)
    if p.unit == "levels" and not scale.last:
        return ActionResult.refused("levels_none")
    if p.unit == "levels" and p.operation == "set" and p.amount > scale.last:
        return ActionResult.refused("levels_ceiling", max=scale.last)
    member = await _member(ctx, p.member_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="member_id")
    if member.bot:
        return ActionResult.refused("levels_bot")

    db, guild_id, cap = ctx.bot.db.levels, ctx.guild.id, XP_CEILING
    if p.unit == "xp" and p.operation != "set":
        delta = p.amount if p.operation == "add" else -p.amount
        before, after = await db.add_xp(guild_id, member.id, delta, cap=cap)
    else:
        value = p.amount
        if p.unit == "levels":
            current = scale.level_for((await db.get(guild_id, member.id))["xp"])
            level = {"add": current + p.amount, "remove": current - p.amount,
                     "set": p.amount}[p.operation]
            value = scale.xp_for(level)   # the last level at most
        before, after = await db.set_xp(guild_id, member.id, min(value, cap))
    await module.apply_change(member, before, after)
    return ActionResult(
        "ok",
        done={"member_id": str(member.id), "xp_before": before, "xp_after": after},
        data={"member_id": str(member.id), "xp_before": before, "xp_after": after,
              "level_before": scale.level_for(before), "level_after": scale.level_for(after)},
        human_key="actions.levels.edit_xp.human",
        human_vars={"before": before, "after": after, "level_before": scale.level_for(before),
                    "level_after": scale.level_for(after)},
        native=member)
