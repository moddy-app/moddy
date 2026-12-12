"""``bot.gateway.guard`` — the neutral guardrail client (Shades P2-16, PLAN §8.9).

``await gw.guard.check(GuardRequest(...)) -> GuardVerdict``. Never raises.

- Steps from :mod:`gateway.guard.catalog` whose adapter is configured; none →
  ``configured=False`` (nothing ran: the caller changes nothing).
- Every step is a gateway call (``operation="guard_check"``: rate limits,
  circuit breaker, logging; ``log_content=False``: the text never reaches the
  staff webhook). No quota target: **never degraded by tiers**, always on
  Moddy's own account (never a server's key).
- ``openai_moderation`` is the existing moderation role (``llm.moderate``),
  categories only.
- Cache by fingerprint (sha256 of kind + text) in Redis, 6 h: the same
  copy-pasted jailbreak from 50 accounts is analysed once. A failed verdict
  is never cached. Redis down → no cache, the check still runs.
- A configured step that fails (timeout, 5xx, breaker open) → the verdict is
  ``unavailable=True`` with what the others said: the shade goes restricted.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from typing import Optional

from ..guard import catalog as catalog_mod
from ..guard.types import MAX_TEXT, NOT_CONFIGURED, DetectorResult, GuardRequest, GuardVerdict
from ..ratelimit import UNIT_REQUESTS
from ..spec import CallSpec

logger = logging.getLogger("moddy.gateway.guard")

OPERATION = "guard_check"
TIMEOUT_S = 4.0
CACHE_TTL_S = 6 * 3600
CACHE_PREFIX = "guard:cache:"


def fingerprint(kind: str, text: str) -> str:
    return hashlib.sha256(f"{kind}\x00{text}".encode("utf-8", "replace")).hexdigest()[:40]


class GuardClient:
    def __init__(self, executor, *, redis=None, llm=None,
                 catalog: Optional[catalog_mod.Catalog] = None):
        self._executor = executor
        self._redis = redis
        self._llm = llm
        self.catalog = catalog or catalog_mod.load()

    def _available(self) -> list:
        names = list(getattr(self._executor, "_adapters", {}) or {})
        if self._llm is not None:
            names.append("openai_moderation")
        return names

    def configured(self, kind: str) -> bool:
        return bool(self.catalog.steps(kind, self._available()))

    async def _cached(self, key: str) -> Optional[GuardVerdict]:
        if self._redis is None:
            return None
        try:
            raw = await self._redis.get(key)
        except Exception:  # noqa: BLE001
            return None
        if not raw:
            return None
        try:
            return GuardVerdict.model_validate_json(raw).model_copy(update={"cached": True})
        except Exception:  # noqa: BLE001
            return None

    async def _store(self, key: str, verdict: GuardVerdict) -> None:
        if self._redis is None or verdict.unavailable:
            return
        try:
            await self._redis.set(key, verdict.model_dump_json(), ex=CACHE_TTL_S)
        except Exception:  # noqa: BLE001
            pass

    async def _run(self, step, request: GuardRequest) -> DetectorResult:
        start = time.monotonic()
        if step.detector == "openai_moderation":
            verdict = await self._llm.moderate(request.text, guild_id=request.guild_id,
                                               user_id=request.user_id,
                                               correlation_id=request.correlation_id,
                                               feature="shades.guard")
            return DetectorResult(provider="openai_moderation", attack_score=None,
                                  categories=dict(getattr(verdict, "categories", {}) or {}),
                                  latency_ms=int((time.monotonic() - start) * 1000))
        spec = CallSpec(provider=step.detector, operation=OPERATION, model=step.detector,
                        payload={"text": request.text, "kind": request.kind,
                                 "language": request.language},
                        quota=[], call_type="shades_guard",
                        correlation_id=request.correlation_id or str(uuid.uuid4()),
                        metadata={"kind": request.kind}, rate_cost={UNIT_REQUESTS: 1},
                        timeout=TIMEOUT_S, log_content=False)
        data = await self._executor.execute(spec)
        return DetectorResult.model_validate(data)

    async def check(self, request: GuardRequest) -> GuardVerdict:
        try:
            steps = self.catalog.steps(request.kind, self._available())
        except Exception:  # noqa: BLE001
            steps = []
        if not steps:
            return NOT_CONFIGURED
        key = CACHE_PREFIX + fingerprint(request.kind, request.text[:MAX_TEXT])
        cached = await self._cached(key)
        if cached is not None:
            return cached
        pairs, failed = [], []
        for step in steps:
            if step.second_opinion and not self._hesitating(pairs):
                continue
            try:
                pairs.append((step, await self._run(step, request)))
            except Exception as exc:  # noqa: BLE001 - one detector down: restricted
                logger.info("guard detector %s failed: %s", step.detector, type(exc).__name__)
                failed.append(step.detector)
        verdict = catalog_mod.combine(pairs, failed=failed)
        await self._store(key, verdict)
        return verdict

    @staticmethod
    def _hesitating(pairs) -> bool:
        """A second opinion runs only when the first detector that answered hesitates."""
        for step, result in pairs:
            if result.attack_score is not None:
                return catalog_mod.hesitates(result.attack_score, step)
        return False
