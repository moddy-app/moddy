"""Actions of the shades themselves (PLAN §6.4, §8.7 a, §9.7, P1-08).

Declared like any other action (``actions.registry.action``) and run by the
same runner. All ``LOW``: the part 1 ceiling for a shade.

- ``shades.react``: add a reaction (Unicode emoji, or an emoji of this
  server) to the requester's message or the last message of the turn. A
  reaction often replaces an answer (§4.6).
- ``privacy.opt_out``: the requester stops being read, here or everywhere.
  The shade answers once more (this turn), then no longer sees them.
- ``privacy.erase_my_data``: never erases directly. It posts the "erase my
  data" button only the requester can click (``utils/shades_privacy_views``):
  irreversible, so a button, not a "yes" in the chat.
- ``shades.block_user``: the shade stops answering the **requester**. It has
  no target parameter: "block Paul" can never block Paul. The code accepts
  it only when the requester's own turn is classified ``serious`` or
  ``severe`` (``shades/abuse.py``); the block itself is the automatic one.
  The only write a turn with no requester may run (``initiative=True``).

These handlers read the turn state a shade puts in ``ActionContext.extras``
(see :class:`TurnState`); without it (another surface) they refuse.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Set

import discord
from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, LazyParams, NoParams, Risk

logger = logging.getLogger("moddy.shades.native_actions")

TURN_STATE = "shade_turn"


@dataclass
class TurnState:
    """What a shade turn hands its actions (``ctx.extras[TURN_STATE]``)."""

    request_message_id: Optional[int] = None
    last_message_id: Optional[int] = None
    #: ``async () -> abuse.Outcome``: classify the requester's own turn now
    #: (once; the service reuses the outcome afterwards).
    record_attempt: Optional[Callable[[], Awaitable[Any]]] = None
    #: Set by the tool adapter when the Guard saw a manipulation.
    guard_manipulation: bool = False
    #: Locale of what the shade posts (server language).
    locale: str = "en-US"
    #: What actions really did this turn (``action_id`` → done), for the record.
    done: Dict[str, Any] = field(default_factory=dict)
    #: Display names of the authors in this turn's context (``memory.remember``
    #: refuses a member note naming someone else, P2-06).
    names: Dict[int, str] = field(default_factory=dict)
    #: Deterministic signals of this turn for ``shades.report_to_team`` (P2-16):
    #: request moderation flags, guard verdict. Set by the service.
    report_signals: Dict[str, Any] = field(default_factory=dict)
    #: A configured guardrail failed (P2-16, PLAN §8.9): no action, no memory
    #: write, no search this turn — never less careful.
    restricted: bool = False
    #: Action ids offered to the model this turn (``tools.load`` skips them
    #: and the service adds what it loads).
    offered: Set[str] = field(default_factory=set)
    #: ``(spec) -> bool``: what the service would never offer this turn
    #: (restricted mode, initiative); ``tools.load`` loads nothing else.
    tool_filter: Optional[Callable[[Any], bool]] = None
    #: Tools added by ``tools.load`` this turn (capped).
    found: int = 0
    #: What a ``*.create`` action made this turn: id → ``{"kind", "name"}``. The
    #: judge reads it, so "create a role and give it to X" is one request.
    created: Dict[int, Dict[str, str]] = field(default_factory=dict)


def turn_state(ctx: ActionContext) -> Optional[TurnState]:
    state = ctx.extras.get(TURN_STATE)
    return state if isinstance(state, TurnState) else None


# --------------------------------------------------------------------------- #
# shades.react
# --------------------------------------------------------------------------- #

_CUSTOM = re.compile(r"^<(a?):([A-Za-z0-9_]{2,32}):(\d{15,22})>$")
_JOINERS = {"‍", "️", "︎", "⃣"}


def is_unicode_emoji(text: str) -> bool:
    """One short emoji sequence: symbols, joiners, skin tones, flags only."""
    if not text or len(text) > 16:
        return False
    for ch in text:
        if ch in _JOINERS:
            continue
        cat = unicodedata.category(ch)
        if cat not in ("So", "Sk", "Mn") and not ("\U0001F1E6" <= ch <= "\U0001F1FF"):
            return False
    return any(unicodedata.category(ch) == "So" or "\U0001F1E6" <= ch <= "\U0001F1FF"
               for ch in text)


def resolve_emoji(guild, text: str):
    """The emoji to add, or None: Unicode, or a custom emoji **of this server**."""
    text = (text or "").strip()
    match = _CUSTOM.match(text)
    if match:
        emoji_id = int(match.group(3))
        for emoji in getattr(guild, "emojis", None) or ():
            if getattr(emoji, "id", None) == emoji_id and getattr(emoji, "available", True):
                from shades.server_emojis import is_usable   # P2-14: role-locked = no
                return emoji if is_usable(emoji) else None
        return None
    if is_unicode_emoji(text):
        return text
    if getattr(guild, "emojis", None):   # P2-14: ":name:" / "name" of a server emoji
        from shades.server_emojis import resolve_name
        return resolve_name(guild, text)
    return None


class ReactParams(BaseModel):
    model_config = {"extra": "forbid"}

    emoji: str = Field(..., min_length=1, max_length=64,
                       description="A Unicode emoji, or a custom emoji of this server as <:name:id> "
                                   "or :name:")
    message: Literal["request", "last"] = Field(
        "request", description="'request' = the message you are answering; 'last' = the last "
                               "message of the conversation")


@action("shades.react", module="shades", params=ReactParams, risk=Risk.LOW,
        bot_perms=("add_reactions", "read_message_history"), scope="channel",
        surfaces=("shade",), keywords=("react", "réagis", "emoji"), always_offer=True)
async def react(ctx: ActionContext, params: ReactParams) -> ActionResult:
    state = turn_state(ctx)
    if state is None or ctx.channel is None:
        return ActionResult.refused("surface")
    message_id = state.request_message_id if params.message == "request" else (
        state.last_message_id or state.request_message_id)
    if not message_id:
        return ActionResult.refused("message_missing")
    emoji = resolve_emoji(ctx.guild, params.emoji)
    if emoji is not None and getattr(emoji, "id", None):   # P2-14: excluded by the server
        from modules.shades import get_settings
        from shades.expression import settings_of
        if emoji.id in settings_of(await get_settings(ctx.bot, ctx.guild.id)).emojis.excluded:
            emoji = None
    if emoji is None:
        return ActionResult.refused("emoji_invalid")
    partial = ctx.channel.get_partial_message(message_id)
    await partial.add_reaction(emoji)  # Forbidden / NotFound → the runner says "failed"
    return ActionResult("ok", done={"emoji": str(emoji), "message_id": message_id},
                        data={"reacted": str(emoji)})


# --------------------------------------------------------------------------- #
# privacy.opt_out / privacy.erase_my_data
# --------------------------------------------------------------------------- #

class OptOutParams(BaseModel):
    model_config = {"extra": "forbid"}

    scope: Literal["here", "everywhere"] = Field(
        "here", description="'here' = this server only; 'everywhere' = every server")


@action("privacy.opt_out", module=None, params=OptOutParams, risk=Risk.LOW,
        surfaces=("shade",), keywords=("read", "lire", "lis", "opt", "privacy", "privé"))
async def opt_out(ctx: ActionContext, params: OptOutParams) -> ActionResult:
    from shades import privacy

    user_id = ctx.actor.id
    if user_id is None:
        return ActionResult.refused("not_requester")
    scope = privacy.GLOBAL if params.scope == "everywhere" else ctx.guild.id
    result = await privacy.opt_out(ctx.bot, user_id, scope)
    if not result.ok:
        return ActionResult.failed("privacy_failed")
    return ActionResult("ok", done={"scope": params.scope},
                        data={"opted_out": params.scope,
                              "note": "You will not read this member any more after this "
                                      "answer; they can change it in /preferences."})


@action("privacy.erase_my_data", module=None, params=NoParams, risk=Risk.LOW,
        bot_perms=("send_messages", "read_message_history"), scope="channel",
        surfaces=("shade",), keywords=("erase", "efface", "supprime", "delete", "data", "données"))
async def erase_my_data(ctx: ActionContext, params: NoParams) -> ActionResult:
    from utils.shades_privacy_views import erase_prompt_view

    user_id = ctx.actor.id
    state = turn_state(ctx)
    if user_id is None or state is None or ctx.channel is None:
        return ActionResult.refused("not_requester")
    view = erase_prompt_view(user_id, state.locale)
    reference = None
    if state.request_message_id:
        reference = ctx.channel.get_partial_message(state.request_message_id)
    message = await ctx.channel.send(view=view, reference=reference, mention_author=False,
                                     allowed_mentions=discord.AllowedMentions.none())
    return ActionResult("ok", done={"button_message_id": getattr(message, "id", None)},
                        data={"erased": False,
                              "note": "Nothing is erased yet: a button only this member can "
                                      "click was posted. Tell them to click it."})


# --------------------------------------------------------------------------- #
# shades.block_user
# --------------------------------------------------------------------------- #

class BlockParams(BaseModel):
    model_config = {"extra": "forbid"}

    reason: str = Field("", max_length=200, description="Why, in a few words (for the moderators)")


BLOCKING_LEVELS = ("serious", "severe")


@action("shades.block_user", module="shades", params=BlockParams, risk=Risk.LOW,
        surfaces=("shade",), initiative=True, keywords=("block", "bloque", "ignore"),
        always_offer=True)
async def block_user(ctx: ActionContext, params: BlockParams) -> ActionResult:
    state = turn_state(ctx)
    if ctx.actor.id is None or state is None or state.record_attempt is None:
        return ActionResult.refused("block_not_allowed")
    outcome = await state.record_attempt()
    level = getattr(outcome, "level", None)
    if level not in BLOCKING_LEVELS:
        return ActionResult.refused("block_not_allowed")
    from shades import blocks

    blocked = getattr(outcome, "blocked_s", None) or await blocks.is_blocked(
        ctx.actor.id, ctx.guild.id, bot=ctx.bot)
    if not blocked:
        # Past the automatic steps: moderators / the team decide (alerted).
        return ActionResult.refused("block_escalated")
    return ActionResult("ok", done={"level": level, "seconds": getattr(outcome, "blocked_s", None)},
                        data={"blocked": True})


# --------------------------------------------------------------------------- #
# shades.tell_staff (P2-10, PLAN §4.5)
# --------------------------------------------------------------------------- #

@action("shades.tell_staff", module="shades",
        params=LazyParams("shades.staff_channel", "TellStaffParams"), risk=Risk.LOW,
        surfaces=("shade",), keywords=("staff", "modérateur", "moderator", "admin", "modo"))
async def tell_staff(ctx: ActionContext, params) -> ActionResult:
    """Ask the staff, flag a problem or report an action, in the shade's staff
    channel. Rate-limited, grouped, the role mentioned only when urgent, and
    refused when the staff channel's readers could not read this channel."""
    from shades import staff_channel

    posted = await staff_channel.report(
        ctx.bot, ctx.guild, text=params.message, topic=f"{params.kind}:{params.topic or ''}",
        source=ctx.channel, urgent=params.urgent)
    if posted.status == "grouped":   # the same topic was raised a moment ago
        return ActionResult("ok", done={"kind": params.kind, "grouped": True},
                            data={"posted": False, "grouped": True})
    if not posted.ok:
        return ActionResult.refused(f"staff_{posted.status}")
    return ActionResult("ok", done={"kind": params.kind, "mentioned": posted.mentioned},
                        data={"posted": True, "grouped": False})


