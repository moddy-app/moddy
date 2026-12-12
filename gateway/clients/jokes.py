"""Joke sources: ``gw.jokes`` (Blagues API, JokeAPI) — Shades P2-14.

``await gw.jokes.random("jokeapi", {...})`` → ``{"jokes": [...]}``. Both are
optional: Blagues API only exists with ``BLAGUES_API_TOKEN``, JokeAPI needs
no key. The service (``services/jokes_service.py``) caches what they return:
they are called rarely.
"""

from __future__ import annotations

import uuid
from typing import Optional

from ..executor import GatewayExecutor
from ..ratelimit import UNIT_REQUESTS
from ..spec import CallSpec, QuotaPlan

TIMEOUT_S = 10.0


class JokesClient:
    def __init__(self, executor: GatewayExecutor):
        self._executor = executor

    def available(self, provider: str) -> bool:
        return provider in getattr(self._executor, "_adapters", {})

    async def random(self, provider: str, payload: dict, *, quota: Optional[QuotaPlan] = None,
                     call_type: str = "shades_jokes", correlation_id: Optional[str] = None,
                     metadata: Optional[dict] = None) -> dict:
        spec = CallSpec(provider=provider, operation="random", model="random",
                        payload=dict(payload), quota=quota or [], call_type=call_type,
                        correlation_id=correlation_id or str(uuid.uuid4()),
                        metadata=metadata or {}, rate_cost={UNIT_REQUESTS: 1},
                        timeout=TIMEOUT_S)
        return await self._executor.execute(spec) or {"jokes": []}
