"""Test doubles for the neutral LLM layer: Redis, HTTP session, executor parts.

No network, no real Redis. Shared by every test in tests/gateway/llm/ and by
any future provider adapter's contract test.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Optional

FIXTURES = Path(__file__).with_name("fixtures")


def load_case(name: str) -> dict:
    return json.loads((FIXTURES / "cases" / f"{name}.json").read_text(encoding="utf-8"))


def load_reply(provider_dir: str, name: str) -> dict:
    return json.loads((FIXTURES / provider_dir / f"{name}.json").read_text(encoding="utf-8"))


def case_names() -> list[str]:
    return sorted(p.stem for p in (FIXTURES / "cases").glob("*.json"))


# --------------------------------------------------------------------- Redis

class FakeRedis:
    """GET / MGET / SET ex / pipelined INCRBY + EXPIRE. Values kept as strings."""

    def __init__(self, broken: bool = False):
        self.kv: dict[str, str] = {}
        self.ttl: dict[str, int] = {}
        self.broken = broken
        self.gets = 0

    def _check(self):
        if self.broken:
            raise ConnectionError("redis down")

    async def get(self, key):
        self._check()
        self.gets += 1
        return self.kv.get(key)

    async def mget(self, keys):
        self._check()
        return [self.kv.get(k) for k in keys]

    async def set(self, key, value, ex=None):
        self._check()
        self.kv[key] = str(value)
        if ex:
            self.ttl[key] = ex
        return True

    def pipeline(self):
        return _FakePipeline(self)


class _FakePipeline:
    def __init__(self, redis: FakeRedis):
        self._redis = redis
        self._ops: list = []

    def incrby(self, key, amount):
        self._ops.append(("incrby", key, amount))
        return self

    def expire(self, key, ttl):
        self._ops.append(("expire", key, ttl))
        return self

    async def execute(self):
        self._redis._check()
        out = []
        for op, key, value in self._ops:
            if op == "incrby":
                new = int(self._redis.kv.get(key, 0)) + int(value)
                self._redis.kv[key] = str(new)
                out.append(new)
            else:
                self._redis.ttl[key] = value
                out.append(True)
        return out


# ---------------------------------------------------------------------- HTTP

class _FakeResponse:
    def __init__(self, status: int, text: str, headers: dict):
        self.status = status
        self._text = text
        self.headers = headers

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    """Replays one recorded provider reply per POST and records the request."""

    closed = False

    def __init__(self, reply: dict):
        self.reply = reply
        self.requests: list[tuple[str, Any]] = []

    def post(self, url, json=None, **_kw):
        self.requests.append((url, json))
        reply = self.reply
        if reply.get("timeout"):
            return _SlowContext()
        if "raw_body" in reply:
            text = reply["raw_body"]
        else:
            import json as _json
            text = _json.dumps(reply.get("body", {}))
        return _FakeResponse(reply.get("status", 200), text, reply.get("headers", {}))

    async def close(self):
        self.closed = True


class _SlowContext:
    async def __aenter__(self):
        await asyncio.sleep(10)

    async def __aexit__(self, *exc):
        return False


# ------------------------------------------------------------ executor parts

class NoQuota:
    def __init__(self):
        self.consumed: list = []

    async def check_all(self, plan):
        pass

    async def consume_all(self, plan):
        self.consumed.extend(plan)


class RecordingLog:
    def __init__(self):
        self.calls: list[dict] = []

    async def record(self, spec, **kwargs):
        self.calls.append({"spec": spec, **kwargs})


def subset_match(expected: Any, actual: Any) -> bool:
    """True when every key of ``expected`` is in ``actual`` with the same value."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            k in actual and subset_match(v, actual[k]) for k, v in expected.items()
        )
    return expected == actual


class HardLimitRedis:
    """In-memory Redis for gateway/hardlimit.py: runs its two Lua scripts in Python."""

    def __init__(self, broken: bool = False):
        self.kv: dict[str, int] = {}
        self.broken = broken
        self.evals = 0

    async def eval(self, script, numkeys, *args):
        from gateway import hardlimit
        if self.broken:
            raise ConnectionError("redis down")
        self.evals += 1
        spent_k, reserved_k = args[0], args[1]
        if script == hardlimit.RESERVE_LUA:
            amount, limit = int(args[2]), int(args[3])
            spent, reserved = self.kv.get(spent_k, 0), self.kv.get(reserved_k, 0)
            if amount <= 0 or limit <= 0 or spent + reserved + amount > limit:
                return 0
            self.kv[reserved_k] = reserved + amount
            return 1
        if script == hardlimit.SETTLE_LUA:
            amount, cost = int(args[2]), int(args[3])
            self.kv[reserved_k] = max(0, self.kv.get(reserved_k, 0) - amount)
            self.kv[spent_k] = self.kv.get(spent_k, 0) + cost
            return 1
        raise AssertionError("unknown script")

    async def mget(self, keys):
        if self.broken:
            raise ConnectionError("redis down")
        return [self.kv.get(k) for k in keys]


def make_hard_limit(limit_micros: int = 10**12, redis=None):
    from gateway.hardlimit import HardSpendLimit
    return HardSpendLimit(redis if redis is not None else HardLimitRedis(), limit_micros,
                          today=lambda: "20261210")


_DEFAULT = object()


def make_executor(adapters: dict, *, max_retries: int = 0, log: Optional[RecordingLog] = None,
                  cb=None, hard_limit=_DEFAULT):
    from gateway.config import GatewayConfig
    from gateway.executor import GatewayExecutor
    from gateway.resilience import CircuitBreaker

    config = GatewayConfig(max_retries=max_retries, retry_base_delay=0.0)
    return GatewayExecutor(
        adapters=adapters,
        quota=NoQuota(),
        circuit_breaker=cb or CircuitBreaker(failure_threshold=5, cooldown=60),
        gw_logger=log or RecordingLog(),
        config=config,
        ratelimiter=None,
        hard_limit=make_hard_limit() if hard_limit is _DEFAULT else hard_limit,
    )