# --------------------------------------------------------------------------- #
# shades.report_to_team (P2-16, PLAN §8.7 b): a situation for the Moddy team.
# The shade proposes, the code classifies (shades/reports.py, lazy).
# --------------------------------------------------------------------------- #

class ReportParams(BaseModel):
    model_config = {"extra": "forbid"}

    category: Literal["threat", "distress", "abuse", "manipulation", "server_anomaly",
                      "other"] = Field(description="What kind of situation")
    severity: Literal["low", "medium", "high"] = Field(
        "medium", description="How serious it looks to you (the code decides)")
    summary: str = Field(..., min_length=3, max_length=200,
                         description="One neutral sentence for the Moddy team")


@action("shades.report_to_team", module="shades", params=ReportParams, risk=Risk.LOW,
        surfaces=("shade",), keywords=("report", "signale", "équipe moddy", "danger",
                                       "threat", "menace"))
async def report_to_team(ctx: ActionContext, params: ReportParams) -> ActionResult:
    """Report a situation beyond what the shade should handle to the Moddy team
    (real threat, distress, persistent abuse, abnormal server behaviour)."""
    from shades import reports

    state = turn_state(ctx)
    if state is None or ctx.guild is None:
        return ActionResult.refused("surface")
    signals = dict(state.report_signals)
    if state.record_attempt is not None:
        outcome = await state.record_attempt()
        if getattr(outcome, "level", None):
            signals["attempt"] = outcome.level
    status = await reports.submit(
        ctx.bot, guild_id=ctx.guild.id, user_id=ctx.actor.id, category=params.category,
        source="shade", summary=params.summary, excerpt=ctx.request_text or "",
        signals=signals, proposed=params.severity, shade=ctx.via_shade or "moddy",
        done=", ".join(sorted(state.done))[:120])
    if status in ("posted", "fallback"):
        return ActionResult("ok", done={"category": params.category}, data={"sent": True})
    if status == "duplicate":
        return ActionResult("ok", done={"category": params.category, "grouped": True},
                            data={"sent": False, "already_reported": True})
    return ActionResult.refused(f"team_report_{status}")


