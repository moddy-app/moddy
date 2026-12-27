"""Recruitment as actions: apply to a position, decide an application.

No Discord permission is declared on either: anyone in the server may apply,
and who may decide is the module's own rule (Manage Server, its administrator
roles or the position's recruiter roles). Both are checked by
:class:`~services.recruitment_service.RecruitmentService`, which also checks
the bot's own rights where Discord does (rule 12).
"""

from __future__ import annotations

from typing import List, Optional, Union

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk

KEYWORDS = ("recruitment", "recrutement", "candidature", "application", "job", "staff")


class ApplyParams(BaseModel):
    model_config = {"extra": "forbid"}

    slug: str = Field(..., max_length=40, description="The position applied to.")
    version: str = Field(..., max_length=32,
                         description="The version of the form that was filled in.")
    answers: List[List[Union[str, List[str]]]] = Field(
        ..., max_length=10, description="One list of answers per step of the form.")
    confirmed: List[str] = Field(
        default_factory=list, max_length=10,
        description="Ids of the custom conditions the candidate ticked.")


class WithdrawParams(BaseModel):
    model_config = {"extra": "forbid"}

    slug: str = Field(..., max_length=40, description="The position applied to.")


class DecideParams(BaseModel):
    model_config = {"extra": "forbid"}

    application_id: str = Field(..., max_length=36, description="The pending application.")
    accept: bool = Field(..., description="True accepts the candidate, False refuses.")
    reason: Optional[str] = Field(None, max_length=1000,
                                  description="Told to the candidate with the decision.")


def _service(ctx: ActionContext):
    from services.recruitment_service import get_service

    return ctx.extras.get("service") or get_service(ctx.bot)


def _refused(code: str, values) -> ActionResult:
    return ActionResult("refused", reason=f"modules.recruitment.errors.{code}",
                        reason_vars=dict(values))


@action("recruitment.apply", module="recruitment", params=ApplyParams,
        risk=Risk.LOW, surfaces=("human", "dashboard"), keywords=KEYWORDS, timeout_s=60.0,
        private_content=True)
async def apply(ctx: ActionContext, p: ApplyParams) -> ActionResult:
    code, application, values = await _service(ctx).submit(
        ctx.guild, ctx.actor.member, slug=p.slug, version=p.version, answers=p.answers,
        confirmed=p.confirmed)
    if code:
        return _refused(code, values)
    return ActionResult("ok", done={"application_id": str(application["id"])},
                        data={"sent": True},
                        human_key="modules.recruitment.card.status.pending")


@action("recruitment.decide", module="recruitment", params=DecideParams,
        risk=Risk.HIGH, surfaces=("human", "dashboard"), keywords=KEYWORDS, timeout_s=60.0,
        private_content=True)
async def decide(ctx: ActionContext, p: DecideParams) -> ActionResult:
    code, application, values = await _service(ctx).decide(
        ctx.guild, p.application_id, ctx.actor.member, accept=p.accept, reason=p.reason)
    if code:
        return _refused(code, values)
    return ActionResult(
        "ok", done={"application_id": str(application["id"]), "status": application["status"]},
        data={"status": application["status"], "dm": values.get("delivered")},
        human_key=f"modules.recruitment.card.status.{application['status']}")


@action("recruitment.withdraw", module="recruitment", params=WithdrawParams,
        risk=Risk.LOW, surfaces=("human", "dashboard"), keywords=KEYWORDS, timeout_s=60.0)
async def withdraw(ctx: ActionContext, p: WithdrawParams) -> ActionResult:
    code, application, values = await _service(ctx).withdraw(
        ctx.guild, ctx.actor.member, slug=p.slug)
    if code:
        return _refused(code, values)
    return ActionResult("ok", done={"application_id": str(application["id"])},
                        data={"status": "withdrawn"},
                        human_key="modules.recruitment.card.status.withdrawn")
