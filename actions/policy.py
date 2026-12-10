"""Confirmation policy, judge threshold and delegation (PLAN §7.2-7.4, §7.7, P2-01).

Pure decisions, no I/O except the per-requester rate limit (Redis). The
runner (``actions/runner.py``) asks, in order:

1. :func:`max_risk_for`: the highest risk a surface may call at all. Shades
   may now reach ``CRITICAL``, **under control**: the Guard, the isolated
   judge (:func:`needs_judge`) and the server's confirmation mode below.
2. :func:`needs_judge`: a shade's write at or above the server's
   ``judge_threshold`` (default ``HIGH``) goes to ``actions/judge.py``.
3. :func:`needs_confirmation`: the server's mode (:data:`CONFIRM_MODES`),
   the actions that always confirm (``ActionSpec.always_confirm``) and the
   list the server picked (``selected``). The runner adds the two other
   reasons itself: a target found in someone else's words (§8.4 e) and a
   judge that is unsure (§7.4: the card is the fallback whatever the mode).
4. :func:`can_delegate`: the requester lacks the permissions, the server
   lets the action be delegated: an approval request instead of a refusal.

Humans keep their behaviour: Discord and the Guard decide for them; nothing
here applies to the ``human`` and ``dashboard`` surfaces.

The settings come from the consumer (:class:`PolicySettings` in
``ActionContext.policy``); a shade builds them from its module config
(``guilds.data.modules.shades``: ``confirmation``, ``judge_threshold``,
``delegation``). ``actions/`` never reads a module config itself.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, FrozenSet, Optional, Tuple

from actions.spec import ActionContext, ActionResult, ActionSpec, Risk

logger = logging.getLogger("moddy.actions.policy")

#: Highest risk a shade may call. Above ``LOW`` only with the judge and the
#: confirmation policy (P2-01). One constant, no scattered ``if``.
SHADES_MAX_RISK = Risk.CRITICAL

CONFIRM_NEVER = "never"
CONFIRM_CRITICAL = "critical"
CONFIRM_SELECTED = "selected"
CONFIRM_ALWAYS = "always"
CONFIRM_MODES = (CONFIRM_NEVER, CONFIRM_CRITICAL, CONFIRM_SELECTED, CONFIRM_ALWAYS)

#: Values a server may pick for ``judge_threshold``. ``CRITICAL`` is not one:
#: a server can make the judge stricter (``MEDIUM``), never skip it for a
#: ``HIGH`` action (most restrictive reading of PLAN §7.3).
JUDGE_THRESHOLDS = {"MEDIUM": Risk.MEDIUM, "HIGH": Risk.HIGH}
DEFAULT_JUDGE_THRESHOLD = Risk.HIGH

APPROVERS_PERMS = "perms"

#: Confirmations and approval requests expire (PLAN §7.7: "ex. 30 min").
CONFIRM_TTL_S = 10 * 60
APPROVAL_TTL_S = 30 * 60

#: Per requester and server, shade surface, actions ``>= HIGH`` (§7.2: "not
#: 40 bans in a minute through a shade").
SENSITIVE_PER_WINDOW = 5
SENSITIVE_WINDOW_S = 10 * 60
REDIS_TIMEOUT_S = 1.0


@dataclass(frozen=True)
class PolicySettings:
    """A server's settings, already validated (``shades/config.py``)."""

    confirm_mode: str = CONFIRM_CRITICAL
    confirm_actions: FrozenSet[str] = frozenset()
    judge_threshold: Risk = DEFAULT_JUDGE_THRESHOLD
    delegation: bool = True
    #: ``"all"`` or the ids of the actions that may be delegated.
    delegation_actions: Any = "all"
    #: ``"perms"`` (Discord permissions only) or role ids: an approver also
    #: needs one of these roles.
    approvers: Any = APPROVERS_PERMS

    @classmethod
    def from_config(cls, raw: Any) -> "PolicySettings":
        """From the stored module config (dict or ``ShadesConfig``). Lenient: bad → defaults."""
        if hasattr(raw, "model_dump"):
            raw = raw.model_dump(mode="json")
        raw = raw if isinstance(raw, dict) else {}
        confirmation = raw.get("confirmation") if isinstance(raw.get("confirmation"), dict) else {}
        mode = confirmation.get("mode", CONFIRM_CRITICAL)
        actions = confirmation.get("actions") or []
        delegation = raw.get("delegation") if isinstance(raw.get("delegation"), dict) else {}
        deleg_actions = delegation.get("actions", "all")
        approvers = delegation.get("approvers", APPROVERS_PERMS)
        return cls(
            confirm_mode=mode if mode in CONFIRM_MODES else CONFIRM_CRITICAL,
            confirm_actions=frozenset(a for a in actions if isinstance(a, str)),
            judge_threshold=JUDGE_THRESHOLDS.get(str(raw.get("judge_threshold") or "HIGH"),
                                                 DEFAULT_JUDGE_THRESHOLD),
            delegation=bool(delegation.get("enabled", True)),
            delegation_actions=(deleg_actions if deleg_actions == "all"
                                else frozenset(a for a in (deleg_actions or [])
                                               if isinstance(a, str))),
            approvers=(APPROVERS_PERMS if approvers == APPROVERS_PERMS
                       else tuple(int(r) for r in (approvers or [])
                                  if str(r).isdigit())))


