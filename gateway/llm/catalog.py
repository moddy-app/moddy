"""LLM catalogue: (role, usage tier) -> provider, model, prices, capabilities.

Pure parsing / validation / lookup, plus ``CatalogStore`` which adds the
no-redeploy override from Redis on top of the file shipped in the repo.

- Source of truth: ``gateway/llm/catalog.json`` (versioned with the code).
  Its version is a fingerprint of its content, recorded with every call.
- Override: the Redis key ``gateway:llm:catalog`` may hold a full catalogue
  (same JSON format). It is validated like the file; an invalid override is
  ignored with an error log and the file stays in force.
- Safety roles (``moderation``, ``judge``) must resolve to the same model at
  every tier: the catalogue refuses a config that degrades them (PLAN §5.4).

Prices are written in USD per million tokens in the JSON (human-readable) and
converted once, at load, to integer micro-dollars per million tokens. Every
cost computed from them is an integer number of micro-dollars.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Mapping, Optional

from .types import MICROS_PER_USD, Usage

logger = logging.getLogger("moddy.gateway.llm.catalog")

CATALOG_PATH = Path(__file__).with_name("catalog.json")
REDIS_OVERRIDE_KEY = "gateway:llm:catalog"
# How often a running bot re-reads the Redis override (seconds).
OVERRIDE_REFRESH_SECONDS = 60.0

TIERS = (1, 2, 3, 4, 5)
TIER_NAMES = {1: "full", 2: "economy", 3: "sober", 4: "minimum", 5: "pause"}

# Roles a catalogue may define. Adding a role = adding it here (and to the file).
KNOWN_ROLES = frozenset({"gate", "turn", "summary", "moderation", "judge", "memory_extract",
                         "gate_initiative", "joke_adapt"})
# Never degraded by usage tiers (PLAN §5.4): same provider + model at every tier.
SAFETY_ROLES = frozenset({"moderation", "judge"})
# Roles served by the moderation operation instead of a chat completion.
MODERATION_ROLES = frozenset({"moderation"})

_PRICE_FIELDS = ("price_in_per_mtok", "price_out_per_mtok", "price_cached_in_per_mtok")


class CatalogError(ValueError):
    """The catalogue is malformed. Raised at load; never on the call path."""


@dataclass(frozen=True)
class ModelRef:
    provider: str
    model: str


REASONING_MODES = ("default", "adaptive", "off")
REASONING_EFFORTS = ("low", "medium", "high")


@dataclass(frozen=True)
class Reasoning:
    """How much the model may think before answering (optional entry field).

    ``mode``: ``default`` (the provider rules in the adapter decide),
    ``adaptive`` (the model thinks when it needs to, in a separate block that is
    never sent), ``off``. ``effort``: optional depth hint. ``headroom_tokens``:
    added to the output cap, because thinking tokens count against it — without
    it a short cap is eaten by the thought and the answer comes back empty.
    """

    mode: str = "default"
    effort: Optional[str] = None
    headroom_tokens: int = 0

    def payload(self) -> dict:
        return {"mode": self.mode, **({"effort": self.effort} if self.effort else {})}


def _parse_reasoning(raw: Any, where: str) -> Optional[Reasoning]:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise CatalogError(f"{where}: must be an object or null")
    mode = raw.get("mode", "default")
    if mode not in REASONING_MODES:
        raise CatalogError(f"{where}.mode: one of {', '.join(REASONING_MODES)}")
    effort = raw.get("effort")
    if effort is not None and effort not in REASONING_EFFORTS:
        raise CatalogError(f"{where}.effort: one of {', '.join(REASONING_EFFORTS)}")
    headroom = raw.get("headroom_tokens", 0)
    if isinstance(headroom, bool) or not isinstance(headroom, int) or not 0 <= headroom <= 16000:
        raise CatalogError(f"{where}.headroom_tokens: an integer from 0 to 16000")
    return Reasoning(mode=mode, effort=effort, headroom_tokens=headroom)


@dataclass(frozen=True)
class CatalogEntry:
    role: str
    tier: int
    provider: str
    model: str
    # Integer micro-dollars per million tokens.
    price_in_micros: int
    price_out_micros: int
    price_cached_in_micros: int
    context_window: int
    max_output_tokens: int
    supports_tools: bool
    supports_json: bool
    supports_vision: bool
    fallback: Optional[ModelRef]
    unverified: bool
    reasoning: Optional[Reasoning] = None

    @property
    def ref(self) -> ModelRef:
        return ModelRef(self.provider, self.model)

    def with_model(self, ref: ModelRef) -> "CatalogEntry":
        """Same role / tier / prices / limits, served by another model (fallback).

        The fallback keeps the primary's prices: the catalogue format gives one
        price set per entry. Good enough for a degraded mode; documented.
        """
        return CatalogEntry(
            role=self.role, tier=self.tier, provider=ref.provider, model=ref.model,
            price_in_micros=self.price_in_micros, price_out_micros=self.price_out_micros,
            price_cached_in_micros=self.price_cached_in_micros,
            context_window=self.context_window, max_output_tokens=self.max_output_tokens,
            supports_tools=self.supports_tools, supports_json=self.supports_json,
            supports_vision=self.supports_vision, fallback=None, unverified=self.unverified,
            reasoning=self.reasoning,
        )


def _price_micros(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise CatalogError(f"{where}: price must be a number")
    try:
        dec = Decimal(str(value))
    except InvalidOperation as exc:
        raise CatalogError(f"{where}: invalid price {value!r}") from exc
    if dec < 0:
        raise CatalogError(f"{where}: negative price {value!r}")
    return int((dec * MICROS_PER_USD).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _positive_int(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CatalogError(f"{where}: must be a positive integer")
    return value


def _nonempty_str(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{where}: must be a non-empty string")
    return value


def _parse_entry(role: str, tier: int, raw: Any) -> CatalogEntry:
    where = f"roles.{role}[{tier}]"
    if not isinstance(raw, Mapping):
        raise CatalogError(f"{where}: must be an object")
    for name in ("provider", "model", *_PRICE_FIELDS, "context_window", "max_output_tokens"):
        if name not in raw:
            raise CatalogError(f"{where}: missing {name!r}")
    supports = raw.get("supports") or {}
    if not isinstance(supports, Mapping):
        raise CatalogError(f"{where}.supports: must be an object")
    fallback = raw.get("fallback")
    fb_ref: Optional[ModelRef] = None
    if fallback is not None:
        if not isinstance(fallback, Mapping):
            raise CatalogError(f"{where}.fallback: must be an object or null")
        fb_ref = ModelRef(
            _nonempty_str(fallback.get("provider"), f"{where}.fallback.provider"),
            _nonempty_str(fallback.get("model"), f"{where}.fallback.model"),
        )
    return CatalogEntry(
        role=role,
        tier=tier,
        provider=_nonempty_str(raw["provider"], f"{where}.provider"),
        model=_nonempty_str(raw["model"], f"{where}.model"),
        price_in_micros=_price_micros(raw["price_in_per_mtok"], f"{where}.price_in_per_mtok"),
        price_out_micros=_price_micros(raw["price_out_per_mtok"], f"{where}.price_out_per_mtok"),
        price_cached_in_micros=_price_micros(
            raw["price_cached_in_per_mtok"], f"{where}.price_cached_in_per_mtok"
        ),
        context_window=_positive_int(raw["context_window"], f"{where}.context_window"),
        max_output_tokens=_positive_int(raw["max_output_tokens"], f"{where}.max_output_tokens"),
        supports_tools=bool(supports.get("tools", False)),
        supports_json=bool(supports.get("json", False)),
        supports_vision=bool(supports.get("vision", False)),
        fallback=fb_ref,
        unverified=bool(raw.get("unverified", False)),
        reasoning=_parse_reasoning(raw.get("reasoning"), f"{where}.reasoning"),
    )


def fingerprint(raw: Mapping) -> str:
    """Stable short version of a catalogue: hash of its canonical JSON."""
    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


class Catalog:
    """A validated catalogue. Immutable once built."""

    def __init__(self, entries: dict[tuple[str, int], CatalogEntry], version: str, source: str):
        self._entries = entries
        self.version = version
        self.source = source  # "file" | "redis"

    @property
    def roles(self) -> frozenset[str]:
        return frozenset(role for role, _ in self._entries)

    def resolve(self, role: str, tier: int) -> CatalogEntry:
        """Entry for ``role`` at ``tier`` (clamped to 1..5). KeyError if unknown role."""
        tier = min(max(int(tier), TIERS[0]), TIERS[-1])
        try:
            return self._entries[(role, tier)]
        except KeyError:
            raise KeyError(f"role {role!r} is not in the LLM catalogue") from None

    def entries(self) -> list[CatalogEntry]:
        return [self._entries[k] for k in sorted(self._entries)]

    @classmethod
    def from_dict(cls, raw: Any, *, source: str = "file") -> "Catalog":
        if not isinstance(raw, Mapping):
            raise CatalogError("catalogue must be a JSON object")
        if raw.get("schema") != 1:
            raise CatalogError(f"unsupported catalogue schema {raw.get('schema')!r}")
        roles = raw.get("roles")
        if not isinstance(roles, Mapping) or not roles:
            raise CatalogError("catalogue needs a non-empty 'roles' object")

        entries: dict[tuple[str, int], CatalogEntry] = {}
        for role, by_tier in roles.items():
            if role not in KNOWN_ROLES:
                raise CatalogError(f"unknown role {role!r} (known: {sorted(KNOWN_ROLES)})")
            if not isinstance(by_tier, Mapping) or not by_tier:
                raise CatalogError(f"roles.{role}: must map tiers to entries")
            default = by_tier.get("*")
            for key in by_tier:
                if key != "*" and key not in {str(t) for t in TIERS}:
                    raise CatalogError(f"roles.{role}: unknown tier key {key!r}")
            for tier in TIERS:
                raw_entry = by_tier.get(str(tier), default)
                if raw_entry is None:
                    raise CatalogError(f"roles.{role}: tier {tier} missing (and no '*')")
                entries[(role, tier)] = _parse_entry(role, tier, raw_entry)

            if role in SAFETY_ROLES:
                refs = {entries[(role, t)].ref for t in TIERS}
                if len(refs) != 1:
                    raise CatalogError(
                        f"roles.{role}: a safety role must use the same model at every "
                        f"tier (found {sorted(f'{r.provider}:{r.model}' for r in refs)})"
                    )

        missing = KNOWN_ROLES - {r for r, _ in entries}
        if missing:
            raise CatalogError(f"catalogue misses roles {sorted(missing)}")
        return cls(entries, fingerprint(raw), source)


def load_file(path: Path = CATALOG_PATH) -> Catalog:
    """Load and validate the shipped catalogue. Raises CatalogError if invalid."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CatalogError(f"cannot read {path}: {exc}") from exc
    return Catalog.from_dict(raw, source="file")


