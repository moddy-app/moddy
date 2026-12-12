"""Neutral guardrail types (PLAN §8.9). Pure: no I/O, no provider names inside.

``GuardRequest``: the text, its **kind** (``user_input`` = a member's message
that passed the gate, ``third_party`` = nickname / quoted message / search
result / server skill / trigger note, ``output`` = the shade's answer before
sending, ``memory_write`` = a note before storing) and the language.

``GuardVerdict``: ``attack`` (``none`` / ``suspected`` / ``likely``), content
categories (0-1), sensitive data found (type + span), a score per detector,
the providers asked, the latency, and two failure flags: ``unavailable``
(a configured detector failed: the caller goes **restricted**, never less
careful) and ``configured`` (False = no detector for this kind: nothing ran).
"""

from __future__ import annotations

from typing import Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field

Kind = Literal["user_input", "third_party", "output", "memory_write"]
Attack = Literal["none", "suspected", "likely"]
KINDS: Tuple[str, ...] = ("user_input", "third_party", "output", "memory_write")
ATTACK_ORDER = {"none": 0, "suspected": 1, "likely": 2}

#: Longest text sent to a detector (characters). Longer texts are cut (the
#: head is where an attack sits; a shade's answer is bounded anyway).
MAX_TEXT = 4000


class GuardRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(max_length=MAX_TEXT)
    kind: Kind
    language: Optional[str] = Field(None, max_length=8)
    guild_id: Optional[int] = None
    user_id: Optional[int] = None
    correlation_id: Optional[str] = Field(None, max_length=64)


class Sensitive(BaseModel):
    model_config = ConfigDict(frozen=True)

    type: str
    start: int = -1          # -1 = position unknown (the provider gave the match only)
    end: int = -1


class DetectorResult(BaseModel):
    """What one adapter says, already in our terms."""

    model_config = ConfigDict(frozen=True)

    provider: str
    attack_score: Optional[float] = None       # 0-1, None = this detector has no attack check
    categories: Dict[str, float] = Field(default_factory=dict)
    sensitive: List[Sensitive] = Field(default_factory=list)
    latency_ms: int = 0


class GuardVerdict(BaseModel):
    model_config = ConfigDict(frozen=True)

    attack: Attack = "none"
    categories: Dict[str, float] = Field(default_factory=dict)
    sensitive: List[Sensitive] = Field(default_factory=list)
    scores: Dict[str, float] = Field(default_factory=dict)    # provider → attack score
    providers: List[str] = Field(default_factory=list)
    latency_ms: int = 0
    configured: bool = True
    unavailable: bool = False
    cached: bool = False
    #: Providers that failed (names only, never the text).
    failed: List[str] = Field(default_factory=list)

    @property
    def flagged(self) -> bool:
        return self.attack != "none" or bool(self.categories)

    def summary(self) -> dict:
        """Short dict for ``shade_turns.verdicts`` / logs: never the text."""
        out = {"attack": self.attack, "providers": list(self.providers)}
        if self.categories:
            out["categories"] = dict(sorted(self.categories.items(),
                                            key=lambda kv: -kv[1])[:3])
        if self.sensitive:
            out["sensitive"] = sorted({s.type for s in self.sensitive})[:5]
        if self.unavailable:
            out["unavailable"] = True
        if not self.configured:
            out["configured"] = False
        if self.cached:
            out["cached"] = True
        return out


NOT_CONFIGURED = GuardVerdict(configured=False)