DEFAULT = PolicySettings()


def settings_of(ctx: ActionContext) -> PolicySettings:
    policy = ctx.policy
    return policy if isinstance(policy, PolicySettings) else DEFAULT


def max_risk_for(surface_group: str) -> Risk:
    return SHADES_MAX_RISK if surface_group == "shade" else Risk.CRITICAL


def guarded(ctx: ActionContext) -> bool:
    """The judge, the confirmations and delegation apply to the shade surface only."""
    return ctx.actor.group == "shade"


def needs_judge(spec: ActionSpec, ctx: ActionContext) -> bool:
    return guarded(ctx) and spec.writes and spec.risk >= settings_of(ctx).judge_threshold


def needs_confirmation(spec: ActionSpec, ctx: ActionContext) -> bool:
    """The server's mode says the requester must confirm (§7.4).

    ``LOW`` writes (a reaction, the requester's own privacy) never ask: they
    change nothing for anyone else. ``always`` = every other write.
    """
    if not guarded(ctx) or not spec.writes or spec.risk <= Risk.LOW:
        return False
    if spec.always_confirm:
        return True
    settings = settings_of(ctx)
    mode = settings.confirm_mode
    if mode == CONFIRM_ALWAYS:
        return True
    if mode == CONFIRM_CRITICAL:
        return spec.risk >= Risk.CRITICAL
    if mode == CONFIRM_SELECTED:
        return spec.id in settings.confirm_actions or spec.risk >= Risk.CRITICAL
    return False  # never


def can_delegate(spec: ActionSpec, ctx: ActionContext) -> bool:
    """An approval request may replace a ``member_perms`` refusal (§7.7)."""
    if not guarded(ctx) or not spec.writes or ctx.actor.id is None:
        return False
    if not spec.delegable:
        return False
    if ctx.on_pending is None or ctx.read_only:
        return False
    settings = settings_of(ctx)
    if not settings.delegation:
        return False
    allowed = settings.delegation_actions
    return allowed == "all" or spec.id in allowed


def approver_allowed(member: Any, ctx: ActionContext) -> bool:
    """The server's ``approvers`` rule (on top of the Guard): perms, or one of the roles."""
    approvers = settings_of(ctx).approvers
    if approvers == APPROVERS_PERMS:
        return True
    if getattr(member, "id", None) == getattr(ctx.guild, "owner_id", None):
        return True
    role_ids = {getattr(r, "id", None) for r in (getattr(member, "roles", None) or ())}
    return bool(role_ids & set(approvers))


def decide(spec: ActionSpec, ctx: ActionContext) -> Optional[ActionResult]:
    """Part 1 entry point, kept: the surface ceiling. None = no refusal."""
    if spec.risk > max_risk_for(ctx.actor.group):
        return ActionResult.refused("risk")
    return None


# --------------------------------------------------------------------------- #
# Rate limit of sensitive actions (Redis, fixed windows)
# --------------------------------------------------------------------------- #

def rate_key(guild_id: int, user_id: int, window: int) -> str:
    return f"actions:sensitive:{guild_id}:{user_id}:{window}"


async def take_sensitive_slot(ctx: ActionContext, spec: ActionSpec, *,
                              now: Optional[float] = None) -> Optional[ActionResult]:
    """Count one ``>= HIGH`` call of a shade's requester. None = allowed.

    No Redis, or Redis down: refused (``rate_unavailable``). A sensitive
    action with no limit is worse than no action (fail-closed).
    """
    if not guarded(ctx) or spec.risk < Risk.HIGH:
        return None
    import asyncio

    redis = getattr(ctx.bot, "redis", None)
    guild_id = getattr(ctx.guild, "id", None)
    user_id = ctx.actor.id
    if redis is None or guild_id is None or user_id is None:
        return ActionResult.refused("rate_unavailable")
    window = int((now if now is not None else time.time()) // SENSITIVE_WINDOW_S)
    key = rate_key(guild_id, user_id, window)
    try:
        count = await asyncio.wait_for(redis.incr(key), timeout=REDIS_TIMEOUT_S)
        if int(count) == 1:
            await asyncio.wait_for(redis.expire(key, SENSITIVE_WINDOW_S), timeout=REDIS_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.warning("sensitive rate limit unavailable: %s", exc)
        return ActionResult.refused("rate_unavailable")
    if int(count) > SENSITIVE_PER_WINDOW:
        return ActionResult.refused("rate_limited", max=SENSITIVE_PER_WINDOW,
                                    minutes=SENSITIVE_WINDOW_S // 60)
    return None


__all__: Tuple[str, ...] = (
    "PolicySettings", "SHADES_MAX_RISK", "CONFIRM_MODES", "JUDGE_THRESHOLDS",
    "max_risk_for", "needs_judge", "needs_confirmation", "can_delegate", "approver_allowed",
    "take_sensitive_slot", "settings_of", "decide",
)
