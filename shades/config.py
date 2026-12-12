"""Schema of ``guilds.data.modules.shades`` (PLAN §12) — part 1 keys + P2-01.

P2-06 key: ``memory`` (``guild`` / ``channel``: server and channel notes on,
default on; ``export_cap``: origin_guild | same_shade | all_shades, default
same_shade), read by ``shades/memory/``.

P2-04 key: ``pins`` (``on_own``: the shade may pin on its own, default on;
``max_per_channel_day``: 1-10, default 3), read by
``services/server_actions.py``.

P2-01 keys: ``confirmation`` (``mode``: never | critical | selected | always,
``actions``), ``judge_threshold`` (MEDIUM | HIGH) and ``delegation``
(``enabled``, ``actions``: "all" or ids, ``approvers``: "perms" or role ids),
read by ``actions.policy.PolicySettings.from_config``.

Pure: no Discord object, no database, no network. ``modules/shades.py``
delegates ``validate_config`` / ``get_default_config`` here and
``shades.is_available`` decides where the module exists at all.

Unknown keys are **kept** (``extra="allow"``, at every level): the dashboard or
a later session may write part 2 keys (``initiative``, ``triggers``,
``channels.dedicated``...) before this build knows them, and a save from
/config must never drop them. They are stored as they are and never
interpreted here.

Channel lists (PLAN §8.8):

- ``ignored``: the shade perceives nothing there and never answers there (no
  wake-up, no context buffer). What was said there can still be reached by
  later read-only sources (message search, memory — part 2).
- ``blind``: everything ``ignored`` does, **and** the channel is excluded from
  every source: never read, never in a context, a search, a memory note or a
  summary. In part 1 (no search, no memory) both lists behave the same at
  runtime; both keys exist so part 2 can tell them apart.
- ``confidential``: the shade may talk there, but nothing said there ever
  leaves the channel (enforced by ``shades/confidentiality.py``, P1-07).

A thread follows its parent channel: pass ``parent_id`` to the helpers.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)
from pydantic_core import PydanticCustomError

from shades.builtin import MODDY_SHADE_ID

#: Same values as modules.module_manager.STATE_* (kept literal here so the
#: pure core does not import the module manager).
STATE_ACTIVE = "active"
STATE_PAUSED = "paused"
STATE_SIMULATION = "simulation"
STATES = (STATE_PAUSED, STATE_SIMULATION, STATE_ACTIVE)

COMMANDERS_PERMS = "perms"   # Discord permissions only
COMMANDERS_ROLES = "roles"   # + the listed roles (semantics: PLAN §19 question 3)
COMMANDERS_MODES = (COMMANDERS_PERMS, COMMANDERS_ROLES)

VOICE_ON_DEMAND = "on_demand"
VOICE_OFF = "off"
VOICE_MODES = (VOICE_ON_DEMAND, VOICE_OFF)

DEFAULT_BLOCK_PERMISSION = "moderate_members"

#: Discord caps a ChannelSelect / RoleSelect at 25 values; the lists follow so
#: the /config panel can always show what is stored.
MAX_CHANNELS_PER_LIST = 25
MAX_COMMANDER_ROLES = 25

#: Built-in shades: Moddy only (PLAN §2.1).
ALLOWED_SHADE_IDS = (MODDY_SHADE_ID,)


def is_custom_shade_id(value: Any) -> bool:
    """A custom shade (P2-09) is stored as the decimal text of its ``shades.id``."""
    return (isinstance(value, str) and value.isdigit() and not value.startswith("0")
            and len(value) <= 19)

CHANNEL_LISTS = ("ignored", "blind", "confidential")

#: P2-01 (PLAN §7.4, §7.7, §12). Same values as ``actions/policy.py`` (kept
#: literal: the pure config does not import the actions package).
CONFIRM_MODES = ("never", "critical", "selected", "always")
DEFAULT_CONFIRM_MODE = "critical"
JUDGE_THRESHOLDS = ("MEDIUM", "HIGH")      # CRITICAL is not a choice: HIGH is always judged
DEFAULT_JUDGE_THRESHOLD = "HIGH"
APPROVERS_PERMS = "perms"
MAX_LISTED_ACTIONS = 50
MAX_APPROVER_ROLES = 25
_ACTION_ID_MAX = 64


class ShadesConfigError(ValueError):
    """A stored or submitted config is invalid.

    ``code`` maps to the i18n key ``modules.shades.errors.<code>``; ``params``
    fill its placeholders.
    """

    def __init__(self, code: str, **params: Any):
        super().__init__(code)
        self.code = code
        self.params = params


def _fail(code: str, **params: Any) -> PydanticCustomError:
    return PydanticCustomError("shades_config", code, {"code": code, **params})


def _snowflake_list(value: Any, *, limit: int, code_type: str) -> List[int]:
    """Discord ids as positive ints, deduplicated in order.

    Accepts ints and digit strings (a dashboard may send snowflakes as strings
    to survive JavaScript numbers). Bools are not ids.
    """
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise _fail(f"invalid_{code_type}_id")
    out: List[int] = []
    for item in value:
        if isinstance(item, bool):
            raise _fail(f"invalid_{code_type}_id")
        if isinstance(item, int):
            number = item
        elif isinstance(item, str) and item.strip().isdigit():
            number = int(item.strip())
        else:
            raise _fail(f"invalid_{code_type}_id")
        if number <= 0:
            raise _fail(f"invalid_{code_type}_id")
        if number not in out:
            out.append(number)
    if len(out) > limit:
        raise _fail(f"too_many_{code_type}s", max=limit)
    return out


class ShadesChannels(BaseModel):
    model_config = ConfigDict(extra="allow")

    ignored: List[int] = Field(default_factory=list)
    blind: List[int] = Field(default_factory=list)
    confidential: List[int] = Field(default_factory=list)

    @field_validator("ignored", "blind", "confidential", mode="before")
    @classmethod
    def _ids(cls, value: Any) -> List[int]:
        return _snowflake_list(value, limit=MAX_CHANNELS_PER_LIST, code_type="channel")


class ShadesCommanders(BaseModel):
    model_config = ConfigDict(extra="allow")

    mode: str = COMMANDERS_PERMS
    roles: List[int] = Field(default_factory=list)

    @field_validator("mode", mode="before")
    @classmethod
    def _mode(cls, value: Any) -> str:
        if value is None:
            return COMMANDERS_PERMS
        if value not in COMMANDERS_MODES:
            raise _fail("invalid_commanders_mode")
        return value

    @field_validator("roles", mode="before")
    @classmethod
    def _roles(cls, value: Any) -> List[int]:
        return _snowflake_list(value, limit=MAX_COMMANDER_ROLES, code_type="role")


def _action_ids(value: Any) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise _fail("invalid_action_id")
    out: List[str] = []
    for item in value:
        if (not isinstance(item, str) or not item or len(item) > _ACTION_ID_MAX
                or "." not in item or not all(c.isalnum() or c in "._" for c in item)):
            raise _fail("invalid_action_id")
        if item not in out:
            out.append(item)
    if len(out) > MAX_LISTED_ACTIONS:
        raise _fail("too_many_actions", max=MAX_LISTED_ACTIONS)
    return out


class ShadesConfirmation(BaseModel):
    """When the requester must confirm a shade's action (PLAN §7.4)."""

    model_config = ConfigDict(extra="allow")

    mode: str = DEFAULT_CONFIRM_MODE
    actions: List[str] = Field(default_factory=list)   # used by mode "selected"

    @field_validator("mode", mode="before")
    @classmethod
    def _mode(cls, value: Any) -> str:
        if value is None:
            return DEFAULT_CONFIRM_MODE
        if value not in CONFIRM_MODES:
            raise _fail("invalid_confirmation_mode")
        return value

    @field_validator("actions", mode="before")
    @classmethod
    def _actions(cls, value: Any) -> List[str]:
        return _action_ids(value)


