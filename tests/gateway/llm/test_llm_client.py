"""bot.gateway.llm: tier applied, catalogue resolution, fallback, budget, telemetry."""

from __future__ import annotations

import json

import pytest

from gateway.adapters.base import AdapterResult
from gateway.clients.llm import LLMClient
from gateway.errors import APIUnavailableError, ConfigurationError, ProviderError
from gateway.llm.catalog import CATALOG_PATH, Catalog, CatalogStore
from gateway.llm.tiers import BudgetTracker, budget_key, global_budget_key
from gateway.llm.types import LLMRequest, ModerationVerdict, ProviderReply, Usage
from gateway.resilience import CircuitBreaker

from tests.gateway.llm.llm_fakes import FakeRedis, RecordingLog, make_executor

DAY = "20261208"


def _entry(provider="primary", model="m-full", **over):
    e = {
        "provider": provider, "model": model,
        "price_in_per_mtok": 1, "price_out_per_mtok": 2, "price_cached_in_per_mtok": 0.5,
        "context_window": 1000, "max_output_tokens": 100,
        "supports": {"tools": True, "json": True}, "fallback": None,
    }
    e.update(over)
    return e


def _catalog(fallback=None, turn_tools=True) -> Catalog:
    raw = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    raw["roles"]["turn"] = {
        "1": _entry(model="m-full", fallback=fallback),
        "2": _entry(model="m-eco", fallback=fallback),
        "3": _entry(model="m-sober", fallback=fallback,
                    supports={"tools": turn_tools, "json": True}),
        "4": _entry(model="m-min", fallback=fallback),
        "5": _entry(model="m-pause", fallback=fallback),
    }
    raw["roles"]["judge"] = {"*": _entry(model="m-judge")}
    raw["roles"]["moderation"] = {"*": _entry(model="m-mod", price_in_per_mtok=0,
                                              price_out_per_mtok=0, price_cached_in_per_mtok=0)}
    return Catalog.from_dict(raw)


class StubAdapter:
    def __init__(self, provider, reply=None, error=None):
        self.provider = provider
        self.reply = reply or ProviderReply(
            text="hello", usage=Usage(input_tokens=1000, output_tokens=500, cached_input_tokens=200))
        self.error = error
        self.specs = []

    async def execute(self, spec):
        self.specs.append(spec)
        if self.error:
            raise self.error
        if spec.operation == "llm_moderate":
            return AdapterResult(data=ModerationVerdict(flagged=False, provider=self.provider,
                                                        model=spec.model))
        u = self.reply.usage
        return AdapterResult(data=self.reply, tokens_prompt=u.input_tokens,
                             tokens_completion=u.output_tokens, tokens_total=u.total_tokens,
                             tokens_cached=u.cached_input_tokens)


def _client(adapters, *, redis=None, catalog=None, cb=None, log=None, budget=1_000_000, **kw):
    redis = redis if redis is not None else FakeRedis()
    executor = make_executor(adapters, cb=cb, log=log)
    tracker = BudgetTracker(redis, free_budget_micros=budget, premium_budget_micros=budget * 10,
                            global_budget_micros=0, today=lambda: DAY)
    client = LLMClient(executor, CatalogStore(None, catalog or _catalog()), tracker,
                       has_provider=lambda p: p in adapters,
                       timeouts={"turn": 45.0, "gate": 8.0}, **kw)
    return client, redis


def _req(**over):
    base = dict(role="turn", messages=[{"role": "user", "content": "hi"}], guild_id=42,
                user_id=7, correlation_id="turn-1", feature="shades")
    base.update(over)
    return LLMRequest(**base)


