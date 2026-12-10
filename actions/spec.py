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

#: Who can call an action. ``human`` covers the slash and button surfaces.
SURFACE_GROUPS = ("human", "shade", "dashboard")

#: Actor surfaces → the surface group an :class:`ActionSpec` allows.
ACTOR_SURFACES = {"slash": "human", "button": "human", "shade": "shade",
                  "dashboard": "dashboard", "system": "system"}

ALL_SURFACES: FrozenSet[str] = frozenset(SURFACE_GROUPS)


class NoParams(BaseModel):
    """Parameters of an action that takes none."""

    model_config = {"extra": "forbid"}


@dataclass(frozen=True)
class ActionSpec:
    id: str                              # "shades.react", "server.info"
    module: Optional[str]                # module that must be active, or None (base feature)
    params: Type[BaseModel]              # Pydantic 2 → JSON Schema for the model
    risk: Risk
    member_perms: Tuple[str, ...] = ()   # Discord permissions of whoever ASKS
    bot_perms: Tuple[str, ...] = ()      # Discord permissions of the bot
    scope: Scope = "guild"               # where Discord checks those permissions
    targets: Tuple[str, ...] = ()        # params naming a member / role (hierarchy, origin)
    describe_key: str = ""               # i18n key: description for the model and the dashboard
    undo: Optional[str] = None           # id of the inverse action, if any
    sensitivity: Optional[str] = None    # permission needed to SEE the result (§8.8)
    surfaces: FrozenSet[str] = ALL_SURFACES
    #: The only write actions a turn with no requester (initiative) may run (§7.2).
    initiative: bool = False
    #: Keywords for :func:`actions.registry.select_relevant` (§14.2).
    keywords: Tuple[str, ...] = ()
    timeout_s: float = 10.0
    handler: Optional[Callable[..., Awaitable["ActionResult"]]] = field(
        default=None, compare=False, repr=False)

    @property
    def writes(self) -> bool:
        return self.risk > Risk.READ


@dataclass(frozen=True)
class Actor:
    """Who ASKS. ``member`` is None for a turn nobody asked for (initiative)."""

    surface: str                         # slash | button | shade | dashboard | system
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

    @property
    def initiative(self) -> bool:
        """A turn nobody asked for (no requester)."""
        return self.actor.id is None and self.actor.surface == "shade"


Status = Literal["ok", "refused", "failed", "simulated"]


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