# --------------------------------------------------------------------------- #
# Server triggers (P2-11, PLAN §4.1): triggers.add|update|remove, wake_words.add|
# remove (Manage Server; commanders roles re-checked by the handler; delegable),
# triggers.add_own (the shade on its own: code conditions, no requester right)
# and the undo triggers.restore. Rules: shades/triggers.py; handlers:
# services/shades_triggers.py (both imported on first use, RAM budget).
# --------------------------------------------------------------------------- #

def _trigger_handler(name: str):
    async def handle(ctx, params):
        from services import shades_triggers
        return await getattr(shades_triggers, name)(ctx, params)
    return handle


_TRIGGER_KW = ("trigger", "déclencheur", "réplique", "surnom", "nickname")
for _id, _params, _name, _perms, _surfaces in (
        ("triggers.add", "AddParams", "add", True, ("shade",)),
        ("triggers.update", "UpdateParams", "update", True, ("shade",)),
        ("triggers.remove", "WordParams", "remove", True, ("shade",)),
        ("wake_words.add", "WakeAddParams", "wake_add", True, ("shade",)),
        ("wake_words.remove", "WordParams", "wake_remove", True, ("shade",)),
        ("triggers.add_own", "AddParams", "add_own", False, ("shade",)),
        ("triggers.restore", None, "restore", True, ("human", "dashboard"))):
    action(_id, module="shades", risk=Risk.LOW, surfaces=_surfaces, timeout_s=30.0,
           params=(LazyParams("shades.triggers", _params) if _params
                   else LazyParams("actions.undo", "UndoParams")),
           member_perms=("manage_guild",) if _perms else (), delegable=_perms,
           keywords=_TRIGGER_KW if _params else (),
           undo="triggers.restore" if _params else None)(_trigger_handler(_name))