class ShadesDelegation(BaseModel):
    """Asking someone with the rights when the requester lacks them (PLAN §7.7)."""

    model_config = ConfigDict(extra="allow")

    enabled: bool = True
    actions: Any = "all"            # "all" or a list of action ids
    approvers: Any = APPROVERS_PERMS  # "perms" or a list of role ids

    @field_validator("enabled", mode="before")
    @classmethod
    def _enabled(cls, value: Any) -> bool:
        if value is None:
            return True
        if not isinstance(value, bool):
            raise _fail("invalid_delegation")
        return value

    @field_validator("actions", mode="before")
    @classmethod
    def _actions(cls, value: Any) -> Any:
        if value is None or value == "all":
            return "all"
        return _action_ids(value)

    @field_validator("approvers", mode="before")
    @classmethod
    def _approvers(cls, value: Any) -> Any:
        if value is None or value == APPROVERS_PERMS:
            return APPROVERS_PERMS
        return _snowflake_list(value, limit=MAX_APPROVER_ROLES, code_type="role")


#: P2-04 (PLAN §6.4 bis): pins a shade makes on its own.
DEFAULT_PINS_PER_CHANNEL_DAY = 3
MAX_PINS_PER_CHANNEL_DAY = 10


class ShadesPins(BaseModel):
    """Pins the shade makes **on its own** (PLAN §6.4 bis, §12). Requested pins
    only need the requester's Pin Messages permission."""

    model_config = ConfigDict(extra="allow")

    on_own: bool = True
    max_per_channel_day: int = DEFAULT_PINS_PER_CHANNEL_DAY

    @field_validator("on_own", mode="before")
    @classmethod
    def _on_own(cls, value: Any) -> bool:
        if value is None:
            return True
        if not isinstance(value, bool):
            raise _fail("invalid_pins")
        return value

    @field_validator("max_per_channel_day", mode="before")
    @classmethod
    def _max(cls, value: Any) -> int:
        if value is None:
            return DEFAULT_PINS_PER_CHANNEL_DAY
        if isinstance(value, bool) or not isinstance(value, int) or not (
                1 <= value <= MAX_PINS_PER_CHANNEL_DAY):
            raise _fail("invalid_pins", max=MAX_PINS_PER_CHANNEL_DAY)
        return value


