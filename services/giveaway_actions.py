"""Giveaways as actions: ``/giveaway`` and the Enter button.

Running giveaways is for Manage Server or the roles picked in /config, which
``member_perms`` cannot express: the handlers check it themselves.
See docs/features/GIVEAWAYS.md and docs/guides/ACTIONS.md.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk
from core.giveaways import rules as core
from modules.giveaways import MODULE_ID, GiveawaysModule
from services.giveaway_service import GiveawayError

KEYWORDS = ("giveaway", "giveaways", "concours", "tirage", "sorteo", "sorteio",
            "gewinnspiel", "prize", "lot")

_HUMAN = frozenset({"human"})


def refused(error: GiveawayError) -> ActionResult:
    return ActionResult("refused", reason=f"modules.giveaways.errors.{error.code}",
                        reason_vars=dict(error.values))


async def may_manage(ctx: ActionContext) -> bool:
    module = await ctx.bot.module_manager.get_module_instance(ctx.guild.id, MODULE_ID)
    if module is None:   # configuration deleted: Manage Server still runs what is left
        module = GiveawaysModule(ctx.bot, ctx.guild.id)
    return module.can_manage(ctx.actor.member)


def _staff_only() -> ActionResult:
    return refused(GiveawayError("staff_only"))


def _done(row, key: Optional[str] = None, **values) -> ActionResult:
    result = ActionResult("ok", data={"id": row["id"]}, done={"giveaway_id": row["id"]})
    if key:
        result.human_key = f"actions.giveaways.{key}.human"
        result.human_vars = {"id": row["id"], **values}
    result.native = row
    return result


class CreateParams(BaseModel):
    model_config = {"extra": "forbid"}

    channel_id: int = Field(..., ge=1, description="Channel the giveaway is posted in.")
    prize: str = Field(..., min_length=1, max_length=core.MAX_PRIZE, description="What to win.")
    duration: str = Field(..., max_length=40, description=(
        "How long it runs, like 30m, 2h or 3d (1 minute to 60 days)."))
    winners: int = Field(1, ge=1, le=core.MAX_WINNERS, description="How many winners.")
    required_role_id: Optional[int] = Field(None, ge=1, description="Role needed to enter.")
    required_role_2_id: Optional[int] = Field(None, ge=1, description="Second role.")
    any_role: bool = Field(False, description="One of the two roles is enough.")
    forbidden_role_id: Optional[int] = Field(None, ge=1, description="Role that cannot enter.")
    bonus_role_id: Optional[int] = Field(None, ge=1, description="Role with more chances.")
    bonus_chances: int = Field(2, ge=2, le=core.MAX_BONUS_CHANCES,
                               description="Chances of the bonus role.")
    messages: Optional[int] = Field(None, ge=1, le=core.MAX_MESSAGES, description=(
        "Messages to send after the start to be able to enter."))
    counted: Optional[int] = Field(None, ge=1, le=core.MAX_COUNTED, description=(
        "Right numbers to have counted in the counting channel to be able to enter."))
    account_days: Optional[int] = Field(None, ge=1, le=core.MAX_AGE_DAYS,
                                        description="Minimum age of the Discord account.")
    member_days: Optional[int] = Field(None, ge=1, le=core.MAX_AGE_DAYS,
                                       description="Minimum days on the server.")
    max_entries: Optional[int] = Field(None, ge=1, le=core.MAX_ENTRIES,
                                       description="Entries accepted at most.")


@action("giveaways.create", module=MODULE_ID, params=CreateParams, risk=Risk.MEDIUM,
        bot_perms=("view_channel", "send_messages", "read_message_history"),
        scope="channel", channel_param="channel_id", surfaces=_HUMAN, delegable=False,
        keywords=KEYWORDS, timeout_s=20.0)
async def create_giveaway(ctx: ActionContext, p: CreateParams) -> ActionResult:
    if not await may_manage(ctx):
        return _staff_only()
    try:
        duration = core.parse_duration(p.duration)
    except ValueError:
        return refused(GiveawayError("duration"))
    channel = ctx.guild.get_channel_or_thread(p.channel_id)
    if channel is None or not hasattr(channel, "send"):
        return refused(GiveawayError("channel"))
    perms = channel.permissions_for(ctx.actor.member)
    if not (perms.view_channel and perms.send_messages):
        return refused(GiveawayError("channel"))
    conditions = p.model_dump(include={
        "any_role", "forbidden_role_id", "bonus_role_id", "bonus_chances", "messages",
        "counted", "account_days", "member_days", "max_entries"})
    conditions["required_role_ids"] = [p.required_role_id, p.required_role_2_id]
    if p.counted:   # nobody could meet it on a server that does not count
        counting = await ctx.bot.module_manager.get_module_instance(ctx.guild.id, "counting")
        if counting is None or not counting.enabled:
            return refused(GiveawayError("counting_off"))
    try:
        row = await ctx.bot.giveaways.create(
            ctx.guild, channel, ctx.actor.id, prize=p.prize.strip(), winners=p.winners,
            duration=duration, conditions=conditions)
    except GiveawayError as e:
        return refused(e)
    return _done(row, "create", channel=p.channel_id)


class GiveawayParams(BaseModel):
    model_config = {"extra": "forbid"}

    giveaway_id: int = Field(..., ge=1, le=2**62, description="Number of the giveaway.")


class RerollParams(GiveawayParams):
    winners: int = Field(1, ge=1, le=core.MAX_WINNERS, description="How many new winners.")


async def _managed(ctx: ActionContext, giveaway_id: int, do) -> ActionResult:
    """The shared shape: rights, the giveaway of this server, then ``do(row)``."""
    if not await may_manage(ctx):
        return _staff_only()
    try:
        row = await ctx.bot.giveaways.of_guild(ctx.guild.id, giveaway_id)
        return await do(row)
    except GiveawayError as e:
        return refused(e)


@action("giveaways.end", module=None, params=GiveawayParams, risk=Risk.MEDIUM,
        surfaces=_HUMAN, delegable=False, keywords=KEYWORDS, timeout_s=60.0)
async def end_giveaway(ctx: ActionContext, p: GiveawayParams) -> ActionResult:
    async def do(row):
        ended = await ctx.bot.giveaways.end(row["id"])
        return _done(ended, "end")

    return await _managed(ctx, p.giveaway_id, do)


@action("giveaways.reroll", module=None, params=RerollParams, risk=Risk.MEDIUM,
        surfaces=_HUMAN, delegable=False, keywords=KEYWORDS, timeout_s=60.0)
async def reroll_giveaway(ctx: ActionContext, p: RerollParams) -> ActionResult:
    async def do(row):
        await ctx.bot.giveaways.reroll(row, p.winners)
        return _done(row, "reroll")

    return await _managed(ctx, p.giveaway_id, do)


@action("giveaways.pause", module=None, params=GiveawayParams, risk=Risk.MEDIUM,
        surfaces=_HUMAN, delegable=False, keywords=KEYWORDS)
async def pause_giveaway(ctx: ActionContext, p: GiveawayParams) -> ActionResult:
    async def do(row):
        return _done(await ctx.bot.giveaways.pause(row, True), "pause")

    return await _managed(ctx, p.giveaway_id, do)


@action("giveaways.resume", module=None, params=GiveawayParams, risk=Risk.MEDIUM,
        surfaces=_HUMAN, delegable=False, keywords=KEYWORDS)
async def resume_giveaway(ctx: ActionContext, p: GiveawayParams) -> ActionResult:
    async def do(row):
        return _done(await ctx.bot.giveaways.pause(row, False), "resume")

    return await _managed(ctx, p.giveaway_id, do)


@action("giveaways.delete", module=None, params=GiveawayParams, risk=Risk.HIGH,
        surfaces=_HUMAN, delegable=False, keywords=KEYWORDS)
async def delete_giveaway(ctx: ActionContext, p: GiveawayParams) -> ActionResult:
    async def do(row):
        await ctx.bot.giveaways.delete(row)
        return _done(row, "delete")

    return await _managed(ctx, p.giveaway_id, do)


@action("giveaways.list", module=None, params=NoParams, risk=Risk.READ, keywords=KEYWORDS)
async def list_giveaways(ctx: ActionContext, p: NoParams) -> ActionResult:
    rows = await ctx.bot.db.giveaways.running(ctx.guild.id)
    result = ActionResult("ok", data={"giveaways": [
        {"id": r["id"], "prize": r["prize"], "status": r["status"], "entries": r["entries"],
         "ends_at": r["ends_at"].isoformat()} for r in rows]})
    result.native = rows
    return result


@action("giveaways.enter", module=None, params=GiveawayParams, risk=Risk.LOW,
        surfaces=_HUMAN, delegable=False, keywords=KEYWORDS)
async def enter_giveaway(ctx: ActionContext, p: GiveawayParams) -> ActionResult:
    """Enter, or leave when already in (what the button does)."""
    try:
        row = await ctx.bot.giveaways.of_guild(ctx.guild.id, p.giveaway_id)
        entered, chances = await ctx.bot.giveaways.toggle_entry(row, ctx.actor.member)
    except GiveawayError as e:
        return refused(e)
    result = ActionResult("ok", done={"giveaway_id": row["id"], "entered": entered})
    result.native = (entered, chances)
    return result
