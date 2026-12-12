"""Hard daily spend limit (gateway/hardlimit.py): it can never be passed.

Every test goes through the real ``GatewayExecutor`` with fake adapters, and
checks the Redis counters: ``spent + reserved <= limit`` at every moment, and
``spent <= limit`` once the calls are settled.
"""

from __future__ import annotations

import asyncio
import random

import pytest

from gateway import errors, hardlimit
from gateway.adapters.base import AdapterResult
from gateway.adapters.bedrock import BedrockAdapter
from gateway.hardlimit import HardLimitError, HardSpendLimit, attempt_bound, parse_limit_usd
from gateway.llm.types import LLMRequest, ProviderReply
from gateway.spec import CallSpec

from tests.gateway.llm.llm_fakes import HardLimitRedis, make_executor

DAY = "20261210"
PRICING = {"in": 3_000_000, "out": 15_000_000, "cached_in": 300_000}   # 3 / 15 / 0.3 $ per Mtok


def spec(max_out: int = 500, text: str = "hello", pricing=PRICING, provider="fake") -> CallSpec:
    req = LLMRequest(role="turn", messages=[{"role": "user", "content": text}])
    return CallSpec(provider=provider, operation="llm_complete", model="m",
                    payload={"request": req.model_dump(mode="json"), "max_output_tokens": max_out},
                    quota=[], call_type="llm_turn", correlation_id="c",
                    metadata={"pricing": dict(pricing)}, timeout=0.05, log_content=False)


class FakeAdapter:
    """Answers with a given usage, or fails / hangs as scripted (one item per attempt)."""

    provider = "fake"

    def __init__(self, script=None, usage=(100, 50, 0), delay=0.0):
        self.script = list(script or [])
        self.usage = usage
        self.delay = delay
        self.calls = 0

    async def execute(self, s):
        self.calls += 1
        step = self.script.pop(0) if self.script else "ok"
        if self.delay:
            await asyncio.sleep(self.delay)
        if step == "hang":
            await asyncio.sleep(10)
        if isinstance(step, Exception):
            raise step
        p, c, cached = self.usage
        return AdapterResult(data=ProviderReply(text="x"), tokens_prompt=p,
                             tokens_completion=c, tokens_total=p + c, tokens_cached=cached)


def limiter(limit_micros, redis=None):
    return HardSpendLimit(redis if redis is not None else HardLimitRedis(), limit_micros,
                          today=lambda: DAY)


def counters(lim):
    kv = lim._redis.kv
    return kv.get(hardlimit.spent_key(DAY), 0), kv.get(hardlimit.reserved_key(DAY), 0)


# --------------------------------------------------------------------- config

@pytest.mark.parametrize("raw,micros", [
    (None, 20_000_000), ("", 20_000_000), ("5", 5_000_000), ("0.25", 250_000),
    ("0", 0), ("-3", 0), ("abc", 0), ("inf", 0), ("nan", 0),
])
def test_parse_limit(raw, micros):
    assert parse_limit_usd(raw) == micros


def test_config_reads_the_variable(monkeypatch):
    from gateway.config import GatewayConfig
    monkeypatch.setenv("LLM_HARD_LIMIT_USD_PER_DAY", "7.5")
    assert GatewayConfig.from_env().llm_hard_limit_micros == 7_500_000


# --------------------------------------------------------------------- bound

def test_bound_covers_bytes_and_max_output():
    s = spec(max_out=1000, text="é" * 300)
    per = attempt_bound(s)
    raw = len(__import__("json").dumps(s.payload["request"], separators=(",", ":")).encode())
    in_tokens = raw + hardlimit.INPUT_MARGIN_TOKENS
    assert per >= in_tokens * 3_000_000 * 2 // 1_000_000 + 1000 * 15_000_000 // 1_000_000


@pytest.mark.parametrize("pricing", [
    {"in": 0, "out": 15_000_000, "cached_in": 0}, {"in": 3_000_000, "out": 0, "cached_in": 0}, {},
])
def test_unpriced_call_is_refused(pricing):
    with pytest.raises(HardLimitError):
        attempt_bound(spec(pricing=pricing))


def test_call_without_output_cap_is_refused():
    s = spec()
    s.payload["max_output_tokens"] = None
    with pytest.raises(HardLimitError):
        attempt_bound(s)


