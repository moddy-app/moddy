"""Provider-neutral LLM request / response types (pure, no network).

These are *our* wire format. Every provider adapter translates them to and
from its own API, so callers (Shades first) never see a provider shape and the
provider can change without touching them (docs/features/shades/PLAN.md §5.3).

Money is always an integer number of **micro-dollars** (1 USD = 1_000_000):
floats do not add up exactly and a budget must.
"""

from __future__ import annotations

import json
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

MessageRole = Literal["system", "user", "assistant", "tool"]
FinishReason = Literal["stop", "length", "tool_calls", "content_filter", "error"]
ResponseFormat = Literal["text", "json"]

MICROS_PER_USD = 1_000_000


class ToolCall(BaseModel):
    """One tool call requested by the model, arguments already decoded.

    A model can return arguments that are not valid JSON (or not a JSON
    object). That never raises: the call comes back with ``invalid=True``,
    empty ``arguments``, the raw text in ``raw_arguments`` and the reason in
    ``error`` — the caller decides (usually: tell the model and let it retry).
    """

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    arguments: dict = Field(default_factory=dict)
    invalid: bool = False
    raw_arguments: Optional[str] = None
    error: Optional[str] = None

    @classmethod
    def decode(cls, id: str, name: str, raw: Any) -> "ToolCall":
        """Build a call from the provider's raw argument payload (str or dict)."""
        if isinstance(raw, dict):
            return cls(id=id, name=name, arguments=raw)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            # No arguments at all is a valid call to a parameterless tool.
            return cls(id=id, name=name, arguments={})
        if not isinstance(raw, str):
            return cls(id=id, name=name, invalid=True, raw_arguments=str(raw)[:2000],
                       error="arguments are neither a JSON string nor an object")
        try:
            value = json.loads(raw)
        except (TypeError, ValueError) as exc:
            return cls(id=id, name=name, invalid=True, raw_arguments=raw[:2000],
                       error=f"invalid JSON: {exc}")
        if not isinstance(value, dict):
            return cls(id=id, name=name, invalid=True, raw_arguments=raw[:2000],
                       error="arguments JSON is not an object")
        return cls(id=id, name=name, arguments=value)


class LLMMessage(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: MessageRole
    content: str = ""
    name: Optional[str] = None
    tool_call_id: Optional[str] = None
    tool_calls: Optional[list[ToolCall]] = None
    #: Opaque provider reasoning blocks of an assistant message (Bedrock
    #: ``reasoningContent``), replayed unchanged before its tool calls: a model
    #: that thought before calling a tool expects to see that thought again.
    #: Other providers ignore it.
    reasoning: Optional[list[dict]] = None


class ToolSpec(BaseModel):
    """A tool offered to the model. ``parameters`` is a JSON Schema object."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    parameters: dict = Field(default_factory=lambda: {"type": "object", "properties": {}})


class LLMRequest(BaseModel):
    """What a caller asks for. ``role`` is a *role*, never a model name.

    The concrete provider and model come from the catalogue (role + usage
    tier), see ``gateway/llm/catalog.py``.
    """

    role: str
    messages: list[LLMMessage]
    tools: list[ToolSpec] = Field(default_factory=list)
    # "auto" when tools are given and nothing else is asked. "none" / "required"
    # or a tool name force the provider's behaviour.
    tool_choice: Optional[str] = None
    response_format: ResponseFormat = "text"
    json_schema: Optional[dict] = None
    temperature: Optional[float] = None
    max_output_tokens: Optional[int] = None
    # Stable identifier of the prompt prefix, for providers with prompt caching.
    cache_hint: Optional[str] = None
    guild_id: Optional[int] = None
    user_id: Optional[int] = None
    correlation_id: Optional[str] = None
    feature: Optional[str] = None
    # Force a usage tier (staff tools, evaluation). Skips the budget lookup.
    tier_override: Optional[int] = None

    @field_validator("role")
    @classmethod
    def _role_not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("role must be a non-empty role name")
        return v

    @field_validator("max_output_tokens")
    @classmethod
    def _positive_tokens(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and v <= 0:
            raise ValueError("max_output_tokens must be positive")
        return v


class Usage(BaseModel):
    model_config = ConfigDict(frozen=True)

    input_tokens: int = 0          # all prompt tokens, cached ones included
    output_tokens: int = 0
    cached_input_tokens: int = 0   # part of input_tokens served by the prompt cache

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class LLMResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    finish_reason: FinishReason = "stop"
    provider: str = ""
    model: str = ""
    cost_micros: int = 0
    latency_ms: int = 0
    tier: int = 1
    catalog_version: str = ""
    # True when the call went to the catalogue's fallback provider.
    fallback_used: bool = False
    #: Opaque reasoning blocks of this answer, to replay with its tool calls.
    reasoning: list[dict] = Field(default_factory=list)


class ModerationVerdict(BaseModel):
    model_config = ConfigDict(frozen=True)

    flagged: bool
    categories: dict[str, float] = Field(default_factory=dict)
    provider: str = ""
    model: str = ""


class ProviderReply(BaseModel):
    """What an adapter hands back for ``llm_complete``: the neutral part only.

    Cost, tier, latency and catalogue version are added by the client, which
    knows the catalogue; adapters only translate the provider's answer.
    """

    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    finish_reason: FinishReason = "stop"
    model: str = ""
    #: Opaque reasoning blocks (see ``LLMMessage.reasoning``); never shown.
    reasoning: list[dict] = Field(default_factory=list)


class LLMCallRecord(BaseModel):
    """One finished LLM call, handed to the optional telemetry hook (P1-09).

    Metadata only — never message content, never a key.
    """

    model_config = ConfigDict(frozen=True)

    operation: Literal["complete", "moderate"]
    role: str
    feature: Optional[str] = None
    provider: str = ""
    model: str = ""
    tier: int = 1
    catalog_version: str = ""
    guild_id: Optional[int] = None
    user_id: Optional[int] = None
    correlation_id: str = ""
    usage: Usage = Field(default_factory=Usage)
    cost_micros: int = 0
    latency_ms: int = 0
    finish_reason: Optional[str] = None
    success: bool = True
    error_type: Optional[str] = None
    fallback_used: bool = False
