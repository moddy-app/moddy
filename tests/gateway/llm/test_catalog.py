"""LLM catalogue: loading, strict validation, Redis override, exact costs."""

from __future__ import annotations

import copy
import json

import pytest

from gateway.llm.catalog import (
    KNOWN_ROLES,
    REDIS_OVERRIDE_KEY,
    SAFETY_ROLES,
    TIERS,
    Catalog,
    CatalogError,
    CatalogStore,
    CATALOG_PATH,
    estimate_cost,
    load_file,
)
from gateway.llm.types import Usage

from tests.gateway.llm.llm_fakes import FakeRedis


def _raw() -> dict:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def _entry(**over) -> dict:
    base = {
        "provider": "openai", "model": "m",
        "price_in_per_mtok": 1, "price_out_per_mtok": 2, "price_cached_in_per_mtok": 0.5,
        "context_window": 1000, "max_output_tokens": 100,
        "supports": {"tools": True, "json": True}, "fallback": None,
    }
    base.update(over)
    return base


class TestShippedFile:
    def test_loads_and_covers_every_role_and_tier(self):
        cat = load_file()
        assert cat.roles == KNOWN_ROLES
        for role in KNOWN_ROLES:
            for tier in TIERS:
                assert cat.resolve(role, tier).role == role
        assert cat.source == "file" and len(cat.version) == 12

    def test_minimum_roles_for_shades_are_present(self):
        assert {"gate", "turn", "summary", "moderation"} <= load_file().roles

    def test_every_entry_is_marked_unverified(self):
        # Prices and model names are placeholders until someone checks them.
        assert all(e.unverified for e in load_file().entries())

    def test_safety_roles_same_model_everywhere(self):
        cat = load_file()
        for role in SAFETY_ROLES:
            assert len({cat.resolve(role, t).ref for t in TIERS}) == 1

    def test_tier_is_clamped(self):
        cat = load_file()
        assert cat.resolve("turn", 0).tier == 1
        assert cat.resolve("turn", 99).tier == 5

    def test_unknown_role_lookup(self):
        with pytest.raises(KeyError):
            load_file().resolve("poet", 1)

    def test_version_is_content_fingerprint(self):
        raw = _raw()
        assert Catalog.from_dict(raw).version == Catalog.from_dict(copy.deepcopy(raw)).version
        raw["roles"]["gate"]["*"]["max_output_tokens"] = 201
        assert Catalog.from_dict(raw).version != load_file().version


class TestValidation:
    def test_unknown_role_rejected(self):
        raw = _raw()
        raw["roles"]["poet"] = {"*": _entry()}
        with pytest.raises(CatalogError, match="unknown role"):
            Catalog.from_dict(raw)

    def test_missing_tier_rejected(self):
        raw = _raw()
        raw["roles"]["turn"].pop("3")
        with pytest.raises(CatalogError, match="tier 3 missing"):
            Catalog.from_dict(raw)

    def test_missing_role_rejected(self):
        raw = _raw()
        raw["roles"].pop("summary")
        with pytest.raises(CatalogError, match="misses roles"):
            Catalog.from_dict(raw)

    def test_negative_price_rejected(self):
        raw = _raw()
        raw["roles"]["gate"]["*"]["price_in_per_mtok"] = -0.1
        with pytest.raises(CatalogError, match="negative"):
            Catalog.from_dict(raw)

    @pytest.mark.parametrize("field", ["provider", "model", "price_out_per_mtok", "context_window"])
    def test_missing_field_rejected(self, field):
        raw = _raw()
        raw["roles"]["gate"]["*"].pop(field)
        with pytest.raises(CatalogError):
            Catalog.from_dict(raw)

    def test_wrong_schema_rejected(self):
        raw = _raw()
        raw["schema"] = 2
        with pytest.raises(CatalogError):
            Catalog.from_dict(raw)

    @pytest.mark.parametrize("role", sorted(SAFETY_ROLES))
    def test_degrading_a_safety_role_is_refused(self, role):
        raw = _raw()
        entry = raw["roles"][role]["*"]
        raw["roles"][role] = {"*": entry, "4": dict(entry, model="tiny-cheap-model")}
        with pytest.raises(CatalogError, match="safety role"):
            Catalog.from_dict(raw)

    def test_conversation_role_may_degrade(self):
        raw = _raw()
        raw["roles"]["gate"] = {"*": _entry(model="a"), "5": _entry(model="b")}
        assert Catalog.from_dict(raw).resolve("gate", 5).model == "b"

    def test_fallback_parsed(self):
        raw = _raw()
        raw["roles"]["turn"]["1"]["fallback"] = {"provider": "other", "model": "m2"}
        fb = Catalog.from_dict(raw).resolve("turn", 1).fallback
        assert (fb.provider, fb.model) == ("other", "m2")


