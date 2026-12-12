"""The action registry: the single source of truth (PLAN §6.2, §6.4, P1-08).

Actions register with the :func:`action` decorator when their module is
imported. :func:`load` imports the explicit list :data:`ACTION_MODULES` once
(no scan of the tree at startup); every lookup calls it lazily.

:func:`available_for` is what a shade shows the model: only the actions this
requester may call here (PLAN §8.4 d — the model never sees what it cannot
call), filtered with the same static checks the Guard runs.
"""

from __future__ import annotations

import importlib
import logging
import re
from typing import Dict, Iterable, List, Optional, Sequence

from actions.spec import ALL_SURFACES, ActionContext, ActionSpec, LazyParams, Risk

logger = logging.getLogger("moddy.actions.registry")

#: Modules that declare actions. Add yours here (explicit, cheap, no scan).
ACTION_MODULES: tuple = (
    "actions.builtin",
    "shades.native_actions",
    # P2-02, first wave of module actions (PLAN §6.5).
    "services.reminder_actions",
    "services.transcription_actions",
    "services.translate_actions",
    "services.ticket_actions",
    # P2-03: <module>.get_config / configure / set_state for the modules
    # with a CONFIG_SCHEMA.
    "services.module_config_actions",
    # P2-04: server actions (channels, roles, overwrites, pins, announcements)
    # and the generic undo.
    "services.server_actions",
    # P2-22: purge, lock, invites pause, nicknames, voice, threads, invites,
    # blocked words (Discord AutoMod).
    "services.server_actions_extra",
    # P2-05: sanctions ordered by a moderator, and the report of a message
    # to the automod (automod.review_message).
    "services.moderation_actions",
    "actions.undo",
    # P2-06: memory.remember / forget / list.
    "shades.memory.actions",
    # P2-07: server.search_messages (Discord's message search, filtered).
    "shades.search_actions",
)

_ACTIONS: Dict[str, ActionSpec] = {}
_loaded = False

_ID = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")


class DuplicateAction(ValueError):
    pass


def register(spec: ActionSpec) -> ActionSpec:
    if not _ID.match(spec.id):
        raise ValueError(f"invalid action id {spec.id!r} (expected 'module.verb')")
    if spec.id in _ACTIONS and _ACTIONS[spec.id].handler is not spec.handler:
        raise DuplicateAction(spec.id)
    if not spec.surfaces or not spec.surfaces <= ALL_SURFACES:
        raise ValueError(f"{spec.id}: unknown surfaces {set(spec.surfaces) - ALL_SURFACES}")
    if not spec.guild_only and (spec.module is not None or spec.member_perms or spec.bot_perms
                                or spec.targets or spec.risk > Risk.LOW):
        # Outside a server nothing can be checked: personal actions only.
        raise ValueError(f"{spec.id}: guild_only=False needs no module, no permission, "
                         "no target and a risk of at most LOW")
    if not set(spec.unranked_targets) <= set(spec.targets):
        raise ValueError(f"{spec.id}: unranked_targets must be among targets")
    if spec.undo_params not in ("run", "same"):
        raise ValueError(f"{spec.id}: undo_params must be 'run' or 'same'")
    # A LazyParams model is checked by the tests, not imported here.
    if (spec.channel_param is not None and not isinstance(spec.params, LazyParams)
            and spec.channel_param not in spec.params.model_fields):
        raise ValueError(f"{spec.id}: channel_param {spec.channel_param!r} is not a parameter")
    _ACTIONS[spec.id] = spec
    return spec


#: Identical tuples / frozensets shared by every spec (~90 specs live for the
#: whole process; most repeat the same few surfaces / permissions: RAM, P2-12).
_SHARED: Dict[object, object] = {}


def _shared(value):
    return _SHARED.setdefault(value, value)


