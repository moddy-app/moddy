"""`/dev shades reset`: a test server's Shades state wiped, nothing else."""

from types import SimpleNamespace

from shades import suspicion
from shades.eval.memredis import FakeRedis
from staff.commands.dev.shades.reset import reset_guild

G, OTHER, CH = 1, 2, 10


async def test_reset_clears_marks_history_and_counters_of_this_server_only():
    redis = FakeRedis()
    await suspicion.mark(redis, G, 5, channel_id=CH, message_id=1, score=1.0)
    await suspicion.mark(redis, OTHER, 5, channel_id=99, message_id=1, score=1.0)
    await redis.set(f"shades:abuse:inj:{G}:5", "3")
    await redis.set(f"shades:watch:breaker:{G}", "1")
    await redis.set(f"shades:refusal:{G}:abc", "x")
    await redis.lpush(f"shades:buf:{CH}", "{}")
    await redis.sadd(f"shades:bufs:{G}", str(CH))
    await redis.set(f"shades:conv:{CH}:abc", "{}")
    await redis.set("shades:skills:cache", "keep")                 # not a test state
    bot = SimpleNamespace(redis=redis, get_guild=lambda gid: None, db=None)

    out = await reset_guild(bot, G, by=1)

    assert out["channels"] == 1 and out["keys"] >= 6
    assert await suspicion.get(redis, G, 5) is None
    assert await suspicion.get(redis, OTHER, 5) is not None        # another server untouched
    for key in (f"shades:abuse:inj:{G}:5", f"shades:watch:breaker:{G}",
                f"shades:refusal:{G}:abc", f"shades:buf:{CH}", f"shades:conv:{CH}:abc"):
        assert not await redis.exists(key), key
    assert await redis.get("shades:skills:cache") == "keep"


async def test_no_redis_is_reported_not_raised():
    out = await reset_guild(SimpleNamespace(redis=None, db=None), G, by=1)
    assert "redis" in out["errors"]
