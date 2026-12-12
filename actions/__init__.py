"""Actions: every feature usable by a human, a shade or the dashboard (PLAN §6, P1-08).

Declare an action once with :func:`action`, run it with :func:`run` (the
only execution path: Guard, policy, simulation, handler, audit). See
docs/guides/ACTIONS.md. This package never imports ``shades/``.
"""

from actions.registry import action, all_specs, available_for, get, select_relevant
from actions.runner import run
from actions.spec import ActionContext, ActionResult, ActionSpec, Actor, NoParams, Risk


async def run_from_interaction(interaction, action_id: str, **params):
    """Slash / button adapter (``actions/adapters/slash.py``)."""
    from actions.adapters.slash import run_from_interaction as _run

    return await _run(interaction, action_id, **params)


async def run_interaction(interaction, action_id: str, *, extras=None, **params):
    """Slash / button adapter that sends no answer (``actions/adapters/slash.py``)."""
    from actions.adapters.slash import run_interaction as _run

    return await _run(interaction, action_id, extras=extras, **params)


__all__ = ["ActionContext", "ActionResult", "ActionSpec", "Actor", "NoParams", "Risk", "action",
           "all_specs", "available_for", "get", "run", "run_from_interaction", "run_interaction", "select_relevant"]