MEMORY_VISIBILITIES = ("origin_guild", "same_shade", "all_shades")
DEFAULT_MEMORY_EXPORT_CAP = "same_shade"


class ShadesMemory(BaseModel):
    """Memory switches of the server (PLAN §9.3, §12, P2-06).

    ``guild`` / ``channel``: server and channel notes may be written and used.
    ``export_cap``: the widest scope a member note born here may have
    elsewhere (``origin_guild`` = nothing leaves this server).
    """

    model_config = ConfigDict(extra="allow")

    guild: bool = True
    channel: bool = True
    export_cap: str = DEFAULT_MEMORY_EXPORT_CAP

    @field_validator("guild", "channel", mode="before")
    @classmethod
    def _switch(cls, value: Any) -> bool:
        if value is None:
            return True
        if not isinstance(value, bool):
            raise _fail("invalid_memory")
        return value

    @field_validator("export_cap", mode="before")
    @classmethod
    def _cap(cls, value: Any) -> str:
        if value is None:
            return DEFAULT_MEMORY_EXPORT_CAP
        if value not in MEMORY_VISIBILITIES:
            raise _fail("invalid_memory")
        return value


def _permission_flags() -> frozenset:
    import discord  # noqa: PLC0415 - only the flag names, read lazily
    return frozenset(discord.Permissions.VALID_FLAGS)