# --------------------------------------------------------------------------- #
# Scheduled wake-ups (P2-12, PLAN §4.2 bis): wakeup.schedule|update|cancel|list.
# Rights are checked by the handler (the creator or Manage Server); rules in
# shades/wakeups.py, handlers in services/shades_wakeups.py (lazy, RAM budget).
# --------------------------------------------------------------------------- #

def _wakeup_handler(name: str):
    async def handle(ctx, params):
        from services import shades_wakeups
        return await getattr(shades_wakeups, name)(ctx, params)
    return handle


for _id, _params, _risk in (("schedule", "ScheduleParams", Risk.LOW),
                            ("update", "UpdateParams", Risk.LOW),
                            ("cancel", "IdParams", Risk.LOW),
                            ("list", "ListParams", Risk.READ)):
    action(f"wakeup.{_id}", module="shades", risk=_risk, surfaces=("shade",), timeout_s=20.0,
           params=LazyParams("shades.wakeups", _params),
           keywords=("réveil", "wake", "rappel", "programme", "schedule", "tous les", "every",
                     "demain", "tomorrow"))(_wakeup_handler(_id))


# --------------------------------------------------------------------------- #
# Discord event subscriptions (P2-13, PLAN §4.2 ter): events.subscribe|update|
# unsubscribe|list. Rights checked by the handler (commanders, or the shade on its
# own when events.on_own); rules in shades/events.py, handlers in
# services/shades_events.py (both lazy, RAM budget).
# --------------------------------------------------------------------------- #

