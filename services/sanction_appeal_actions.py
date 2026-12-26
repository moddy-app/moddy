"""Sanction appeals as actions: send one, decide one.

No Discord permission is declared on either: the member who appeals is no
longer in the server, and who may decide is the module's own rule (Ban Members
or one of its reviewer roles). The rules and the bot's permissions are checked
by :class:`~services.sanction_appeal_service.SanctionAppealService`, which is
why they are not stricter here than on the card (rule 12).
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk

KEYWORDS = ("appeal", "appel", "recours", "débannissement", "unban request")


class SubmitParams(BaseModel):
    model_config = {"extra": "forbid"}

    reference: str = Field(..., max_length=32, description="The case being appealed.")
    version: str = Field(..., max_length=32,
                         description="The version of the form that was filled in.")
    answers: List[List[str]] = Field(
        ..., max_length=5, description="One list of answers per step of the form.")


class DecideParams(BaseModel):
    model_config = {"extra": "forbid"}

    appeal_id: str = Field(..., max_length=36, description="The pending appeal.")
    accept: bool = Field(..., description="True lifts the sanction, False keeps it.")
    reason: Optional[str] = Field(None, max_length=1000,
                                  description="Why it is refused, told to the member.")


def _service(ctx: ActionContext):
    from services.sanction_appeal_service import get_service

    return ctx.extras.get("service") or get_service(ctx.bot)


def _refused(code: str, values) -> ActionResult:
    return ActionResult("refused", reason=f"modules.sanction_appeals.errors.{code}",
                        reason_vars=dict(values))


@action("sanction_appeals.submit", module="sanction_appeals", params=SubmitParams,
        risk=Risk.LOW, surfaces=("human", "dashboard"), keywords=KEYWORDS, timeout_s=60.0,
        private_content=True)
async def submit(ctx: ActionContext, p: SubmitParams) -> ActionResult:
    code, appeal, values = await _service(ctx).submit(
        ctx.guild, ctx.actor.member, reference=p.reference, version=p.version,
        answers=p.answers)
    if code:
        return _refused(code, values)
    return ActionResult("ok", done={"appeal_id": str(appeal["id"])},
                        data={"sent": True},
                        human_key="modules.sanction_appeals.card.status.pending")


@action("sanction_appeals.decide", module="sanction_appeals", params=DecideParams,
        risk=Risk.HIGH, surfaces=("human",), keywords=KEYWORDS, timeout_s=60.0,
        private_content=True)
async def decide(ctx: ActionContext, p: DecideParams) -> ActionResult:
    code, appeal, values = await _service(ctx).decide(
        ctx.guild, p.appeal_id, ctx.actor.member, accept=p.accept, reason=p.reason)
    if code:
        return _refused(code, values)
    return ActionResult("ok", done={"appeal_id": str(appeal["id"]), "status": appeal["status"]},
                        data={"status": appeal["status"], "dm": values.get("delivered")},
                        human_key=f"modules.sanction_appeals.card.status.{appeal['status']}")