class TestComplete:
    async def test_full_tier_and_response(self):
        primary = StubAdapter("primary")
        client, _ = _client({"primary": primary})
        resp = await client.complete(_req())
        assert resp.text == "hello" and resp.tier == 1 and resp.model == "m-full"
        assert resp.provider == "primary" and not resp.fallback_used
        # 800 uncached * 1 + 200 cached * 0.5 + 500 out * 2 = 1900 µ$ per M -> /1M tokens
        # (prices are per million tokens): (800*1e6 + 200*0.5e6 + 500*2e6)/1e6 = 1900 µ$
        assert resp.cost_micros == 1_900
        assert resp.catalog_version
        spec = primary.specs[0]
        assert spec.operation == "llm_complete" and spec.call_type == "llm_turn"
        assert spec.quota[0].type == "llm_turn" and spec.quota[0].key == "42"
        assert spec.correlation_id == "turn-1" and spec.timeout == 45.0
        assert spec.log_content is False
        assert spec.metadata["tier"] == 1 and spec.metadata["llm_role"] == "turn"
        assert spec.payload["max_output_tokens"] == 100

    async def test_budget_and_global_counter_incremented(self):
        client, redis = _client({"primary": StubAdapter("primary")})
        await client.complete(_req())
        await client.complete(_req())
        assert redis.kv[budget_key(42, DAY)] == "3800"
        assert redis.kv[global_budget_key(DAY)] == "3800"

    async def test_spent_budget_selects_a_lower_tier(self):
        primary = StubAdapter("primary")
        client, redis = _client({"primary": primary})
        redis.kv[budget_key(42, DAY)] = "900000"  # 90 % -> tier 3
        resp = await client.complete(_req())
        assert resp.tier == 3 and primary.specs[0].model == "m-sober"
        assert (await client.tier_state(42)).tier == 3

    async def test_premium_resolver_and_its_failure(self):
        primary = StubAdapter("primary")

        async def premium(gid):
            return True

        client, redis = _client({"primary": primary}, premium_resolver=premium)
        redis.kv[budget_key(42, DAY)] = "900000"  # 9 % of the premium budget
        assert (await client.complete(_req())).tier == 1

        async def broken(gid):
            raise RuntimeError("db down")

        client.set_premium_resolver(broken)
        redis.kv.pop("shades:tier:42:" + DAY, None)
        assert (await client.complete(_req())).tier == 3  # treated as free, still answers

    async def test_tier_override(self):
        primary = StubAdapter("primary")
        client, _ = _client({"primary": primary})
        assert (await client.complete(_req(tier_override=4))).model == "m-min"
        assert (await client.complete(_req(tier_override=9))).tier == 5

    async def test_redis_down_uses_prudent_tier(self):
        primary = StubAdapter("primary")
        client, _ = _client({"primary": primary}, redis=FakeRedis(broken=True))
        resp = await client.complete(_req())
        assert resp.tier == 3 and resp.text == "hello"  # spend not recorded, no exception

    async def test_safety_role_never_degraded(self):
        primary = StubAdapter("primary")
        client, redis = _client({"primary": primary})
        redis.kv[budget_key(42, DAY)] = "5000000"  # way past the hard cap
        resp = await client.complete(_req(role="judge"))
        assert resp.tier == 1 and resp.model == "m-judge"

    async def test_moderation_role_refused_by_complete(self):
        client, _ = _client({"primary": StubAdapter("primary")})
        with pytest.raises(ConfigurationError):
            await client.complete(_req(role="moderation"))

    async def test_unknown_role_is_typed(self):
        client, _ = _client({"primary": StubAdapter("primary")})
        with pytest.raises(ConfigurationError):
            await client.complete(_req(role="poet"))

    async def test_tools_on_a_model_without_tools_refused(self):
        client, redis = _client({"primary": StubAdapter("primary")},
                                catalog=_catalog(turn_tools=False))
        redis.kv[budget_key(42, DAY)] = "900000"
        with pytest.raises(ConfigurationError, match="tool"):
            await client.complete(_req(tools=[{"name": "t", "description": "d"}]))

    async def test_max_output_tokens_capped_by_catalogue(self):
        primary = StubAdapter("primary")
        client, _ = _client({"primary": primary})
        await client.complete(_req(max_output_tokens=5000))
        assert primary.specs[0].payload["max_output_tokens"] == 100
        await client.complete(_req(max_output_tokens=20))
        assert primary.specs[1].payload["max_output_tokens"] == 20

    async def test_no_guild_uses_a_global_quota(self):
        primary = StubAdapter("primary")
        client, _ = _client({"primary": primary})
        await client.complete(_req(guild_id=None))
        assert primary.specs[0].quota[0].scope.value == "global"

    async def test_correlation_id_generated_when_missing(self):
        primary = StubAdapter("primary")
        client, _ = _client({"primary": primary})
        await client.complete(_req(correlation_id=None))
        assert len(primary.specs[0].correlation_id) == 36