def test_served_cost_never_above_the_bound_for_tokens_within_it():
    s = spec(max_out=800, text="word " * 400)
    per = attempt_bound(s)
    worst_input = len(s.payload["request"]["messages"][0]["content"].encode())
    for cached in (0, worst_input // 2, worst_input):
        assert hardlimit.served_cost(s, (worst_input, 800, cached)) <= per
    s.provider = "bedrock"   # cache writes at 2x
    assert hardlimit.served_cost(s, (worst_input, 800, 0)) <= per


# --------------------------------------------------------------------- refusals

async def test_no_limiter_means_no_paid_call():
    adapter = FakeAdapter()
    with pytest.raises(HardLimitError):
        await make_executor({"fake": adapter}, hard_limit=None).execute(spec())
    assert adapter.calls == 0


@pytest.mark.parametrize("lim", [
    HardSpendLimit(None, 10**9),
    HardSpendLimit(HardLimitRedis(broken=True), 10**9),
    HardSpendLimit(HardLimitRedis(), 0),
])
async def test_fail_closed(lim):
    adapter = FakeAdapter()
    with pytest.raises(HardLimitError):
        await make_executor({"fake": adapter}, hard_limit=lim).execute(spec())
    assert adapter.calls == 0


async def test_refused_once_the_worst_case_does_not_fit():
    s = spec()
    per = attempt_bound(s)
    lim = limiter(per * 2)          # room for exactly two worst cases (no retries)
    adapter = FakeAdapter(usage=(10, 5, 0))
    ex = make_executor({"fake": adapter}, hard_limit=lim)
    for _ in range(20):
        try:
            await ex.execute(spec())
        except HardLimitError:
            break
    spent, reserved = counters(lim)
    assert reserved == 0 and spent <= per * 2
    # Small real costs: many calls pass, but the next worst case must still fit.
    with pytest.raises(HardLimitError):
        for _ in range(10_000):
            await ex.execute(spec())
    spent, _ = counters(lim)
    assert spent + per > per * 2 and spent <= per * 2


async def test_bedrock_refuses_a_call_without_a_reservation():
    adapter = BedrockAdapter("k", "us-east-1")
    with pytest.raises(HardLimitError):
        await adapter.execute(spec(provider="bedrock"))


# --------------------------------------------------------------------- settlement

async def test_success_charges_the_real_cost_and_frees_the_reservation():
    lim = limiter(10**9)
    await make_executor({"fake": FakeAdapter(usage=(1000, 200, 400))}, hard_limit=lim).execute(spec())
    spent, reserved = counters(lim)
    assert reserved == 0
    assert spent == hardlimit.served_cost(spec(), (1000, 200, 400))


async def test_missing_usage_is_charged_at_the_worst_case():
    lim = limiter(10**9)
    await make_executor({"fake": FakeAdapter(usage=(0, 0, 0))}, hard_limit=lim).execute(spec())
    assert counters(lim) == (attempt_bound(spec()), 0)


async def test_timeout_is_charged_at_the_worst_case():
    lim = limiter(10**9)
    with pytest.raises(errors.GatewayTimeoutError):
        await make_executor({"fake": FakeAdapter(script=["hang"])}, hard_limit=lim).execute(spec())
    spent, reserved = counters(lim)
    assert reserved == 0 and spent == attempt_bound(spec())


@pytest.mark.parametrize("exc", [errors.ProviderError("fake", 400, "bad"),
                                 errors.RateLimitError("fake")])
async def test_unserved_errors_cost_nothing(exc):
    lim = limiter(10**9)
    with pytest.raises(type(exc)):
        await make_executor({"fake": FakeAdapter(script=[exc])}, hard_limit=lim).execute(spec())
    assert counters(lim) == (0, 0)


async def test_retries_are_reserved_and_charged():
    s = spec()
    per = attempt_bound(s)
    lim = limiter(per * 3)          # max_retries=2 -> 3 attempts must fit
    adapter = FakeAdapter(script=["hang", errors.ProviderError("fake", 500, "x"), "ok"],
                          usage=(10, 5, 0))
    await make_executor({"fake": adapter}, max_retries=2, hard_limit=lim).execute(spec())
    spent, reserved = counters(lim)
    assert reserved == 0
    assert spent == 2 * per + hardlimit.served_cost(s, (10, 5, 0))
    with pytest.raises(HardLimitError):  # 3 worst cases no longer fit
        await make_executor({"fake": FakeAdapter()}, max_retries=2, hard_limit=lim).execute(spec())


async def test_lost_settlement_keeps_the_reservation():
    redis = HardLimitRedis()
    lim = limiter(10**9, redis)
    s = spec()
    res = await lim.reserve(s, 1)
    redis.broken = True
    await lim.settle(res, 0)
    redis.broken = False
    assert counters(lim)[1] == res.amount


async def test_cancelled_caller_is_charged_at_the_worst_case():
    lim = limiter(10**9)
    ex = make_executor({"fake": FakeAdapter(script=["hang"])}, hard_limit=lim)
    s = spec()
    s.timeout = 30
    task = asyncio.create_task(ex.execute(s))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    spent, reserved = counters(lim)
    assert reserved == 0 and spent == attempt_bound(spec())


# --------------------------------------------------------------------- concurrency

class WatchedRedis(HardLimitRedis):
    """Asserts the invariant after every script run."""

    def __init__(self, limit):
        super().__init__()
        self.limit = limit
        self.peak = 0

    async def eval(self, script, numkeys, *args):
        out = await super().eval(script, numkeys, *args)
        total = self.kv.get(args[0], 0) + self.kv.get(args[1], 0)
        self.peak = max(self.peak, total)
        assert total <= self.limit or script == hardlimit.SETTLE_LUA
        return out


async def test_parallel_calls_never_pass_the_limit():
    rng = random.Random(7)
    s = spec(max_out=300)
    per = attempt_bound(s)
    limit = per * 10
    redis = WatchedRedis(limit)
    lim = limiter(limit, redis)
    outcomes = []

    async def one():
        script = [rng.choice(["ok", "ok", "ok", "hang", errors.ProviderError("fake", 503, "")])]
        adapter = FakeAdapter(script=script, usage=(rng.randint(1, 50), rng.randint(1, 300), 0),
                              delay=rng.random() / 100)
        try:
            await make_executor({"fake": adapter}, hard_limit=lim).execute(spec(max_out=300))
            outcomes.append("ok")
        except HardLimitError:
            outcomes.append("refused")
        except errors.GatewayError:
            outcomes.append("failed")

    await asyncio.gather(*(one() for _ in range(200)))
    spent, reserved = counters(lim)
    assert reserved == 0
    assert spent <= limit
    assert redis.peak <= limit
    assert "refused" in outcomes and "ok" in outcomes