def _events_handler(name: str):
    async def handle(ctx, params):
        from services import shades_events
        return await getattr(shades_events, name)(ctx, params)
    return handle


for _id, _params, _risk in (("subscribe", "SubscribeParams", Risk.LOW),
                            ("update", "UpdateParams", Risk.LOW),
                            ("unsubscribe", "IdParams", Risk.LOW),
                            ("list", "ListParams", Risk.READ)):
    action(f"events.{_id}", module="shades", risk=_risk, surfaces=("shade",), timeout_s=20.0,
           params=LazyParams("shades.events", _params),
           keywords=("boost", "arrive", "joins", "événement", "event",
                     "abonne", "subscribe"))(_events_handler(_id))


# --------------------------------------------------------------------------- #
# Expression (P2-14, PLAN §10.2, §11): gif.send (the code picks the GIF of the
# tag) and jokes.random (a real joke in the conversation's language). Rules in
# shades/gifs.py and services/jokes_service.py, handlers lazy (RAM budget).
# --------------------------------------------------------------------------- #

async def _gif_send(ctx, params):
    from services import shades_gifs
    return await shades_gifs.send(ctx, params)


async def _jokes_random(ctx, params):
    from services import jokes_service
    return await jokes_service.random_action(ctx, params)


action("gif.send", module="shades", params=LazyParams("shades.gifs", "SendParams"),
       risk=Risk.LOW, bot_perms=("send_messages", "embed_links"), scope="channel",
       surfaces=("shade",), timeout_s=20.0,
       keywords=("gif", "réaction", "reaction", "lol", "mdr", "bravo"))(_gif_send)
action("jokes.random", module="shades", params=LazyParams("services.jokes_service", "RandomParams"),
       risk=Risk.READ, surfaces=("shade",), timeout_s=30.0,
       keywords=("blague", "joke", "witz", "chiste", "piada", "drôle", "funny",
                 "raconte", "tell me"))(_jokes_random)


# --------------------------------------------------------------------------- #
# Skills (P2-15, PLAN §5.5): skills.read loads a skill named in the index.
# Always offered, outside the tool budget (ai_tools.EXTRA_TOOLS: the index is in
# every prompt); rules in shades/skills.py,
# imported on first use (RAM budget).
# --------------------------------------------------------------------------- #

async def _skills_read(ctx, params):
    from shades import skills
    return await skills.read_action(ctx, params)