class TestFallback:
    FB = {"provider": "backup", "model": "m-backup"}

    async def test_open_circuit_goes_to_fallback(self):
        cb = CircuitBreaker(failure_threshold=1, cooldown=600)
        cb.record_failure("primary", "llm_complete")  # circuit OPEN
        primary, backup = StubAdapter("primary"), StubAdapter("backup")
        client, _ = _client({"primary": primary, "backup": backup}, cb=cb,
                            catalog=_catalog(fallback=self.FB))
        resp = await client.complete(_req())
        assert resp.fallback_used and resp.provider == "backup" and resp.model == "m-backup"
        assert not primary.specs and backup.specs[0].model == "m-backup"

    async def test_server_error_goes_to_fallback(self):
        primary = StubAdapter("primary", error=ProviderError("primary", 503, "down"))
        backup = StubAdapter("backup")
        client, _ = _client({"primary": primary, "backup": backup},
                            catalog=_catalog(fallback=self.FB))
        assert (await client.complete(_req())).fallback_used

    async def test_bad_request_does_not_fall_back(self):
        primary = StubAdapter("primary", error=ProviderError("primary", 400, "bad"))
        backup = StubAdapter("backup")
        client, _ = _client({"primary": primary, "backup": backup},
                            catalog=_catalog(fallback=self.FB))
        with pytest.raises(ProviderError):
            await client.complete(_req())
        assert not backup.specs

    async def test_missing_primary_adapter_uses_fallback(self):
        backup = StubAdapter("backup")
        client, _ = _client({"backup": backup}, catalog=_catalog(fallback=self.FB))
        assert (await client.complete(_req())).provider == "backup"

    async def test_no_fallback_raises_typed_error(self):
        cb = CircuitBreaker(failure_threshold=1, cooldown=600)
        cb.record_failure("primary", "llm_complete")
        client, redis = _client({"primary": StubAdapter("primary")}, cb=cb)
        with pytest.raises(APIUnavailableError):
            await client.complete(_req())
        assert budget_key(42, DAY) not in redis.kv

    async def test_missing_provider_without_fallback(self):
        client, _ = _client({})
        with pytest.raises(ConfigurationError):
            await client.complete(_req())


class TestTelemetry:
    async def test_hook_called_with_metadata_only(self):
        records = []
        client, _ = _client({"primary": StubAdapter("primary")}, on_llm_call=records.append)
        await client.complete(_req())
        (rec,) = records
        assert rec.success and rec.role == "turn" and rec.cost_micros == 1_900
        assert rec.correlation_id == "turn-1" and rec.guild_id == 42 and rec.tier == 1
        assert "hi" not in rec.model_dump_json()  # no message content

    async def test_hook_failure_is_isolated(self):
        def boom(_):
            raise RuntimeError("exporter broken")

        client, _ = _client({"primary": StubAdapter("primary")}, on_llm_call=boom)
        assert (await client.complete(_req())).text == "hello"

    async def test_hook_sees_failures(self):
        records = []
        primary = StubAdapter("primary", error=ProviderError("primary", 400, "bad"))
        client, _ = _client({"primary": primary}, on_llm_call=records.append)
        with pytest.raises(ProviderError):
            await client.complete(_req())
        assert records[0].success is False and records[0].error_type == "ProviderError"


class TestModerate:
    async def test_moderate_never_degraded(self):
        primary = StubAdapter("primary")
        records = []
        client, redis = _client({"primary": primary}, on_llm_call=records.append)
        redis.kv[budget_key(42, DAY)] = "5000000"
        verdict = await client.moderate("text", guild_id=42, correlation_id="c")
        assert verdict.flagged is False and verdict.model == "m-mod"
        spec = primary.specs[0]
        assert spec.operation == "llm_moderate" and spec.metadata["tier"] == 1
        assert spec.call_type == "llm_moderation" and spec.log_content is False
        assert records[0].operation == "moderate"


async def test_gateway_logger_records_llm_fields():
    """The api_calls entry carries role, tier, cached tokens and the catalogue cost."""
    from gateway.config import GatewayConfig
    from gateway.logger import GatewayLogger

    log = GatewayLogger(None, None, GatewayConfig())
    primary = StubAdapter("primary")
    client, _ = _client({"primary": primary})
    await client.complete(_req())
    spec = primary.specs[0]
    await log.record(spec, success=True, latency_ms=5, attempts=1, tokens_prompt=1000,
                     tokens_completion=500, tokens_total=1500, tokens_cached=200)
    entry = log._local[-1]
    assert entry["llm_role"] == "turn" and entry["llm_tier"] == 1
    assert entry["tokens_cached"] == 200
    assert entry["estimated_cost"] == pytest.approx(0.0019)
    assert entry["correlation_id"] == "turn-1" and entry["guild_id"] == 42