class ShadesConfig(BaseModel):
    """Part 1 keys of the module config. Unknown keys are kept as they are."""

    model_config = ConfigDict(extra="allow")

    state: Literal["paused", "simulation", "active"] = STATE_PAUSED
    shade_id: str = MODDY_SHADE_ID
    channels: ShadesChannels = Field(default_factory=ShadesChannels)
    commanders: ShadesCommanders = Field(default_factory=ShadesCommanders)
    block_permission: str = DEFAULT_BLOCK_PERMISSION
    voice: str = VOICE_ON_DEMAND
    confirmation: ShadesConfirmation = Field(default_factory=ShadesConfirmation)
    judge_threshold: str = DEFAULT_JUDGE_THRESHOLD
    delegation: ShadesDelegation = Field(default_factory=ShadesDelegation)
    pins: ShadesPins = Field(default_factory=ShadesPins)
    memory: ShadesMemory = Field(default_factory=ShadesMemory)

    @field_validator("state", mode="before")
    @classmethod
    def _state(cls, value: Any) -> str:
        if value is None:
            return STATE_PAUSED
        if value not in STATES:
            raise _fail("invalid_state")
        return value

    @field_validator("shade_id", mode="before")
    @classmethod
    def _shade(cls, value: Any) -> str:
        if value is None:
            return MODDY_SHADE_ID
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            value = str(value)
        if value not in ALLOWED_SHADE_IDS and not is_custom_shade_id(value):
            raise _fail("invalid_shade")
        return value

    @field_validator("judge_threshold", mode="before")
    @classmethod
    def _judge_threshold(cls, value: Any) -> str:
        if value is None:
            return DEFAULT_JUDGE_THRESHOLD
        if value not in JUDGE_THRESHOLDS:
            raise _fail("invalid_judge_threshold")
        return value

    @field_validator("channels", "commanders", "confirmation", "delegation", "pins",
                     "memory", mode="before")
    @classmethod
    def _objects(cls, value: Any) -> Any:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise _fail("invalid_shape")
        return value

    @field_validator("block_permission", mode="before")
    @classmethod
    def _block_permission(cls, value: Any) -> str:
        if value is None:
            return DEFAULT_BLOCK_PERMISSION
        if not isinstance(value, str) or value not in _permission_flags():
            raise _fail("invalid_permission", permission=str(value)[:40])
        return value

    @field_validator("voice", mode="before")
    @classmethod
    def _voice(cls, value: Any) -> str:
        if value is None:
            return VOICE_ON_DEMAND
        if value not in VOICE_MODES:
            raise _fail("invalid_voice")
        return value

    # ------------------------------------------------------------------ #
    # Channel helpers (pure; a thread passes its parent channel id)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _hit(ids: List[int], channel_id: Optional[int], parent_id: Optional[int]) -> bool:
        return (channel_id is not None and channel_id in ids) or (
            parent_id is not None and parent_id in ids)

    def is_blind(self, channel_id: Optional[int], parent_id: Optional[int] = None) -> bool:
        """Never read, never a source of anything."""
        return self._hit(self.channels.blind, channel_id, parent_id)

    def perceives(self, channel_id: Optional[int], parent_id: Optional[int] = None) -> bool:
        """The shade may see and answer messages here (not ignored, not blind)."""
        return not (self._hit(self.channels.ignored, channel_id, parent_id)
                    or self.is_blind(channel_id, parent_id))

    def is_confidential(self, channel_id: Optional[int],
                        parent_id: Optional[int] = None) -> bool:
        """Nothing said here may leave the channel."""
        return self._hit(self.channels.confidential, channel_id, parent_id)

    def to_storage(self) -> Dict[str, Any]:
        """The dict stored in ``guilds.data.modules.shades`` (unknown keys kept)."""
        return self.model_dump(mode="json")


def default_config() -> Dict[str, Any]:
    """Defaults of a guild that never configured Shades (paused, Moddy)."""
    return ShadesConfig().to_storage()


def parse_config(raw: Any) -> ShadesConfig:
    """Validate a stored or submitted config.

    Raises :class:`ShadesConfigError` with a stable ``code`` (first problem
    found) instead of Pydantic's own message, so the caller can translate it.
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ShadesConfigError("invalid_shape")
    try:
        return ShadesConfig.model_validate(raw)
    except ValidationError as exc:
        for err in exc.errors():
            ctx = err.get("ctx") or {}
            code = ctx.get("code")
            if code:
                params = {k: v for k, v in ctx.items() if k != "code"}
                raise ShadesConfigError(code, **params) from None
        raise ShadesConfigError("invalid_shape") from None


def load_config(raw: Any) -> Tuple[ShadesConfig, Optional[ShadesConfigError]]:
    """Lenient read for the hot path: never raises.

    An invalid stored config (hand-edited JSON, a bad dashboard push) yields
    the defaults — i.e. **paused** — plus the error, so a broken config can
    never switch the shade on by accident.
    """
    try:
        return parse_config(raw), None
    except ShadesConfigError as exc:
        return ShadesConfig(), exc
