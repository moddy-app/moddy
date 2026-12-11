"""Module configuration as actions (P2-03, PLAN §6.4, §7, §7.5).

Three generic actions per module that declares a ``CONFIG_SCHEMA``
(``modules/config_schema.py``) and is listed in :data:`CONFIGURABLE`:

- ``<module>.get_config`` (``READ``, ``sensitivity="manage_guild"``): the
  stored config as the schema describes it (long texts shortened), its state,
  the fields a shade may write;
- ``<module>.configure`` (``MEDIUM`` at least): a **partial patch**. The
  handler loads the stored config, applies the patch, validates it against the
  schema, moderates any new member-facing text a shade wrote (P1-06 output
  check), checks **every** permission the bot needs for the new config at
  once (``utils.bot_permissions.analyze_requirements``, the same check as
  ``/config``), then saves through ``ModuleManager.save_module_config`` —
  the module's ``validate_config`` stays the final authority, and the module
  is reloaded exactly as a ``/config`` save does;
- ``<module>.set_state`` (same risk): ``active`` / ``paused`` /
  ``simulation`` through ``ModuleManager.set_module_state``, like the
  ``/config`` Manage menu.

Every write keeps a before / after **snapshot** (``ActionResult.snapshot``
→ ``action_runs.snapshot``) for the undo of P2-04, gives the model a one
sentence summary of the diff (``data.summary``, said in the shade's voice)
and, when a shade did it, posts the detailed diff in the server logs
(``shades.module_configured``).

Rights are the ones of ``/config``: the requester needs Manage Server
(``member_perms``), nothing else; the bot's permissions are checked against
the config being saved, never declared stricter than Discord (rule 12).
A module whose config hands out roles (``auto_role``) is ``HIGH`` and always
confirmed (P2-02 Précisions). Modules without a schema get no action: they
stay read-only for the shades (``modules.status`` still lists them).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel

from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk
from modules import config_schema as cs

logger = logging.getLogger("moddy.actions.module_config")

DB_TIMEOUT_S = 5.0
MODERATION_TIMEOUT_S = 8.0
#: A module's Discord follow-up after a shade's change (ticket panels re-posted).
AFTER_CHANGE_TIMEOUT_S = 15.0
#: Change lines given to the model (the server log gets up to 12).
MODEL_CHANGE_LINES = 8

#: Words that bring the config tools forward (``registry.select_relevant``).
GENERIC_KEYWORDS = ("config", "configur", "paramètr", "parametr", "réglage", "setting",
                    "einstell", "ajuste", "enable", "disable", "activ", "désactiv", "pause")


@dataclass(frozen=True)
class Configurable:
    """A module a shade may configure: where its class lives, its words, its risk."""

    module_id: str
    import_path: str
    class_name: str
    keywords: Tuple[str, ...]
    risk: Risk = Risk.MEDIUM
    # A shade's change to a module is always shown to the requester first:
    # the card names the module, so a tool picked by mistake (another module
    # than the one asked for) is caught before anything changes.
    always_confirm: bool = True


#: The modules with a schema, in this order (PLAN §6.4, first series, P2-03).
CONFIGURABLE: Tuple[Configurable, ...] = (
    Configurable("welcome_channel", "modules.welcome_channel", "WelcomeChannelModule",
                 ("bienvenue", "welcome", "accueil", "arriv", "bienvenida", "boas-vindas",
                  "willkommen")),
    Configurable("welcome_dm", "modules.welcome_dm", "WelcomeDmModule",
                 ("bienvenue", "welcome", "message privé", "private message", "en mp", "in dm", "por md", "por dm",
                  "bienvenida", "boas-vindas", "willkommen")),
    # Hands roles to everyone who joins: a permission change (P2-02 Précisions).
    Configurable("auto_role", "modules.auto_role", "AutoRoleModule",
                 ("auto role", "autorole", "auto-role", "rôle automatique", "role automatique",
                  "join role", "rol automático", "cargo automático", "automatische rolle"),
                 risk=Risk.HIGH, always_confirm=True),
    Configurable("starboard", "modules.starboard", "StarboardModule",
                 ("starboard", "étoile", "etoile", "hall of fame", "estrella",
                  "estrela", "stern")),
    Configurable("adaptive_slowmode", "modules.adaptive_slowmode", "AdaptiveSlowmodeModule",
                 # Never "slowmode" alone: a channel's own slowmode is channels.edit,
                 # this module is the one that adjusts it automatically.
                 ("adaptive", "adaptatif", "adaptative", "adaptativo", "adaptiv",
                  "slowmode auto", "auto slowmode", "automatic slowmode")),
    Configurable("music_links", "modules.music_links", "MusicLinksModule",
                 ("music", "musique", "spotify", "deezer", "apple music", "youtube music",
                  "música", "musik")),
    Configurable("translate_button", "modules.translate_button", "TranslateButtonModule",
                 ("tradu", "translat", "übersetz", "bouton traduire", "translate button")),
    Configurable("ai_detector", "modules.ai_detector", "AiDetectorModule",
                 ("ai detector", "détecteur", "detecteur", "detector", "c2pa", "image ia",
                  "ai image", "générée", "generated", "erkennung")),
    # Creates panels and staff permissions: posts messages, opens channels.
    Configurable("tickets", "modules.tickets", "TicketsModule",
                 ("ticket", "support", "panel", "panneau", "billet", "assistance",
                  "soporte", "suporte", "hilfe")),
)


class StateParams(BaseModel):
    model_config = {"extra": "forbid"}

    state: Literal["active", "paused", "simulation"]


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #

def _refused(code: str, **reason_vars: Any) -> ActionResult:
    return ActionResult.refused(code, **reason_vars)


def _module(ctx: ActionContext, module_id: str):
    """``(manager, module class, refusal)``: the module exists here and has a schema."""
    manager = getattr(ctx.bot, "module_manager", None)
    registered = getattr(manager, "registered_modules", None) or {}
    module_class = registered.get(module_id)
    guild_id = getattr(ctx.guild, "id", None)
    if manager is None or module_class is None or not manager.is_available(module_id, guild_id):
        return None, None, _refused("config_unavailable", module=module_id)
    if getattr(module_class, "CONFIG_SCHEMA", None) is None:
        return None, None, _refused("config_read_only", module=module_id)
    return manager, module_class, None


async def _stored(manager, guild_id: int, module_id: str):
    """The stored config (None = never configured). Raises on a database outage."""
    return await asyncio.wait_for(
        manager.get_module_config(guild_id, module_id, raise_errors=True),
        timeout=DB_TIMEOUT_S)


async def _instance(manager, guild_id: int, module_id: str):
    getter = getattr(manager, "get_module_instance", None)
    if getter is None:
        return None
    try:
        return await getter(guild_id, module_id)
    except Exception:  # noqa: BLE001
        return None


async def _after_change(manager, guild_id: int, module_id: str, previous) -> None:
    """The module's own Discord-side follow-up (a ticket panel re-posted).

    Never fails the action: the config is saved, a failed re-post is logged."""
    instance = await _instance(manager, guild_id, module_id)
    hook = getattr(instance, "after_config_change", None)
    if hook is None:
        return
    try:
        await asyncio.wait_for(hook(previous), timeout=AFTER_CHANGE_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        logger.warning("%s: follow-up after a config change failed in %s", module_id,
                       guild_id, exc_info=True)


def _spawn(bot, coro, name: str) -> None:
    from utils import background

    spawn = getattr(bot, "spawn", None) or background.spawn
    try:
        spawn(coro, name=name)
    except Exception:  # noqa: BLE001
        coro.close()


def _log(ctx: ActionContext, module_id: str, lines: Sequence[str]) -> None:
    """The detailed diff in the server logs, for a shade's change only."""
    if not ctx.via_shade or ctx.guild is None:
        return
    from serverlogs.listeners.shades import log_module_configured

    _spawn(ctx.bot, log_module_configured(
        ctx.bot, ctx.guild, module_id=module_id, shade=ctx.via_shade,
        requester_id=ctx.requested_by or ctx.actor.id,
        channel_id=getattr(ctx.channel, "id", None), changes=list(lines)),
        f"module-config-log-{module_id}")


