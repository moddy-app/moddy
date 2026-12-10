"""Confirmation policy, part 1 (PLAN §7.4, P1-08).

Minimal on purpose: ``READ`` and ``LOW`` run without confirmation; anything
riskier is **refused** on the shade surface (:data:`SHADES_MAX_RISK`). Humans
keep their current behaviour: Discord and the Guard already decide for them.

P2-01 replaces :func:`decide` with the server's confirmation policy, the
isolated judge and delegation; the runner calls this one function.
"""

from __future__ import annotations

from typing import Optional

from actions.spec import ActionContext, ActionResult, ActionSpec, Risk

#: Highest risk a shade may run in part 1. One constant, no scattered ``if``.
SHADES_MAX_RISK = Risk.LOW


def max_risk_for(surface_group: str) -> Risk:
    return SHADES_MAX_RISK if surface_group == "shade" else Risk.CRITICAL


def decide(spec: ActionSpec, ctx: ActionContext) -> Optional[ActionResult]:
    """None = run it now; otherwise the refusal."""
    if spec.risk > max_risk_for(ctx.actor.group):
        return ActionResult.refused("risk")
    return None