def action(action_id: str, *, module: Optional[str], params, risk: Risk,
           member_perms: Sequence[str] = (), bot_perms: Sequence[str] = (),
           scope: str = "guild", targets: Sequence[str] = (), describe_key: str = "",
           undo: Optional[str] = None, sensitivity: Optional[str] = None,
           surfaces: Iterable[str] = ALL_SURFACES, initiative: bool = False,
           keywords: Sequence[str] = (), timeout_s: float = 10.0,
           always_confirm: bool = False, guild_only: bool = True,
           private_content: bool = False, always_offer: bool = False,
           undo_params: str = "run", channel_param: Optional[str] = None,
           risk_for=None, delegable: bool = True, unranked_targets: Sequence[str] = ()):
    """Declare an action; the decorated coroutine is its handler ``(ctx, params)``."""

    def decorate(handler):
        register(ActionSpec(
            id=action_id, module=module, params=params, risk=Risk(risk),
            member_perms=_shared(tuple(member_perms)), bot_perms=_shared(tuple(bot_perms)),
            scope=scope, targets=_shared(tuple(targets)),
            unranked_targets=_shared(tuple(unranked_targets)), describe_key=describe_key,
            undo=undo, sensitivity=sensitivity, surfaces=_shared(frozenset(surfaces)),
            initiative=initiative, keywords=_shared(tuple(keywords)), timeout_s=timeout_s,
            always_confirm=always_confirm, guild_only=guild_only,
            private_content=private_content, always_offer=always_offer,
            undo_params=undo_params, channel_param=channel_param, risk_for=risk_for,
            delegable=delegable, handler=handler))
        return handler

    return decorate


def load() -> None:
    """Import :data:`ACTION_MODULES` once. A broken module costs its actions only."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    for name in ACTION_MODULES:
        try:
            importlib.import_module(name)
        except Exception:  # noqa: BLE001 - rule 13
            logger.exception("Could not load the actions of %s", name)


def get(action_id: str) -> Optional[ActionSpec]:
    load()
    return _ACTIONS.get(action_id)


def all_specs() -> List[ActionSpec]:
    load()
    return sorted(_ACTIONS.values(), key=lambda s: s.id)


def available_for(ctx: ActionContext, *, max_risk: Risk) -> List[ActionSpec]:
    """Actions ``ctx.actor`` may call here, up to ``max_risk`` (static checks only).

    An action the requester lacks the Discord permissions for is still offered
    when the server lets it be **delegated** (PLAN §7.7, P2-01): calling it
    posts an approval request instead of running it.
    """
    from actions import guard, policy

    out = []
    for spec in all_specs():
        if spec.risk > max_risk:
            continue
        refusal = guard.check_static(spec, ctx)
        if refusal is None:
            out.append(spec)
        elif refusal.reason_code == "member_perms" and policy.can_delegate(spec, ctx):
            if guard.check_static(spec, ctx, skip_member_perms=True) is None:
                out.append(spec)
    return out


def select_relevant(specs: Sequence[ActionSpec], message: str, k: int,
                    context: str = "") -> List[ActionSpec]:
    """At most ``k`` actions (§14.2): the ``always_offer`` ones, then the ones
    whose keywords appear in ``message`` (twice the weight) or in ``context``
    (the requester's recent words and what the shade just said: "attribue-le
    à moi" right after "role created" is about a role), then the rest. The
    result keeps the declaration order (stable tool list for the prompt cache).

    Keywords now, embeddings later. ``always_offer`` keeps the shade's core
    actions (react, block) in reach however many module actions exist (P2-02).
    """
    if len(specs) <= k:
        return list(specs)
    text = (message or "").casefold()
    around = (context or "").casefold()

    def hits(spec: ActionSpec) -> int:
        words = [w.casefold() for w in spec.keywords]
        return 2 * sum(1 for w in words if w in text) + sum(1 for w in words if w in around)

    # Within the same number of hits, one action per family first (the part
    # before the dot): a single word must not let one module fill the slots
    # and push out the action that does what was asked.
    seen: Dict[str, int] = {}
    family_rank: Dict[int, int] = {}
    for index, spec in sorted(enumerate(specs), key=lambda p: (-hits(p[1]), p[0])):
        family = spec.id.split(".", 1)[0]
        family_rank[index] = seen.get(family, 0)
        seen[family] = family_rank[index] + 1

    ranked = sorted(enumerate(specs),
                    key=lambda p: (not p[1].always_offer, -hits(p[1]),
                                   family_rank[p[0]] if hits(p[1]) else 0, p[0]))
    # The chosen ones in declaration order: the same set always gives the same
    # tool list, byte for byte, so the prompt cache (tools come first in the
    # cached prefix) still hits when only the ranking moved.
    return [spec for _, spec in sorted(ranked[:k], key=lambda p: p[0])]


def unregister(action_id: str) -> None:
    """Remove an action (evaluation-only actions, tests). Never used at runtime."""
    _ACTIONS.pop(action_id, None)


def _reset_for_tests() -> None:  # pragma: no cover - test helper
    global _loaded
    _loaded = False