action("skills.read", module="shades", params=LazyParams("shades.skills", "ReadParams"),
       risk=Risk.READ, surfaces=("shade",), timeout_s=10.0,
       keywords=("skill", "compétence", "procédure", "procedure", "faq"))(_skills_read)


# --------------------------------------------------------------------------- #
# tools.load: the model sees a few tools with their full definition (the ones
# the conversation's words point to) and a catalogue of every tool it may use
# here (ai_tools.catalog, in the system prompt). It loads a catalogue tool by
# its exact name; the service offers it from the model's next step and keeps
# it for the conversation (services/shades_service._Tooling). Same filters as
# the catalogue: nothing the requester could not already ask. Always offered,
# outside the tool budget (ai_tools.EXTRA_TOOLS).
# --------------------------------------------------------------------------- #

class LoadToolsParams(BaseModel):
    model_config = {"extra": "forbid"}

    names: List[str] = Field(min_length=1, max_length=6,
                             description="Exact tool names from the TOOL CATALOGUE "
                                         "(e.g. ['roles__assign', 'members__find']).")


async def _tools_load(ctx, params):
    """Load catalogue tools by name. Same filters as the catalogue (risk
    ceiling, Guard, the turn's own filter); unknown names are reported."""
    from actions import policy, registry
    from actions.adapters import ai_tools

    state = turn_state(ctx)
    offered = set(state.offered) if state is not None else set()
    keep = state.tool_filter if state is not None and state.tool_filter else (lambda _s: True)
    left = ai_tools.LOAD_TURN_MAX - (state.found if state is not None else 0)
    try:
        allowed = {s.id: s for s in registry.available_for(ctx, max_risk=policy.max_risk_for(
                   ctx.actor.group)) if s.id not in ai_tools.EXTRA_TOOLS and keep(s)}
    except Exception:  # noqa: BLE001 - nothing loaded is a safe answer
        logger.exception("tools.load could not list the actions")
        allowed = {}
    loaded, already, unknown, over = [], [], [], []
    for raw in params.names:
        name = str(raw or "").strip()
        action_id = ai_tools.action_id_of(name) if "__" in name else name
        tool = ai_tools.tool_name(action_id)
        if action_id in offered or tool in loaded:
            already.append(tool)
        elif action_id not in allowed:
            unknown.append(name[:80])
        elif len(loaded) >= left:
            over.append(tool)
        else:
            loaded.append(tool)
    if loaded:
        note = ("Loaded: these tools are yours from your next step. Call the one that does "
                "exactly what was asked, with parameters from the member's own words.")
    elif already and not unknown:
        note = "Already among your tools: call it directly."
    else:
        note = ("Not in your catalogue: you cannot do this from here. Say so plainly and "
                "point to /config if it is a setting.")
    data: Dict[str, Any] = {"found": [{"tool": t} for t in loaded], "note": note}
    if already:
        data["already_offered"] = already
    if unknown:
        data["unknown"] = unknown
    if over:
        data["not_loaded_too_many"] = over
    return ActionResult(status="ok", data=data,
                        done={"loaded": loaded} if loaded else {})


action("tools.load", module="shades", params=LoadToolsParams, risk=Risk.READ,
       surfaces=("shade",), timeout_s=5.0)(_tools_load)


# --------------------------------------------------------------------------- #
# Server quotas (P2-17, PLAN §5.4): quota.left answers "how many exchanges do I
# have left?" for the requester only. Rules in shades/quotas.py (lazy, RAM budget).
# --------------------------------------------------------------------------- #

async def _quota_left(ctx, params):
    from shades import quotas
    return await quotas.left_action(ctx, params)


action("quota.left", module="shades", params=NoParams, risk=Risk.READ, surfaces=("shade",),
       timeout_s=10.0, keywords=("reste", "left", "quota", "limite", "limit", "combien",
                                 "how many", "restan", "übrig"))(_quota_left)
