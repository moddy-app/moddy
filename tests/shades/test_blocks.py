"""shades/blocks.py + the gateway AI suspension (P1-06, PLAN §8.7 a, a bis)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from gateway.errors import AISuspendedError
from gateway.executor import GatewayExecutor
from gateway.spec import CallSpec, QuotaTarget
from shades import blocks
from tests.shades.shade_fakes import ALICE, BOB, GUILD, FakeRepo


def bot_with(redis, repo=None):
    spawned = []

    def spawn(coro, name=None):
        spawned.append(name)
        coro.close()

    bot = SimpleNamespace(redis=redis, db=SimpleNamespace(shades=repo or FakeRepo()),
                          spawn=spawn, spawned=spawned)
    if isinstance(getattr(redis, "values", None), dict):
        redis.values[blocks.LOADED_KEY] = "1"
    return bot


@pytest.fixture(autouse=True)
def clear_memory():
    blocks._memory.clear()
    yield
    blocks._memory.clear()


async def test_block_is_cached_with_a_ttl_aligned_on_expiry(fake_redis):
    bot = bot_with(fake_redis)
    result = await blocks.block(bot, user_id=ALICE, guild_id=GUILD, source="guild",
                                author_id=1, duration_s=3600)
    assert result.ok and await blocks.is_blocked(ALICE, GUILD, bot=bot)
    key = blocks.block_key(GUILD, ALICE)
    assert 3590 <= fake_redis.ttls[key] <= 3600
    assert not await blocks.is_blocked(BOB, GUILD, bot=bot)
    assert not await blocks.is_blocked(ALICE, 555, bot=bot)          # other server


async def test_permanent_block_has_no_ttl(fake_redis):
    bot = bot_with(fake_redis)
    await blocks.block(bot, user_id=ALICE, guild_id=GUILD, source="guild", author_id=1)
    assert blocks.block_key(GUILD, ALICE) not in fake_redis.ttls
    assert await blocks.is_blocked(ALICE, GUILD, bot=bot)


async def test_team_block_is_global_and_not_liftable_by_a_server(fake_redis):
    bot = bot_with(fake_redis)
    await blocks.block(bot, user_id=ALICE, guild_id=None, source="team", level="serious",
                       author_id=9)
    assert await blocks.is_blocked(ALICE, GUILD, bot=bot)
    assert await blocks.is_blocked(ALICE, 555, bot=bot)
    server = await blocks.unblock(bot, user_id=ALICE, guild_id=GUILD, lifted_by=1)
    assert server.lifted == 0 and server.team_block_remains
    assert await blocks.is_blocked(ALICE, GUILD, bot=bot)
    team = await blocks.unblock(bot, user_id=ALICE, guild_id=None, lifted_by=9, as_team=True)
    assert team.lifted == 1 and not await blocks.is_blocked(ALICE, GUILD, bot=bot)


async def test_server_unblock_keeps_a_team_block_and_lifts_its_own(fake_redis):
    bot = bot_with(fake_redis)
    await blocks.block(bot, user_id=ALICE, guild_id=GUILD, source="guild", author_id=1)
    await blocks.block(bot, user_id=ALICE, guild_id=None, source="team", author_id=9)
    result = await blocks.unblock(bot, user_id=ALICE, guild_id=GUILD, lifted_by=1)
    assert result.lifted == 1 and result.team_block_remains
    assert fake_redis.values.get(blocks.block_key(GUILD, ALICE)) is None
    assert await blocks.is_blocked(ALICE, GUILD, bot=bot)              # team one remains


async def test_expired_block_is_not_active(fake_redis):
    repo = FakeRepo()
    repo.blocks.append(dict(id=1, user_id=ALICE, guild_id=GUILD, source="auto", level="serious",
                            reason=None, author_id=None, lifted_at=None, lifted_by=None,
                            expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    bot = bot_with(fake_redis, repo)
    fake_redis.values.pop(blocks.LOADED_KEY)
    assert await blocks.warm_cache(bot)
    assert not await blocks.is_blocked(ALICE, GUILD, bot=bot)


async def test_warm_up_fills_the_caches_once(fake_redis):
    repo = FakeRepo()
    bot = bot_with(fake_redis, repo)
    await blocks.block(bot, user_id=BOB, guild_id=GUILD, source="guild", author_id=1)
    await blocks.suspend(bot, guild_id=777, author_id=9, duration_s=600)
    fake_redis.values.clear()                                          # Redis flushed
    assert not await blocks.is_blocked(BOB, GUILD, bot=bot)            # no SQL meanwhile
    assert bot.spawned == ["shades-blocks-warm"]
    await blocks.is_blocked(BOB, GUILD, bot=bot)
    assert bot.spawned == ["shades-blocks-warm"]                       # not every message
    assert await blocks.warm_cache(bot)
    assert await blocks.is_blocked(BOB, GUILD, bot=bot)
    assert await blocks.is_guild_suspended(777, bot=bot)


async def test_perception_path_never_reads_the_database(broken_redis):
    class Exploding:
        def __getattr__(self, name):
            raise AssertionError("SQL on the hot path")

    bot = SimpleNamespace(redis=broken_redis, db=SimpleNamespace(shades=Exploding()),
                          spawn=lambda c, name=None: c.close())
    assert not await blocks.is_blocked(ALICE, GUILD, bot=bot)
    assert not await blocks.is_guild_suspended(GUILD, bot=bot)


async def test_gateway_check_falls_back_to_the_database_with_a_bounded_cache(broken_redis):
    repo = FakeRepo()
    await repo.add_guild_suspension(guild_id=GUILD, author_id=9)
    calls = []
    original = repo.active_guild_suspension

    async def counted(guild_id):
        calls.append(guild_id)
        return await original(guild_id)

    repo.active_guild_suspension = counted
    bot = SimpleNamespace(redis=broken_redis, db=SimpleNamespace(shades=repo),
                          spawn=lambda c, name=None: c.close())
    check = blocks.gateway_check(bot)
    assert await check(str(GUILD)) and await check(str(GUILD))
    assert calls == [GUILD]                                            # memoised
    assert not await check("not-an-id")


async def test_suspension_and_unsuspension(fake_redis):
    bot = bot_with(fake_redis)
    assert (await blocks.suspend(bot, guild_id=GUILD, author_id=9, reason="abuse")).ok
    assert await blocks.is_guild_suspended(GUILD, bot=bot)
    assert (await blocks.unsuspend(bot, guild_id=GUILD, lifted_by=9)).lifted == 1
    assert not await blocks.is_guild_suspended(GUILD, bot=bot)


async def test_without_database_nothing_is_blocked_and_writes_say_so(fake_redis):
    bot = SimpleNamespace(redis=fake_redis, db=None, spawn=lambda c, name=None: c.close())
    assert (await blocks.block(bot, user_id=ALICE, guild_id=GUILD, source="guild")).error == \
        "no_database"
    assert (await blocks.unblock(bot, user_id=ALICE, guild_id=GUILD, lifted_by=1)).error == \
        "no_database"


async def test_notice_is_due_once(fake_redis):
    bot = bot_with(fake_redis)
    assert await blocks.notice_due(bot, GUILD, ALICE)
    assert not await blocks.notice_due(bot, GUILD, ALICE)


# --------------------------------------------------------------------------- #
# Before any AI call
# --------------------------------------------------------------------------- #

class ExplodingAdapter:
    async def execute(self, spec):
        raise AssertionError("the provider was called")


class NoQuota:
    async def check_all(self, plan):
        return None

    async def consume_all(self, plan):
        return None


def executor():
    return GatewayExecutor(adapters={"openai": ExplodingAdapter()}, quota=NoQuota(),
                           circuit_breaker=None, gw_logger=None, config=None)


def spec(operation, guild_id=GUILD):
    return CallSpec(provider="openai", operation=operation, model="m", payload={},
                    quota=[QuotaTarget.guild(guild_id, "x")], call_type="x",
                    correlation_id="c")


async def test_suspended_guild_gets_no_ai_call_from_any_feature(fake_redis):
    bot = bot_with(fake_redis)
    await blocks.suspend(bot, guild_id=GUILD, author_id=9)
    ex = executor()
    ex.set_ai_suspension_check(blocks.gateway_check(bot))
    for operation in ("llm_complete", "llm_moderate", "chat", "embed", "vision", "transcribe"):
        with pytest.raises(AISuspendedError):
            await ex.execute(spec(operation))


async def test_non_ai_operations_and_other_guilds_are_untouched(fake_redis):
    bot = bot_with(fake_redis)
    await blocks.suspend(bot, guild_id=GUILD, author_id=9)
    ex = executor()
    ex.set_ai_suspension_check(blocks.gateway_check(bot))
    await ex._check_ai_suspension(spec("translate"))                     # no raise
    await ex._check_ai_suspension(spec("llm_complete", guild_id=555))   # no raise


async def test_blocked_member_and_suspended_guild_cost_nothing(fake_redis, monkeypatch):
    """The cog stops before the service: no wake-up, so no model is ever called."""
    import config
    from cogs.shades import ShadesListener
    from staff.framework import routing
    from tests.shades.test_cog_filters import make_bot as cog_bot, message
    from utils import staff_permissions as sp
    from utils.staff_permissions import StaffPermissionManager

    monkeypatch.setattr(config, "SHADES_ENABLED", True)
    monkeypatch.setattr(config, "SHADES_GUILD_IDS", [111])
    monkeypatch.setattr(sp, "staff_permissions", StaffPermissionManager(None))
    routing._staff_cache.clear()

    bot = cog_bot(fake_redis)
    bot.db = SimpleNamespace(shades=FakeRepo())
    await blocks.block(bot, user_id=42, guild_id=111, source="guild", author_id=1)
    assert await ShadesListener(bot).handle_message(message("Moddy, salut")) == "blocked"
    await blocks.unblock(bot, user_id=42, guild_id=111, lifted_by=1)
    await blocks.suspend(bot, guild_id=111, author_id=9)
    assert await ShadesListener(bot).handle_message(message("Moddy, salut")) == "blocked"
    assert not any(n and n.startswith("shades-wake") for n in bot.spawned)