def estimate_cost(entry: CatalogEntry, usage: Usage) -> int:
    """Exact cost of a call in integer micro-dollars (rounded up).

    ``usage.input_tokens`` includes the cached tokens (OpenAI's convention);
    those are billed at the cached price, the rest at the input price.
    """
    cached = max(0, min(usage.cached_input_tokens, usage.input_tokens))
    uncached = max(0, usage.input_tokens - cached)
    total = (
        uncached * entry.price_in_micros
        + cached * entry.price_cached_in_micros
        + max(0, usage.output_tokens) * entry.price_out_micros
    )
    # Prices are per million tokens: divide, rounding up to the micro-dollar.
    return -(-total // 1_000_000)


class CatalogStore:
    """The catalogue in force: the file, or a valid Redis override.

    ``get()`` never raises and never blocks on Redis for more than one GET
    every ``OVERRIDE_REFRESH_SECONDS``.
    """

    def __init__(self, redis, base: Catalog, *, refresh_seconds: float = OVERRIDE_REFRESH_SECONDS,
                 clock=time.monotonic):
        self._redis = redis
        self._base = base
        self._current = base
        self._refresh = refresh_seconds
        self._clock = clock
        self._checked_at: Optional[float] = None
        self._override_raw: Optional[str] = None

    def set_redis(self, redis) -> None:
        self._redis = redis
        self._checked_at = None

    @property
    def current(self) -> Catalog:
        return self._current

    async def get(self) -> Catalog:
        now = self._clock()
        if self._checked_at is not None and now - self._checked_at < self._refresh:
            return self._current
        self._checked_at = now
        if self._redis is None:
            return self._current
        try:
            raw = await self._redis.get(REDIS_OVERRIDE_KEY)
        except Exception as exc:
            logger.warning("LLM catalogue override unreadable (Redis): %s", exc)
            return self._current
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        if not raw:
            if self._current is not self._base:
                logger.info("LLM catalogue override removed — back to the file (%s)",
                            self._base.version)
            self._current, self._override_raw = self._base, None
            return self._current
        if raw == self._override_raw:
            return self._current
        self._override_raw = raw
        try:
            self._current = Catalog.from_dict(json.loads(raw), source="redis")
            logger.info("LLM catalogue override applied (version %s)", self._current.version)
        except (ValueError, CatalogError) as exc:
            logger.error("Invalid LLM catalogue override in %s ignored: %s",
                         REDIS_OVERRIDE_KEY, exc)
            self._current = self._base
        return self._current
