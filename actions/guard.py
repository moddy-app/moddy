"""The deterministic Action Guard (PLAN §7.2, P1-08). No AI, no I/O.

Runs, in this order, and stops at the first refusal:

1. the module the action needs is active (in memory, never a query);
2. the actor's surface is allowed;
3. the **requester's** Discord permissions, where Discord checks them
   (``scope`` channel or guild, ``utils/bot_permissions.py``), never stricter;
4. the **bot's** permissions, same rule;
5. hierarchy of every ``targets`` parameter (never the owner, never the bot,
   never oneself for a sanction; the requester's and the bot's highest role
   above the target, the owner excepted); targets are resolved by id only;
6. origin of the ``targets`` parameters (PLAN §8.4 e): a value found only in
   content the requester did not write → refused, flagged as manipulation;
7. read-only turn / initiative (no requester): no write, except the
   actions declared ``initiative=True``.

Steps 1-4 and 7 need no parameters (:func:`check_static`, also used by
:func:`actions.registry.available_for`); steps 5-6 do (:func:`check_params`).
Every refusal is an :class:`~actions.spec.ActionResult` whose ``reason`` is an
i18n key under ``actions.reasons``.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, List, Optional

from actions.spec import ActionContext, ActionResult, ActionSpec, Risk
from utils.bot_permissions import channel_missing

logger = logging.getLogger("moddy.actions.guard")

ACTIVE = "active"
SIMULATION = "simulation"


def module_state(ctx: ActionContext, module: Optional[str]) -> Optional[str]:
    """``active`` / ``simulation`` / None (not active). Memory only."""
    if module is None:
        return ACTIVE
    manager = getattr(ctx.bot, "module_manager", None)
    active = getattr(manager, "active_modules", None) or {}
    guild_id = getattr(ctx.guild, "id", None)
    instance = (active.get(guild_id) or {}).get(module)
    if instance is None or not getattr(instance, "enabled", False):
        return None
    return SIMULATION if getattr(instance, "is_simulation", False) else ACTIVE


def _missing(scope: str, channel, guild, member, keys: Iterable[str]) -> List[str]:
    keys = list(keys)
    if not keys:
        return []
    if member is None:
        return keys
    if scope == "channel":
        if channel is None:
            return keys
        return channel_missing(channel, member, keys)
    try:
        perms = member.guild_permissions
    except Exception:  # noqa: BLE001 - a stale member never passes
        return keys
    return [k for k in keys if not getattr(perms, k, False)]


def _missing_static(spec: ActionSpec, ctx: ActionContext, member, keys) -> List[str]:
    """Static permission check (no parameters yet).

    For an action whose channel is a parameter (``channel_param``, P2-04),
    the real check happens on that channel once the parameters are known
    (:func:`check_channel`); here it is enough to hold the permission
    server-wide **or** in the channel of the request, so the action is not
    hidden from someone Discord would let do it (never stricter).
    """
    if spec.channel_param is None:
        return _missing(spec.scope, ctx.channel, ctx.guild, member, keys)
    guild_level = _missing("guild", None, ctx.guild, member, keys)
    if not guild_level or ctx.channel is None:
        return guild_level
    here = _missing("channel", ctx.channel, ctx.guild, member, keys)
    return here if len(here) < len(guild_level) else guild_level


def check_static(spec: ActionSpec, ctx: ActionContext, *,
                 skip_member_perms: bool = False) -> Optional[ActionResult]:
    """Steps 1-4 and 7. None = allowed so far.

    ``skip_member_perms``: the delegation path (P2-01) checks everything but
    the requester's own permissions; the approver passes the full Guard later.
    A turn nobody asked for (initiative) has no requester to check: only an
    action declared ``initiative=True`` may run then, with the bot's own
    permissions, and its handler applies the server's own limits (P2-04,
    ``messages.pin`` and ``pins.on_own``).
    """
    if ctx.initiative and spec.initiative:
        skip_member_perms = True
    if ctx.guild is None and spec.guild_only:
        return ActionResult.refused("guild_only")
    if module_state(ctx, spec.module) is None:
        return ActionResult.refused("module_inactive", module=spec.module or "")
    group = ctx.actor.group
    if group != "system" and group not in spec.surfaces:
        return ActionResult.refused("surface")
    missing = ([] if skip_member_perms else
               _missing_static(spec, ctx, ctx.actor.member, spec.member_perms))
    if missing:
        return ActionResult.refused("member_perms", permissions=missing)
    me = getattr(ctx.guild, "me", None)
    missing = _missing_static(spec, ctx, me, spec.bot_perms)
    if missing:
        return ActionResult.refused("bot_perms", permissions=missing)
    if spec.writes and ctx.read_only:
        return ActionResult.refused("read_only")
    if spec.writes and ctx.initiative and not spec.initiative:
        return ActionResult.refused("initiative")
    return None


def target_channel(spec: ActionSpec, ctx: ActionContext, params):
    """``(channel, refusal)``: where ``channel_param`` points (P2-04).

    ``(None, None)``: no channel parameter, or it is empty (fall back to the
    action's ``scope``). A channel resolved by id only, in this guild only,
    never a thread for a guild channel action.
    """
    if spec.channel_param is None or params is None:
        return None, None
    value = getattr(params, spec.channel_param, None)
    if value is None:
        return None, None
    channel_id = _as_id(value)
    getter = getattr(ctx.guild, "get_channel", None)
    channel = getter(channel_id) if channel_id is not None and callable(getter) else None
    if channel is None:
        return None, ActionResult.refused("channel_unknown", param=spec.channel_param)
    return channel, None


def check_channel(spec: ActionSpec, ctx: ActionContext, params, *,
                  skip_member_perms: bool = False) -> Optional[ActionResult]:
    """The permissions checked where Discord checks them, once the channel is known.

    No ``channel_param``: nothing more than :func:`check_static`. A channel
    given: requester and bot, in that channel. A ``None`` value: the action's
    ``scope`` (the request's channel, or the guild for a channel created
    outside any category).
    """
    if spec.channel_param is None:
        return None
    channel, refusal = target_channel(spec, ctx, params)
    if refusal is not None:
        return refusal
    if channel is None:
        # No channel given: the action's own scope (the request's channel for
        # a pin, the guild for a channel created outside any category).
        channel, scope = ctx.channel, spec.scope
    else:
        scope = "channel"
    if not (skip_member_perms or (ctx.initiative and spec.initiative)):
        missing = _missing(scope, channel, ctx.guild, ctx.actor.member, spec.member_perms)
        if missing:
            return ActionResult.refused("member_perms", permissions=missing)
    me = getattr(ctx.guild, "me", None)
    missing = _missing(scope, channel, ctx.guild, me, spec.bot_perms)
    if missing:
        return ActionResult.refused("bot_perms", permissions=missing)
    return None


def _as_id(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _position(obj) -> int:
    role = getattr(obj, "top_role", obj)
    try:
        return int(getattr(role, "position", 0))
    except (TypeError, ValueError):
        return 0


def _resolve(guild, target_id: int):
    for getter in ("get_member", "get_role"):
        fn = getattr(guild, getter, None)
        found = fn(target_id) if callable(fn) else None
        if found is not None:
            return found
    return None


def _check_target(spec: ActionSpec, ctx: ActionContext, name: str, value: Any, *,
                  skip_member_hierarchy: bool = False) -> Optional[ActionResult]:
    target_id = _as_id(value)
    if target_id is None:
        return ActionResult.refused("target_unknown", param=name)
    guild = ctx.guild
    owner_id = getattr(guild, "owner_id", None)
    me = getattr(guild, "me", None)
    # Discord does not rank this target for this action (giving a role,
    # moving someone in voice): it only has to exist.
    unranked = name in spec.unranked_targets
    if target_id == owner_id and not unranked:
        return ActionResult.refused("target_owner", param=name)
    if me is not None and target_id == getattr(me, "id", None):
        return ActionResult.refused("target_bot", param=name)
    actor_id = ctx.actor.id
    if target_id == actor_id and spec.risk >= Risk.HIGH and not unranked:
        return ActionResult.refused("target_self", param=name)
    target = _resolve(guild, target_id)
    if target is None:
        return ActionResult.refused("target_unknown", param=name)
    if unranked:
        return None
    position = _position(target)
    member = ctx.actor.member
    if (not skip_member_hierarchy and actor_id != owner_id
            and (member is None or _position(member) <= position)):
        return ActionResult.refused("hierarchy_member", param=name)
    if me is None or _position(me) <= position:
        return ActionResult.refused("hierarchy_bot", param=name)
    return None


def _values(params, name: str) -> list:
    value = getattr(params, name, None)
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple, set, frozenset)) else [value]


def foreign_targets(spec: ActionSpec, ctx: ActionContext, params) -> List[str]:
    """Names of the ``targets`` parameters found only in someone else's words (§8.4 e)."""
    if ctx.origin is None:
        return []
    names = []
    for name in spec.targets:
        for value in _values(params, name):
            try:
                origin = ctx.origin(value)
            except Exception:  # noqa: BLE001 - unknown origin is not proof
                origin = "unknown"
            if origin == "other" and name not in names:
                names.append(name)
    return names


def check_targets(spec: ActionSpec, ctx: ActionContext, params, *,
                  skip_member_hierarchy: bool = False) -> Optional[ActionResult]:
    """Step 5 alone (hierarchy and resolution of every target). None = allowed."""
    for name in spec.targets:
        for value in _values(params, name):
            refusal = _check_target(spec, ctx, name, value,
                                    skip_member_hierarchy=skip_member_hierarchy)
            if refusal is not None:
                return refusal
    return None


def check_params(spec: ActionSpec, ctx: ActionContext, params) -> Optional[ActionResult]:
    """Steps 5-6 for validated ``params``. None = allowed.

    A foreign target is a refusal here (flagged as manipulation). The runner
    turns it into a confirmation for a write a shade asked for (P2-01).
    """
    foreign = foreign_targets(spec, ctx, params)
    if foreign:
        refusal = ActionResult.refused("foreign_param", param=foreign[0])
        refusal.manipulation = True
        return refusal
    return check_channel(spec, ctx, params) or check_targets(spec, ctx, params)


def check(spec: ActionSpec, ctx: ActionContext, params) -> Optional[ActionResult]:
    """Every step, in order. None = the Guard lets it through."""
    return check_static(spec, ctx) or check_params(spec, ctx, params)
