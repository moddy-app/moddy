"""The action contract (docs/features/shades/PLAN.md §6.2, P1-08).

An action is declared **once** (:class:`ActionSpec` + an async handler) and
called by a human (slash command, button), a shade (AI tool) or, later, the
dashboard — always through :func:`actions.runner.run`, the only execution
path. See docs/guides/ACTIONS.md.

This package never imports ``shades/``: the shades are one consumer among
others. Whatever a consumer needs to pass along (a shade's turn state, the
chunks of context for the origin of parameters) goes in
:class:`ActionContext` as plain data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Awaitable, Callable, Dict, FrozenSet, Literal, Optional, Sequence, Tuple, Type

from pydantic import BaseModel


class Risk(IntEnum):
    READ = 0        # read: config, server info, cases…
    LOW = 1         # write with no consequence for others: reaction, reminder, own privacy
    MEDIUM = 2      # visible write: create a channel, change a module, open a ticket
    HIGH = 3        # touches someone else: roles, timeout, kick, delete a channel
    CRITICAL = 4    # irreversible or massive: ban, mass delete, @everyone permissions


Scope = Literal["guild", "channel"]

#: Who can call an action. ``human`` covers the slash, text and button surfaces.
SURFACE_GROUPS = ("human", "shade", "dashboard")

#: Actor surfaces → the surface group an :class:`ActionSpec` allows.
ACTOR_SURFACES = {"slash": "human", "text": "human", "button": "human", "shade": "shade",
                  "dashboard": "dashboard", "system": "system"}

ALL_SURFACES: FrozenSet[str] = frozenset(SURFACE_GROUPS)


class NoParams(BaseModel):
    """Parameters of an action that takes none."""

    model_config = {"extra": "forbid"}


class LazyParams:
    """A parameter model imported on its first use (P2-04).

    Stands for the Pydantic class in :attr:`ActionSpec.params`: every
    attribute (``model_validate``, ``model_fields``, ``model_json_schema``...)
    is read from ``module.name``, imported the first time. Keeps rarely used
    actions out of the import cost (Shades RAM budget, docs/infra/RAILWAY.md).
    """

    __slots__ = ("module", "name", "_model")

    def __init__(self, module: str, name: str) -> None:
        self.module = module
        self.name = name
        self._model = None

    def load(self) -> Type[BaseModel]:
        if self._model is None:
            import importlib

            self._model = getattr(importlib.import_module(self.module), self.name)
        return self._model

    def __getattr__(self, attr: str):
        if attr.startswith("__") and attr.endswith("__") and attr != "__name__":
            raise AttributeError(attr)
        return getattr(self.load(), attr)

    def __call__(self, *args, **kwargs):
        return self.load()(*args, **kwargs)

    def __repr__(self) -> str:
        return f"LazyParams({self.module}.{self.name})"


def params_model(params) -> Type[BaseModel]:
    """The real Pydantic class behind ``ActionSpec.params``."""
    return params.load() if isinstance(params, LazyParams) else params


@dataclass(frozen=True)
class ActionSpec:
    id: str                              # "shades.react", "server.info"
    module: Optional[str]                # module that must be active, or None (base feature)
    params: Type[BaseModel]              # Pydantic 2 → JSON Schema (or a LazyParams)
    risk: Risk
    member_perms: Tuple[str, ...] = ()   # Discord permissions of whoever ASKS
    bot_perms: Tuple[str, ...] = ()      # Discord permissions of the bot
    scope: Scope = "guild"               # where Discord checks those permissions
    targets: Tuple[str, ...] = ()        # params naming a member / role (hierarchy, origin)
    #: The ``targets`` whose rank Discord does not check for this action
    #: (docs/guides/DISCORD_PERMISSIONS.md §2): they must exist, but the
    #: member hierarchy, the owner rule and the self rule do not apply. A
    #: role is given to anyone, the owner and oneself included, as long as
    #: the *role* is below the bot (and the requester); moving someone in
    #: voice only needs Move Members.
    unranked_targets: Tuple[str, ...] = ()
    describe_key: str = ""               # i18n key: description for the model and the dashboard
    #: Id of the inverse action, if any (P2-04): ``actions.undo(run_id)``
    #: runs it for whoever clicks, through the runner (full Guard).
    undo: Optional[str] = None
    sensitivity: Optional[str] = None    # permission needed to SEE the result (§8.8)
    surfaces: FrozenSet[str] = ALL_SURFACES
    #: The only write actions a turn with no requester (initiative) may run (§7.2).
    initiative: bool = False
    #: Keywords for :func:`actions.registry.select_relevant` (§14.2).
    keywords: Tuple[str, ...] = ()
    timeout_s: float = 10.0
    #: Always ask the requester to confirm before running it, whatever the
    #: server's confirmation mode (PLAN §7.4, P2-01). For actions whose effect
    #: is hard to see in advance (mass edits, an @everyone permission).
    always_confirm: bool = False
    #: False: the action also runs outside a server (a DM, a user-installed
    #: command). Only for a personal action: no module, no permission, no
    #: target, at most ``LOW`` (checked by :func:`actions.registry.register`).
    guild_only: bool = True
    #: The parameters and the result hold someone's own content (a reminder,
    #: a text to translate, a transcription): ``action_runs`` stores the
    #: length of every text, never the text itself (P2-02).
    private_content: bool = False
    #: Always among the tools offered to a shade, whatever the message
    #: (:func:`actions.registry.select_relevant`): the shade's core actions.
    always_offer: bool = False
    #: What the inverse action (``undo``) receives (P2-04): ``"run"`` = only
    #: ``{"run_id": <the run being undone>}`` (it reads its snapshot);
    #: ``"same"`` = the run's own parameters, plus ``channel_id`` (where the
    #: run happened) when the inverse takes one (assign ↔ remove, pin ↔ unpin).
    undo_params: str = "run"
    #: The parameter naming the channel where Discord checks ``member_perms``
    #: / ``bot_perms`` (P2-04): a channel scope is then checked in **that**
    #: channel, not the one the request was made in; a ``None`` value falls
    #: back to ``scope`` (``channels.create`` without a category: the guild).
    channel_param: Optional[str] = None
    #: ``risk_for(ctx, params) -> Risk``: a higher risk for these exact
    #: parameters (a mass mention, a dangerous permission). Never lower than
    #: ``risk``: the runner takes the max. The judge, the confirmation mode
    #: and the sensitive rate limit all use the effective risk.
    risk_for: Optional[Callable[[Any], "Risk"]] = field(default=None, compare=False, repr=False)
    #: False: a member without ``member_perms`` gets a refusal, never an
    #: approval request (P2-05: a sanction is never obtained by asking a
    #: moderator to click, PLAN §7.6, RL-03). Checked by
    #: :func:`actions.policy.can_delegate`, so the action is not offered to
    #: that member either.
    delegable: bool = True
    handler: Optional[Callable[..., Awaitable["ActionResult"]]] = field(
        default=None, compare=False, repr=False)

    @property
    def writes(self) -> bool:
        return self.risk > Risk.READ

    @property
    def description_key(self) -> str:
        """The i18n key of the description: ``describe_key``, else derived from the id
        (not stored per spec: ~80 specs live for the whole process, RAM budget, P2-11)."""
        return self.describe_key or f"actions.{self.id}.description"


@dataclass(frozen=True)
class Actor:
    """Who ASKS. ``member`` is None for a turn nobody asked for (initiative)."""

    surface: str                         # slash | text | button | shade | dashboard | system
    member: Any = None                   # discord.Member
    user_id: Optional[int] = None

    @property
    def id(self) -> Optional[int]:
        if self.user_id is not None:
            return self.user_id
        return getattr(self.member, "id", None)

    @property
    def group(self) -> str:
        return ACTOR_SURFACES.get(self.surface, self.surface)


@dataclass
class ActionContext:
    bot: Any
    guild: Any                           # discord.Guild
    channel: Any                         # the channel the action happens in, or None
    actor: Actor
    via_shade: Optional[str] = None      # shade running it, if any
    request_text: Optional[str] = None   # the requester's own words (judge, P2-01)
    turn_id: Optional[str] = None        # the shade turn's correlation id
    read_only: bool = False              # nothing that writes may run
    simulation: bool = False             # force a dry run (module state also decides)
    #: Context chunks of the turn (``.text``, ``.source``, ``.author_id``), kept
    #: for the record. Empty for a human surface.
    chunks: Sequence[Any] = ()
    #: ``origin(value) -> "requester" | "other" | "unknown"``: where a parameter
    #: comes from in this turn (PLAN §8.4 e). Set by a shade (it wraps
    #: ``shades.provenance.param_origin``); None on a human surface (the human
    #: typed every parameter).
    origin: Optional[Callable[[Any], str]] = None
    #: Free slot for the consumer (a shade puts its turn state here). The
    #: package never reads it; handlers declared by that consumer may.
    extras: Dict[str, Any] = field(default_factory=dict)
    #: The message the requester replied to, if any: the only other text the
    #: isolated judge may read (PLAN §7.3, P2-01).
    reply_text: Optional[str] = None
    #: Author of that replied-to message: replying to someone designates them
    #: without a doubt (``runner.ambiguous_target``).
    reply_author_id: Optional[int] = None
    #: The server's confirmation / judge / delegation settings
    #: (:class:`actions.policy.PolicySettings`); None = the defaults.
    policy: Any = None
    #: ``async (PendingRequest) -> bool``: post a confirmation card or an
    #: approval request (P2-01). Set by the consumer (a shade posts in the
    #: channel); None = nothing can be confirmed, so it is refused instead.
    on_pending: Optional[Callable[[Any], Awaitable[bool]]] = None
    #: ``trace(name) -> context manager`` with ``.set(**tags)``: a telemetry
    #: span around the judge call. Given by the consumer, never imported here.
    trace: Optional[Callable[[str], Any]] = None
    #: Set when an approver runs someone else's request (delegation, PLAN
    #: §7.7): the member who first asked. ``actor`` is then the approver.
    requested_by: Optional[int] = None
    #: The requester's language as a Discord locale code (``fr``, ``en-US``):
    #: the slash adapter sets ``interaction.locale``, a shade its conversation
    #: language. Handlers use it for defaults (a timezone, a target language).
    locale: Optional[str] = None
    #: Id of the message the requester replied to, if any (a shade's "translate
    #: this", "transcribe this"). Handlers fetch it from ``channel`` only.
    reply_to_id: Optional[int] = None
    #: ``action_runs.id`` of the run this one reverses (``actions.undo``,
    #: P2-04): written as ``action_runs.undo_of``.
    undo_of: Optional[int] = None

    @property
    def initiative(self) -> bool:
        """A turn nobody asked for (no requester)."""
        return self.actor.id is None and self.actor.surface == "shade"


#: ``pending``: nothing done yet, waiting for a confirmation or an approval
#: (P2-01); ``action_runs`` holds the request.
Status = Literal["ok", "refused", "failed", "simulated", "pending"]


@dataclass
class ActionResult:
    status: Status
    #: i18n key of the reason (refused / failed), e.g. ``actions.reasons.member_perms``.
    reason: Optional[str] = None
    #: Values of the reason's placeholders.
    reason_vars: Dict[str, Any] = field(default_factory=dict)
    #: What was REALLY done (audit, logs). Empty unless ``status == "ok"``.
    done: Dict[str, Any] = field(default_factory=dict)
    #: Data for the model (compact, English keys).
    data: Dict[str, Any] = field(default_factory=dict)
    #: i18n key + values of the line a human reads (slash surface).
    human_key: Optional[str] = None
    human_vars: Dict[str, Any] = field(default_factory=dict)
    #: Filled by the runner.
    action_id: str = ""
    risk: Optional[int] = None
    #: The Guard refused because a parameter came from someone else's content:
    #: a manipulation attempt (the consumer reports it, PLAN §8.7 a).
    manipulation: bool = False
    #: ``action_runs.id`` when the row was written by the runner itself
    #: (pending request, resumed request): ``run`` then writes no second row.
    run_id: Optional[int] = None
    #: The raw object for the surface that called (a channel, a
    #: transcription, the rows of a list), so a slash command renders its
    #: own card exactly as before. Never stored, never shown to the model.
    native: Any = field(default=None, compare=False, repr=False)
    #: Before / after record of what the action changed, stored as is in
    #: ``action_runs.snapshot`` (never truncated, never shown to the model):
    #: what an undo restores (P2-03 writes it, P2-04 reads it). See
    #: ``modules/config_schema.py::snapshot`` for the module config format.
    snapshot: Optional[Dict[str, Any]] = field(default=None, compare=False, repr=False)

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @classmethod
    def refused(cls, reason: str, **reason_vars: Any) -> "ActionResult":
        return cls("refused", reason=f"actions.reasons.{reason}", reason_vars=reason_vars)

    @classmethod
    def failed(cls, reason: str, **reason_vars: Any) -> "ActionResult":
        return cls("failed", reason=f"actions.reasons.{reason}", reason_vars=reason_vars)

    @property
    def reason_code(self) -> Optional[str]:
        """``actions.reasons.member_perms`` → ``member_perms``."""
        return self.reason.rsplit(".", 1)[-1] if self.reason else None


Handler = Callable[[ActionContext, BaseModel], Awaitable[ActionResult]]
