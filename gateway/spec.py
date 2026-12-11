from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class QuotaScope(str, Enum):
    GLOBAL = "global"
    GUILD = "guild"
    USER = "user"
    CUSTOM = "custom"


@dataclass(frozen=True)
class QuotaTarget:
    scope: QuotaScope
    key: str    # guild_id / user_id / "" for global / arbitrary for custom
    type: str   # call_type class: "ban_reason", "translation", …

    @classmethod
    def global_(cls, type: str) -> "QuotaTarget":
        return cls(scope=QuotaScope.GLOBAL, key="", type=type)

    @classmethod
    def guild(cls, key: int | str, type: str) -> "QuotaTarget":
        return cls(scope=QuotaScope.GUILD, key=str(key), type=type)

    @classmethod
    def user(cls, key: int | str, type: str) -> "QuotaTarget":
        return cls(scope=QuotaScope.USER, key=str(key), type=type)

    @classmethod
    def custom(cls, key: str, type: str) -> "QuotaTarget":
        return cls(scope=QuotaScope.CUSTOM, key=key, type=type)


QuotaPlan = list[QuotaTarget]


@dataclass
class CallSpec:
    provider: str           # "openai" | "deepl" | "groq"
    operation: str          # "embed" | "chat" | "translate" | "transcribe"
    model: Optional[str]    # "text-embedding-3-small" | "gpt-5.6-luna" | None
    payload: dict
    quota: QuotaPlan        # [] = not quota-gated
    call_type: str          # "ban_reason" | "translation" | …
    correlation_id: str
    metadata: dict = field(default_factory=dict)

    # Provider-account rate limiting (gateway/ratelimit.py). Cost of this call
    # per unit, e.g. {"requests": 1, "audio_seconds": 12.5}. Empty = not rate
    # limited. Estimates are fine: the adapter can report the real cost and the
    # executor reconciles the reservation afterwards.
    rate_cost: dict = field(default_factory=dict)

    # Binary body (audio file, …). Deliberately kept OUT of `payload` because
    # `payload` is forwarded verbatim to the staff webhook log as JSON.
    binary: Optional[bytes] = None

    # Per-call timeout (seconds). None = the operation's default from
    # GatewayConfig. The LLM layer sets it per role (the gate must answer fast).
    timeout: Optional[float] = None

    # False = the staff webhook gets no prompt / response attachment. The LLM
    # layer always sets False: conversation content never goes to that channel.
    log_content: bool = True

    # A server's own API key (Shades P2-18) for this one call. Never in
    # ``payload`` / ``metadata`` (both reach logs); hidden from repr. When set,
    # the call is on the server's account: no Moddy hard limit, and a circuit
    # breaker of its own (a bad server key never opens Moddy's).
    secret: Optional[str] = field(default=None, repr=False)