class TestCost:
    def test_exact_micro_dollars(self):
        raw = _raw()
        raw["roles"]["gate"] = {"*": _entry(price_in_per_mtok=0.40, price_out_per_mtok=1.60,
                                            price_cached_in_per_mtok=0.10)}
        entry = Catalog.from_dict(raw).resolve("gate", 1)
        assert (entry.price_in_micros, entry.price_out_micros, entry.price_cached_in_micros) == \
            (400_000, 1_600_000, 100_000)
        # 1M input (250k cached), 500k output:
        # 750k*0.40 + 250k*0.10 + 500k*1.60 = 0.30 + 0.025 + 0.80 = 1.125 USD
        usage = Usage(input_tokens=1_000_000, cached_input_tokens=250_000, output_tokens=500_000)
        assert estimate_cost(entry, usage) == 1_125_000

    def test_rounds_up_to_the_micro_dollar(self):
        raw = _raw()
        raw["roles"]["gate"] = {"*": _entry(price_in_per_mtok=0.20, price_out_per_mtok=0,
                                            price_cached_in_per_mtok=0)}
        entry = Catalog.from_dict(raw).resolve("gate", 1)
        # 3 tokens * 0.20 $/M = 0.6 µ$ -> 1 µ$
        assert estimate_cost(entry, Usage(input_tokens=3)) == 1
        assert estimate_cost(entry, Usage()) == 0

    def test_cached_tokens_never_exceed_input(self):
        entry = load_file().resolve("turn", 1)
        bogus = Usage(input_tokens=10, cached_input_tokens=50, output_tokens=0)
        assert estimate_cost(entry, bogus) == estimate_cost(
            entry, Usage(input_tokens=10, cached_input_tokens=10))

    def test_cost_is_an_int(self):
        entry = load_file().resolve("turn", 1)
        assert isinstance(estimate_cost(entry, Usage(input_tokens=1234, output_tokens=56)), int)


class TestRedisOverride:
    async def test_valid_override_applies(self):
        redis = FakeRedis()
        raw = _raw()
        raw["roles"]["gate"]["*"]["model"] = "override-model"
        redis.kv[REDIS_OVERRIDE_KEY] = json.dumps(raw)
        store = CatalogStore(redis, load_file())
        cat = await store.get()
        assert cat.source == "redis" and cat.resolve("gate", 1).model == "override-model"

    @pytest.mark.parametrize("payload", ["{not json", json.dumps({"schema": 1, "roles": {}})])
    async def test_invalid_override_ignored(self, payload):
        redis = FakeRedis()
        redis.kv[REDIS_OVERRIDE_KEY] = payload
        base = load_file()
        assert await CatalogStore(redis, base).get() is base

    async def test_override_degrading_moderation_ignored(self):
        redis = FakeRedis()
        raw = _raw()
        raw["roles"]["moderation"]["3"] = dict(raw["roles"]["moderation"]["*"], model="cheap")
        redis.kv[REDIS_OVERRIDE_KEY] = json.dumps(raw)
        base = load_file()
        assert await CatalogStore(redis, base).get() is base

    async def test_redis_down_keeps_file(self):
        base = load_file()
        assert await CatalogStore(FakeRedis(broken=True), base).get() is base
        assert await CatalogStore(None, base).get() is base

    async def test_refresh_is_throttled_and_removal_reverts(self):
        now = [0.0]
        redis = FakeRedis()
        raw = _raw()
        raw["roles"]["gate"]["*"]["model"] = "o"
        redis.kv[REDIS_OVERRIDE_KEY] = json.dumps(raw)
        base = load_file()
        store = CatalogStore(redis, base, refresh_seconds=60, clock=lambda: now[0])
        assert (await store.get()).source == "redis"
        await store.get()
        assert redis.gets == 1  # cached within the refresh window
        del redis.kv[REDIS_OVERRIDE_KEY]
        now[0] = 61
        assert await store.get() is base
