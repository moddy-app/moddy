"""The hard monthly cap on Amazon Bedrock: nothing leaves without its cost reserved."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from gateway.adapters.bedrock import BedrockAdapter
from gateway.budget import MonthlyBudget
from gateway.clients.ai import BEDROCK_SMALL_MODEL
from gateway.config import GatewayConfig
from gateway.errors import BudgetExceededError, ConfigurationError, ProviderError
from gateway.resilience import CircuitBreaker, retry_with_backoff
from gateway.spec import CallSpec


class Pool:
    """The two statements of gateway/budget.py on a dict."""

    def __init__(self, down=False):
        self.usd, self.down = {}, down

    async def fetchval(self, _sql, scope, month, cost, limit):
        if self.down:
            raise OSError("database down")
        total = self.usd.get((scope, month), 0) + cost
        if total > limit:
            return None
        self.usd[(scope, month)] = total
        return total

    async def execute(self, _sql, scope, month, delta):
        self.usd[(scope, month)] = max(0, self.usd[(scope, month)] + delta)

    @property
    def spent(self):
        return sum(self.usd.values())


class Session:
    def __init__(self, status=200, usage=True, error=None):
        self.status, self.error, self.calls = status, error, 0
        self.data = {"output": {"message": {"content": [{"text": "ok"}]}}}
        if usage:
            self.data["usage"] = {"inputTokens": 1000, "outputTokens": 100}

    def post(self, *_a, **_k):
        self.calls += 1
        return self

    async def __aenter__(self):
        if self.error:
            raise self.error
        return SimpleNamespace(status=self.status, json=self.json, text=self.text)

    async def __aexit__(self, *_):
        return False

    async def json(self):
        return self.data

    async def text(self):
        return "no"


def _adapter(session, pool, limit=8.5):
    adapter = BedrockAdapter("key", budget=MonthlyBudget(pool, "moddy", limit))
    adapter._session = session
    return adapter


def _spec(model=BEDROCK_SMALL_MODEL, text="hello"):
    return CallSpec("bedrock", "chat", model, {"messages": [
        {"role": "system", "content": "s"}, {"role": "user", "content": text}],
        "max_tokens": 100}, [], "t", "c")


async def test_the_real_cost_replaces_the_reservation():
    pool = Pool()
    await _adapter(Session(), pool).execute(_spec())
    assert pool.spent == pytest.approx(1000 * 0.10e-6 + 100 * 0.50e-6)


async def test_nothing_is_sent_past_the_cap():
    pool, session = Pool(), Session()
    adapter = _adapter(session, pool, limit=0.0003)
    results = await asyncio.gather(*(adapter.execute(_spec()) for _ in range(20)),
                                   return_exceptions=True)
    assert any(isinstance(r, BudgetExceededError) for r in results)
    assert session.calls < 20 and pool.spent <= 0.0003


async def test_an_unreadable_database_refuses_the_call():
    session = Session()
    for pool in (Pool(down=True), None):
        with pytest.raises(BudgetExceededError):
            await _adapter(session, pool).execute(_spec())
    assert session.calls == 0


async def test_only_what_is_surely_free_is_given_back():
    pool = Pool()
    with pytest.raises(ProviderError):
        await _adapter(Session(status=400), pool).execute(_spec())
    assert pool.spent == 0
    for session in (Session(status=500), Session(status=408), Session(error=TimeoutError())):
        before = pool.spent
        with pytest.raises((ProviderError, TimeoutError)):
            await _adapter(session, pool).execute(_spec())
        assert pool.spent > before


async def test_an_unknown_price_or_a_huge_prompt_is_refused():
    session = Session()
    for spec in (_spec(model="other"), _spec(text="é" * 60_000)):
        with pytest.raises(ConfigurationError):
            await _adapter(session, Pool()).execute(spec)
    assert session.calls == 0


async def test_an_empty_budget_is_neither_retried_nor_a_failure_of_the_provider():
    breaker, calls = CircuitBreaker(failure_threshold=1), []

    async def call():
        calls.append(1)
        raise BudgetExceededError("moddy", 8.5)
    with pytest.raises(BudgetExceededError):
        await retry_with_backoff(call, max_retries=3, base_delay=0, provider="bedrock",
                                 operation="chat", circuit_breaker=breaker, timeout=1)
    breaker.check("bedrock", "chat")
    assert len(calls) == 1


def test_the_cap_can_be_changed(monkeypatch):
    monkeypatch.delenv("BEDROCK_MONTHLY_USD", raising=False)
    assert GatewayConfig.from_env().bedrock_monthly_usd == 8.5
    monkeypatch.setenv("BEDROCK_MONTHLY_USD", "3")
    assert GatewayConfig.from_env().bedrock_monthly_usd == 3