def _llm(bot):
    gateway = getattr(bot, "gateway", None)
    llm = getattr(gateway, "llm", None)
    if llm is None:
        return None
    available = getattr(gateway, "llm_available", None)
    try:
        return llm if available is None or available() else None
    except Exception:  # noqa: BLE001
        return None


async def _moderate(ctx: ActionContext, text: str):
    """The P1-06 output check on a text a shade wants members to read.

    Fails closed: moderation down or too slow → not allowed.
    """
    from shades import safety

    try:
        return await asyncio.wait_for(safety.check_output(
            _llm(ctx.bot), text, guild_id=getattr(ctx.guild, "id", None),
            user_id=ctx.actor.id, correlation_id=ctx.turn_id,
            context=[ctx.request_text or "", ctx.reply_text or ""]),
            timeout=MODERATION_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - fail closed
        logger.info("module config text moderation failed (%s)", type(exc).__name__)
        return safety.SafetyVerdict(False, "moderation_unavailable")


def missing_permissions(guild, module_class, config: Dict[str, Any]) -> Tuple[List[str], dict]:
    """Every permission the bot lacks for ``config``, at once (rule 12).

    ``(flat list for the reason, detail for the model)``. Same analysis as the
    ``/config`` panel (``check_bot_perms``): guild-scoped keys server-wide,
    channel-scoped keys in the channels the config points at.
    """
    from utils.bot_permissions import analyze_requirements

    gaps = analyze_requirements(guild, module_class.required_permissions(),
                                module_class.channel_requirements(config))
    if not gaps.any:
        return [], {}
    if gaps.timed_out:
        return ["timed_out"], {"timed_out": True}
    flat = list(gaps.guild) + [k for k in gaps.anywhere if k not in gaps.guild]
    for channel_id, keys in gaps.channels.items():
        flat.extend(f"{key} (<#{channel_id}>)" for key in keys)
    flat.extend(f"channel_gone (<#{channel_id}>)" for channel_id in gaps.gone)
    detail = {k: v for k, v in (
        ("guild", list(gaps.guild)), ("anywhere", list(gaps.anywhere)),
        ("channels", {str(c): list(keys) for c, keys in gaps.channels.items()}),
        ("channels_gone", [str(c) for c in gaps.gone])) if v}
    return flat, detail


# --------------------------------------------------------------------------- #
# Handlers
# --------------------------------------------------------------------------- #

async def get_config(ctx: ActionContext, module_id: str) -> ActionResult:
    manager, module_class, refusal = _module(ctx, module_id)
    if refusal is not None:
        return refusal
    guild_id = ctx.guild.id
    try:
        stored = await _stored(manager, guild_id, module_id)
    except Exception as exc:  # noqa: BLE001 - an outage is not "not configured"
        logger.warning("could not read the %s config of %s: %s", module_id, guild_id, exc)
        return ActionResult.failed("config_unavailable", module=module_id)
    if not manager.owns(stored):
        return _refused("config_foreign_app", module=module_id)
    schema = module_class.CONFIG_SCHEMA
    config = module_class(ctx.bot, guild_id).config_for_schema(stored)
    effective = manager.effective_config(module_id, stored)
    state = module_class.stored_state(effective) if effective else "not_configured"
    return ActionResult("ok", data={
        "module": module_id, "state": state, "states": module_class.supported_states(),
        "config": cs.compact(schema, config), "writable": cs.writable_fields(schema),
    })


async def configure(ctx: ActionContext, patch: BaseModel, module_id: str) -> ActionResult:
    manager, module_class, refusal = _module(ctx, module_id)
    if refusal is not None:
        return refusal
    if cs.is_empty(patch):
        return _refused("config_no_change", module=module_id)
    guild_id = ctx.guild.id
    try:
        stored = await _stored(manager, guild_id, module_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not read the %s config of %s: %s", module_id, guild_id, exc)
        return ActionResult.failed("config_unavailable", module=module_id)
    if not manager.owns(stored):
        return _refused("config_foreign_app", module=module_id)

    schema = module_class.CONFIG_SCHEMA
    instance = module_class(ctx.bot, guild_id)
    before = instance.config_for_schema(stored)
    try:
        merged = cs.apply_patch(schema, before, patch, actor_id=ctx.requested_by or ctx.actor.id)
    except cs.PatchError as exc:
        result = _refused("config_invalid", module=module_id)
        result.data = {"errors": [{"field": exc.field, "error": exc.error}]}
        return result
    # The module's own normalization first (a new welcome entry gets its id),
    # then the schema, then back to the stored shape.
    validated, errors = cs.validate(schema, instance.config_for_schema(merged))
    if errors:
        result = _refused("config_invalid", module=module_id)
        result.data = {"errors": errors}
        return result
    new = instance.config_for_schema(validated)

    cleaned = 0
    if ctx.via_shade:
        # A shade wrote a text members will read: same output check as its
        # own messages (P1-06). Placeholders are plain text and stay as is.
        for path, text in cs.new_free_texts(schema, before, new):
            verdict = await _moderate(ctx, text)
            if not verdict.allowed:
                result = _refused("config_text_refused", module=module_id)
                result.data = {"field": ".".join(str(p) for p in path),
                               "check": verdict.reason}
                return result
            if verdict.text and verdict.text != text:
                cs.set_path(new, path, verdict.text)
                cleaned += 1

    changes = cs.diff(schema, before, new)
    if not changes:
        return _refused("config_no_change", module=module_id)

    flat, detail = missing_permissions(ctx.guild, module_class, new)
    if flat:
        result = _refused("config_bot_perms", module=module_id, permissions=flat)
        result.data = {"missing": detail}
        return result

    ok, error = await manager.save_module_config(
        guild_id, module_id, new, actor_id=ctx.requested_by or ctx.actor.id, locale=ctx.locale)
    if not ok:
        return _refused("config_rejected", module=module_id, error=error or "")
    await _after_change(manager, guild_id, module_id, stored)
    try:
        after = await _stored(manager, guild_id, module_id)
    except Exception:  # noqa: BLE001 - saved; the snapshot keeps what was sent
        after = new

    lines = cs.change_lines(changes)
    data: Dict[str, Any] = {"module": module_id, "summary": cs.summary(module_id, changes),
                            "changes": lines[:MODEL_CHANGE_LINES]}
    if cleaned:
        data["note"] = ("The moderation removed links, mentions or personal data from the "
                        "text before saving it.")
    result = ActionResult("ok", data=data,
                          done={"module": module_id,
                                "changed": [c["field"] for c in changes]},
                          human_key="actions.module_config.configure.human",
                          human_vars={"module": module_id})
    result.snapshot = cs.snapshot("module_config", module_id, stored, after)
    _log(ctx, module_id, lines)
    return result


_STATE_REFUSALS = {"not_configured": "config_not_configured", "foreign_app": "config_foreign_app",
                   "unknown_module": "config_unavailable", "invalid_state": "config_invalid"}


async def set_state(ctx: ActionContext, params: StateParams, module_id: str) -> ActionResult:
    from modules.module_manager import STATUS_EXTERNAL

    manager, module_class, refusal = _module(ctx, module_id)
    if refusal is not None:
        return refusal
    if params.state not in module_class.supported_states():
        result = _refused("config_invalid", module=module_id)
        result.data = {"errors": [{"field": "state",
                                   "error": "supported: "
                                            + ", ".join(module_class.supported_states())}]}
        return result
    guild_id = ctx.guild.id
    try:
        current = await asyncio.wait_for(manager.get_module_state(guild_id, module_id),
                                         timeout=DB_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        return ActionResult.failed("config_unavailable", module=module_id)
    if current is None:
        return _refused("config_not_configured", module=module_id)
    if current == STATUS_EXTERNAL:
        return _refused("config_foreign_app", module=module_id)
    if current == params.state:
        return _refused("config_no_change", module=module_id)
    ok, error = await manager.set_module_state(
        guild_id, module_id, params.state, actor_id=ctx.requested_by or ctx.actor.id)
    if not ok:
        code = _STATE_REFUSALS.get(error or "")
        if code is None:
            return ActionResult.failed("config_unavailable", module=module_id)
        return _refused(code, module=module_id)
    line = f"state: {current} -> {params.state}"
    result = ActionResult("ok", data={
        "module": module_id, "summary": f"{module_id} is now {params.state} (was {current}).",
        "changes": [line]},
        done={"module": module_id, "state": params.state},
        human_key="actions.module_config.set_state.human",
        human_vars={"module": module_id, "state": params.state})
    result.snapshot = cs.snapshot("module_state", module_id, current, params.state)
    _log(ctx, module_id, [line])
    return result


# --------------------------------------------------------------------------- #
# Registration
# --------------------------------------------------------------------------- #

def _register(item: Configurable) -> None:
    import importlib

    module_class = getattr(importlib.import_module(item.import_path), item.class_name)
    schema = getattr(module_class, "CONFIG_SCHEMA", None)
    if schema is None:
        # Never a configure action for a module without a schema (PLAN §6.4).
        raise ValueError(f"{item.module_id}: CONFIGURABLE lists a module without CONFIG_SCHEMA")
    if module_class.MODULE_ID != item.module_id:
        raise ValueError(f"{item.module_id}: class {item.class_name} is "
                         f"{module_class.MODULE_ID!r}")
    module_id = item.module_id
    keywords = tuple(item.keywords) + GENERIC_KEYWORDS
    patch = cs.patch_model(schema)
    common = dict(module=None, member_perms=("manage_guild",), keywords=keywords)

    async def _get(ctx: ActionContext, params: NoParams) -> ActionResult:
        return await get_config(ctx, module_id)

    async def _configure(ctx: ActionContext, params) -> ActionResult:
        return await configure(ctx, params, module_id)

    async def _state(ctx: ActionContext, params: StateParams) -> ActionResult:
        return await set_state(ctx, params, module_id)

    action(f"{module_id}.get_config", params=NoParams, risk=Risk.READ,
           sensitivity="manage_guild", **common)(_get)
    action(f"{module_id}.configure", params=patch, risk=item.risk,
           always_confirm=item.always_confirm, timeout_s=30.0,
           undo="module_config.restore", **common)(_configure)
    action(f"{module_id}.set_state", params=StateParams, risk=item.risk,
           always_confirm=item.always_confirm, timeout_s=30.0,
           undo="module_config.restore", **common)(_state)


# --------------------------------------------------------------------------- #
# Undo (P2-04): put a module's config / state back from the run's snapshot
# --------------------------------------------------------------------------- #

def _configurable(module_id: Optional[str]) -> Optional[Configurable]:
    return next((c for c in CONFIGURABLE if c.module_id == module_id), None)


async def restore(ctx: ActionContext, run_id: int) -> ActionResult:
    """The inverse of ``<module>.configure`` / ``set_state`` (``actions.undo``).

    Refuses when the config changed since the run (``/config``, the
    dashboard, another shade): an undo never overwrites someone else's work
    (P2-03 Précisions). Saves through the module manager, never SQL.
    """
    from actions.undo import load_run, usable_snapshot

    ids = [f"{c.module_id}.{verb}" for c in CONFIGURABLE for verb in ("configure", "set_state")]
    row, refusal = await load_run(ctx, run_id, ids)
    if refusal is not None:
        return refusal
    snap = usable_snapshot(row)
    module_id = snap.get("module")
    item = _configurable(module_id)
    if item is None or not str(row.get("action_id", "")).startswith(f"{module_id}."):
        return _refused("undo_unknown")
    # The same rights as the change itself (Manage Server, like /config).
    missing = [k for k in ("manage_guild",)
               if not getattr(getattr(ctx.actor.member, "guild_permissions", None), k, False)]
    if missing and getattr(ctx.actor.member, "id", None) != getattr(ctx.guild, "owner_id", None):
        return ActionResult.refused("member_perms", permissions=missing)
    manager, module_class, refusal = _module(ctx, module_id)
    if refusal is not None:
        return refusal
    guild_id = ctx.guild.id
    actor_id = ctx.actor.id
    if snap.get("kind") == "module_state":
        try:
            current = await asyncio.wait_for(manager.get_module_state(guild_id, module_id),
                                             timeout=DB_TIMEOUT_S)
        except Exception:  # noqa: BLE001
            return ActionResult.failed("config_unavailable", module=module_id)
        if current != snap.get("after"):
            return _refused("undo_changed_since")
        ok, error = await manager.set_module_state(guild_id, module_id, snap.get("before"),
                                                   actor_id=actor_id)
        if not ok:
            return _refused(_STATE_REFUSALS.get(error or "", "config_unavailable"),
                            module=module_id)
        return ActionResult("ok", done={"module": module_id, "state": snap.get("before")},
                            data={"module": module_id, "state": snap.get("before")})
    try:
        stored = await _stored(manager, guild_id, module_id)
    except Exception:  # noqa: BLE001
        return ActionResult.failed("config_unavailable", module=module_id)
    if not manager.owns(stored):
        return _refused("config_foreign_app", module=module_id)
    if stored != snap.get("after"):
        return _refused("undo_changed_since")
    before = snap.get("before")
    if before is None:
        # Never configured before the run: the module goes back to nothing.
        instance = await _instance(manager, guild_id, module_id)
        if not await manager.delete_module_config(guild_id, module_id):
            return ActionResult.failed("config_unavailable", module=module_id)
        if instance is not None:
            try:
                await instance.load_config({})
                await instance.after_config_change(stored)
            except Exception:  # noqa: BLE001 - deleted; Discord tidy-up is best effort
                logger.warning("%s: tidy-up after an undo failed", module_id, exc_info=True)
        return ActionResult("ok", done={"module": module_id, "deleted": True},
                            data={"module": module_id, "config": "removed"})
    flat, detail = missing_permissions(ctx.guild, module_class, before)
    if flat:
        result = _refused("config_bot_perms", module=module_id, permissions=flat)
        result.data = {"missing": detail}
        return result
    ok, error = await manager.save_module_config(guild_id, module_id, before,
                                                 actor_id=actor_id, locale=ctx.locale)
    if not ok:
        return _refused("config_rejected", module=module_id, error=error or "")
    await _after_change(manager, guild_id, module_id, stored)
    return ActionResult("ok", done={"module": module_id, "restored": True},
                        data={"module": module_id, "config": "restored"})


def _register_restore() -> None:
    from actions.undo import UNDO_SURFACES, UndoParams

    async def _restore(ctx: ActionContext, params: UndoParams) -> ActionResult:
        return await restore(ctx, params.run_id)

    action("module_config.restore", module=None, params=UndoParams, risk=Risk.MEDIUM,
           surfaces=UNDO_SURFACES, timeout_s=30.0)(_restore)


def configurable_ids() -> List[str]:
    return [item.module_id for item in CONFIGURABLE]


for _item in CONFIGURABLE:
    try:
        _register(_item)
    except Exception:  # noqa: BLE001 - rule 13: one broken module costs its actions only
        logger.exception("Could not declare the config actions of %s", _item.module_id)
_register_restore()


__all__ = ["CONFIGURABLE", "Configurable", "StateParams", "get_config", "configure",
           "set_state", "restore", "missing_permissions", "configurable_ids"]
