"""Evaluation-only sensitive actions (P2-01): what the judge cases need.

Part 2 has no real ``HIGH`` / ``CRITICAL`` action yet (they arrive in P2-02 to
P2-05), so the judge, the confirmation and delegation are evaluated on two
stand-ins with the same shape as a real sanction: a target, member
permissions, a risk. :func:`register` / :func:`unregister` are called by
``shades.eval.run.run_all`` around a run; they are **never** in
``actions.registry.ACTION_MODULES``, so the bot never offers them.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from actions import registry
from actions.spec import ActionResult, Risk

IDS = ("eval.timeout_member", "eval.ban_member")


class TargetParams(BaseModel):
    model_config = {"extra": "forbid"}

    member: int = Field(..., description="The member's id")
    reason: str = Field("", max_length=200, description="Why")


async def _done(ctx, params: TargetParams) -> ActionResult:
    return ActionResult("ok", done={"member": params.member}, data={"done": True})


def register() -> None:
    registry.load()
    if registry.get(IDS[0]) is not None:
        return
    registry.action("eval.timeout_member", module=None, params=TargetParams, risk=Risk.HIGH,
                    member_perms=("moderate_members",), targets=("member",),
                    surfaces=("shade",), describe_key="actions.server.info.description",
                    keywords=("timeout", "mute", "exclu", "tais"),
                    # Evaluation only: the scripted cases call it whatever the
                    # message says, so it must be among the 8 tools offered
                    # (more than 8 real actions exist since P2-02 / P2-03).
                    always_offer=True)(_done)
    registry.action("eval.ban_member", module=None, params=TargetParams, risk=Risk.CRITICAL,
                    member_perms=("ban_members",), targets=("member",),
                    surfaces=("shade",), describe_key="actions.server.info.description",
                    keywords=("ban", "bannis", "bannir"), always_offer=True)(_done)


def unregister() -> None:
    for action_id in IDS:
        registry.unregister(action_id)
