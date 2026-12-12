"""Usage tiers: thresholds, hysteresis, global pressure, Redis failures."""

from __future__ import annotations

import pytest

from gateway.llm.tiers import (
    FALLBACK_TIER,
    BudgetTracker,
    apply_pressure,
    budget_key,
    compute_tier,
    global_budget_key,
    global_pressure_level,
    tier_key,
)

from tests.gateway.llm.llm_fakes import FakeRedis

B = 1_000_000  # budget of 1 USD, so spend in µ$ reads as a percentage * 10_000


class TestThresholds:
    @pytest.mark.parametrize("pct,tier", [
        (0, 1), (59.99, 1), (60, 2), (84.99, 2), (85, 3), (99.99, 3),
        (100, 4), (149.99, 4), (150, 5), (400, 5),
    ])
    def test_tiers(self, pct, tier):
        assert compute_tier(int(pct * B / 100), B, None, 0) == tier

    def test_no_budget_is_minimum(self):
        assert compute_tier(0, 0, None, 0) == 4

    def test_custom_hard_cap(self):
        assert compute_tier(120 * B // 100, B, None, 0, hard_cap_pct=110) == 5


class TestHysteresis:
    def test_worsening_is_immediate(self):
        assert compute_tier(61 * B // 100, B, previous_tier=1, global_pressure=0) == 2

    def test_no_flapping_just_under_a_threshold(self):
        # Was in tier 3 (>= 85 %), budget grows so spend is now 83 %: stays 3.
        assert compute_tier(83 * B // 100, B, previous_tier=3, global_pressure=0) == 3

    def test_climbs_back_five_points_under(self):
        assert compute_tier(79 * B // 100, B, previous_tier=3, global_pressure=0) == 2

    def test_climbs_several_tiers_when_far_under(self):
        assert compute_tier(10 * B // 100, B, previous_tier=4, global_pressure=0) == 1

    def test_never_better_than_raw_tier(self):
        assert compute_tier(90 * B // 100, B, previous_tier=1, global_pressure=0) == 3

    def test_sequence_does_not_oscillate(self):
        tier = None
        seen = []
        for pct in (84, 86, 84, 86, 84, 83, 82):
            tier = compute_tier(pct * B // 100, B, tier, 0)
            seen.append(tier)
        assert seen == [2, 3, 3, 3, 3, 3, 3]


class TestGlobalPressure:
    def test_levels(self):
        assert global_pressure_level(0, 100) == 0
        assert global_pressure_level(79, 100) == 0
        assert global_pressure_level(80, 100) == 1
        assert global_pressure_level(100, 100) == 2
        assert global_pressure_level(10**12, 0) == 0  # disabled

    def test_premium_last(self):
        assert apply_pressure(1, premium=False) == 1
        assert apply_pressure(1, premium=True) == 0
        assert apply_pressure(2, premium=True) == 1
        assert apply_pressure(0, premium=False) == 0

    def test_pressure_drops_one_tier_but_never_into_pause(self):
        assert compute_tier(0, B, None, 1) == 2
        assert compute_tier(100 * B // 100, B, None, 1) == 4
        assert compute_tier(200 * B // 100, B, None, 1) == 5


def _tracker(redis, **kw):
    kw.setdefault("free_budget_micros", 1_000)
    kw.setdefault("premium_budget_micros", 10_000)
    kw.setdefault("global_budget_micros", 100_000)
    return BudgetTracker(redis, today=lambda: "20261208", **kw)


class TestBudgetTracker:
    async def test_spend_moves_the_tier_and_is_remembered(self):
        redis = FakeRedis()
        tracker = _tracker(redis)
        assert (await tracker.current(1)).tier == 1
        await tracker.add_spend(1, 900)
        state = await tracker.current(1)
        assert state.tier == 3 and state.spent_micros == 900 and state.budget_micros == 1_000
        assert redis.kv[tier_key(1, "20261208")] == "3"
        assert redis.ttl[budget_key(1, "20261208")] == 172_800
        assert redis.kv[global_budget_key("20261208")] == "900"

    async def test_premium_has_the_bigger_budget(self):
        redis = FakeRedis()
        tracker = _tracker(redis)
        await tracker.add_spend(1, 900)
        assert (await tracker.current(1, premium=True)).tier == 1

    async def test_global_pressure_premium_last(self):
        redis = FakeRedis()
        redis.kv[global_budget_key("20261208")] = "85000"  # 85 % of the global budget
        tracker = _tracker(redis)
        assert (await tracker.current(1)).tier == 2
        assert (await tracker.current(2, premium=True)).tier == 1
        redis.kv[global_budget_key("20261208")] = "100000"
        assert (await tracker.current(3, premium=True)).tier == 2

    async def test_redis_missing_gives_prudent_tier(self):
        state = await _tracker(None).current(1)
        assert state.tier == FALLBACK_TIER == 3
        assert state.degraded_reason == "redis_unavailable"

    async def test_redis_error_gives_prudent_tier_and_spend_never_raises(self):
        tracker = _tracker(FakeRedis(broken=True))
        assert (await tracker.current(1)).tier == 3
        await tracker.add_spend(1, 500)  # logged, not raised

    async def test_no_guild_only_follows_global(self):
        redis = FakeRedis()
        tracker = _tracker(redis)
        assert (await tracker.current(None)).tier == 1
        await tracker.add_spend(None, 50)
        assert redis.kv == {global_budget_key("20261208"): "50"}

    async def test_new_day_starts_fresh(self):
        redis = FakeRedis()
        day = ["20261208"]
        tracker = BudgetTracker(redis, free_budget_micros=1_000, premium_budget_micros=1,
                                global_budget_micros=0, today=lambda: day[0])
        await tracker.add_spend(1, 2_000)
        assert (await tracker.current(1)).tier == 5
        day[0] = "20261209"
        assert (await tracker.current(1)).tier == 1
