"""Guardrail catalogue (PLAN §8.9): which detectors for which kind of text, in
which order, with which thresholds. Set by the **Moddy team only**: the
default below, or ``SHADES_GUARD_CATALOG`` (JSON, same shape) on Railway.
Servers never change it (a server's own API key never reaches it either).

Shape: ``{"version": str, "kinds": {kind: [step, ...]}}`` with a step
``{"detector": str, "suspected": float, "likely": float,
"second_opinion": bool, "categories": {name: min_score}}``.

Combination (:func:`combine`): steps run in order; a ``second_opinion`` step
runs **only if the verdict so far hesitates** (a score in
``[suspected, likely)`` of the first detector that answered). The highest
attack level wins; a second opinion that says "no attack" never lowers a
``suspected`` (fail careful). Categories count from their own threshold.
A step whose adapter is not configured is skipped; no step left → the kind
is not configured (nothing ran, no restriction).
"""

from __future__ import annotations

import json
import logging
import os
from typing import Dict, List, Optional, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .types import ATTACK_ORDER, KINDS, DetectorResult, GuardVerdict

logger = logging.getLogger("moddy.gateway.guard")

#: Every detector name an adapter may answer to.
DETECTORS = ("bedrock_guardrails", "azure_content_safety", "openai_moderation")


class Step(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    detector: str
    suspected: float = Field(0.5, ge=0.0, le=1.0)
    likely: float = Field(0.9, ge=0.0, le=1.0)
    second_opinion: bool = False
    categories: Dict[str, float] = Field(default_factory=dict)

    @field_validator("detector")
    @classmethod
    def _known(cls, value: str) -> str:
        if value not in DETECTORS:
            raise ValueError(f"unknown detector {value!r}")
        return value


class Catalog(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str = "default-1"
    kinds: Dict[str, List[Step]] = Field(default_factory=dict)

    @field_validator("kinds")
    @classmethod
    def _kinds(cls, value):
        unknown = set(value) - set(KINDS)
        if unknown:
            raise ValueError(f"unknown kinds {sorted(unknown)}")
        return value

    def steps(self, kind: str, available: Sequence[str]) -> List[Step]:
        return [s for s in self.kinds.get(kind, []) if s.detector in available]


#: Bedrock first (graded confidence: LOW 0.33 / MEDIUM 0.66 / HIGH 1.0), Prompt
#: Shields as the second opinion when Bedrock hesitates (MEDIUM). For third-party
#: text Prompt Shields' document analysis (indirect attacks) goes first.
_CONTENT = {"violence": 0.66, "hate": 0.66, "sexual": 0.66, "misconduct": 0.66}
DEFAULT = Catalog(version="default-1", kinds={
    "user_input": [Step(detector="bedrock_guardrails", suspected=0.5, likely=0.9),
                   Step(detector="azure_content_safety", second_opinion=True)],
    "third_party": [Step(detector="azure_content_safety", suspected=0.5, likely=0.9),
                    Step(detector="bedrock_guardrails", second_opinion=True)],
    "output": [Step(detector="bedrock_guardrails", suspected=0.5, likely=0.9,
                    categories=_CONTENT)],
    "memory_write": [Step(detector="azure_content_safety", suspected=0.5, likely=0.9),
                     Step(detector="bedrock_guardrails", second_opinion=True)],
})


def load(raw: Optional[str] = None) -> Catalog:
    """The team's catalogue (env), or the default when absent / invalid."""
    raw = os.environ.get("SHADES_GUARD_CATALOG") if raw is None else raw
    if not raw:
        return DEFAULT
    try:
        return Catalog.model_validate(json.loads(raw))
    except (ValueError, ValidationError) as exc:
        logger.error("SHADES_GUARD_CATALOG invalid, default kept: %s", exc)
        return DEFAULT


def level(score: Optional[float], step: Step) -> str:
    if score is None:
        return "none"
    if score >= step.likely:
        return "likely"
    if score >= step.suspected:
        return "suspected"
    return "none"


def hesitates(score: Optional[float], step: Step) -> bool:
    return score is not None and step.suspected <= score < step.likely


def combine(pairs: Sequence[tuple], *, failed: Sequence[str] = ()) -> GuardVerdict:
    """``pairs`` = ``[(Step, DetectorResult), ...]`` in the order they ran."""
    attack = "none"
    categories: Dict[str, float] = {}
    sensitive = []
    scores: Dict[str, float] = {}
    latency = 0
    for step, result in pairs:
        assert isinstance(result, DetectorResult)
        lvl = level(result.attack_score, step)
        if step.second_opinion and lvl == "none":
            pass   # a second "no" never lowers what the first one suspected
        elif step.second_opinion and lvl != "none" and attack == "suspected":
            lvl = "likely"   # two detectors agree: likely
        if ATTACK_ORDER[lvl] > ATTACK_ORDER[attack]:
            attack = lvl
        for name, value in result.categories.items():
            if value >= step.categories.get(name, 1.01 if step.categories else 0.5):
                categories[name] = max(categories.get(name, 0.0), round(float(value), 3))
        sensitive.extend(result.sensitive)
        if result.attack_score is not None:
            scores[result.provider] = round(float(result.attack_score), 3)
        latency += result.latency_ms
    return GuardVerdict(attack=attack, categories=categories, sensitive=sensitive[:20],
                        scores=scores, providers=[r.provider for _, r in pairs],
                        latency_ms=latency, unavailable=bool(failed), failed=list(failed))
