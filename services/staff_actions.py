"""Staff team as actions: change a rank, declare / decide / cancel an absence.

No Discord permission is declared on the requester: who may act is the module's
own rule (Manage Server and Manage Roles, or a grade that manages the post),
checked by :class:`~services.staff_service.StaffService` together with the
bot's rights (rule 12).
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk

KEYWORDS = ("staff", "équipe", "promote", "promouvoir", "rank", "grade", "derank",
            "rétrograder", "absence")


class RankParams(BaseModel):
    model_config = {"extra": "forbid"}

    user_id: str = Field(..., max_length=20, description="The member whose post changes.")
    kind: Literal["add_post", "promote", "demote", "remove_post", "dismiss"] = Field(
        ..., description="What to do.")
    ladder_id: Optional[str] = Field(None, max_length=16, description="The ladder concerned.")
    grade_id: Optional[str] = Field(None, max_length=16, description="The new grade.")
    reason: Optional[str] = Field(None, max_length=500, description="Why, kept in the history.")


class AbsenceParams(BaseModel):
    model_config = {"extra": "forbid"}

    start: str = Field("", max_length=10, description="First day (DD/MM/YYYY), empty = today.")
    end: str = Field(..., max_length=10, description="Last day (DD/MM/YYYY), included.")
    reason: Optional[str] = Field(None, max_length=500, description="Why.")


class DecideAbsenceParams(BaseModel):
    model_config = {"extra": "forbid"}

    absence_id: str = Field(..., max_length=36, description="The pending request.")
    accept: bool = Field(..., description="True accepts it.")
    reason: Optional[str] = Field(None, max_length=500, description="Told to the member.")


class CancelAbsenceParams(BaseModel):
    model_config = {"extra": "forbid"}

    absence_id: str = Field(..., max_length=36, description="The absence to cancel.")


def _service(ctx: ActionContext):
    from services.staff_service import get_service

    return ctx.extras.get("service") or get_service(ctx.bot)


def _refused(code: str) -> ActionResult:
    return ActionResult("refused", reason=f"modules.staff.errors.{code}")


@action("staff.rank", module="staff", params=RankParams, risk=Risk.HIGH,
        surfaces=("human", "dashboard"), keywords=KEYWORDS, timeout_s=30.0,
        private_content=True)
async def rank(ctx: ActionContext, p: RankParams) -> ActionResult:
    from core.staff import rules

    service = _service(ctx)
    code, event = await service.change(
        ctx.guild, ctx.actor.member, int(p.user_id), p.kind, ladder_id=p.ladder_id,
        grade_id=p.grade_id, reason=p.reason,
        source="dashboard" if ctx.actor.surface == "dashboard" else "command")
    if code:
        return _refused(code)
    data = {}
    if ctx.actor.surface == "dashboard":
        config, _ = await service.config(ctx.guild.id)
        member = await ctx.guild.fetch_member(int(p.user_id))
        data["posts"] = [{"ladder_id": x.ladder["id"], "grade_id": x.grade["id"]}
                         for x in rules.posts_of(config, [r.id for r in member.roles])]
    return ActionResult("ok", done={"user_id": p.user_id, "kind": event["kind"]}, data=data,
                        human_key=f"modules.staff.done.{event['kind']}", native=event)


@action("staff.absence", module="staff", params=AbsenceParams, risk=Risk.LOW,
        surfaces=("human",), keywords=KEYWORDS, private_content=True)
async def absence(ctx: ActionContext, p: AbsenceParams) -> ActionResult:
    code, row = await _service(ctx).declare_absence(
        ctx.guild, ctx.actor.member, start=p.start, end=p.end, reason=p.reason)
    if code:
        return _refused(code)
    return ActionResult("ok", done={"absence_id": str(row["id"]), "status": row["status"]},
                        human_key=f"modules.staff.done.absence_{row['status']}", native=row)


def _absence_result(code, row) -> ActionResult:
    if code:
        return _refused(code)
    from services.staff_service import absence_json

    return ActionResult("ok", done={"absence_id": str(row["id"]), "status": row["status"]},
                        data={"absence": absence_json(row)},
                        human_key=f"modules.staff.done.absence_{row['status']}", native=row)


@action("staff.absence_decide", module="staff", params=DecideAbsenceParams, risk=Risk.MEDIUM,
        surfaces=("human", "dashboard"), keywords=KEYWORDS, private_content=True)
async def absence_decide(ctx: ActionContext, p: DecideAbsenceParams) -> ActionResult:
    return _absence_result(*await _service(ctx).decide_absence(
        ctx.guild, p.absence_id, ctx.actor.member, accept=p.accept, reason=p.reason))


@action("staff.absence_cancel", module="staff", params=CancelAbsenceParams, risk=Risk.LOW,
        surfaces=("human", "dashboard"), keywords=KEYWORDS)
async def absence_cancel(ctx: ActionContext, p: CancelAbsenceParams) -> ActionResult:
    return _absence_result(*await _service(ctx).cancel_absence(
        ctx.guild, p.absence_id, ctx.actor.member))
