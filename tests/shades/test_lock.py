"""One turn at a time per conversation; pending messages join one next turn."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from services import shades_service as svc
from shades import conversations as cv
from shades.perception import PerceivedMessage
from shades.wake import KIND_NAME, STRONG, WakeSignal

CALL = WakeSignal(KIND_NAME, STRONG, "Moddy")


def msg(mid, author=1, content="moddy ?"):
    return PerceivedMessage(message_id=mid, channel_id=10, guild_id=5, author_id=author,
                            author_name="x", content=content, created_at=0, channel_kind="text")


async def test_lock_is_exclusive_and_released(fake_redis):
    async with cv.turn(fake_redis, "c1") as held:
        assert held
        async with cv.turn(fake_redis, "c1") as second:
            assert not second
        async with cv.turn(fake_redis, "c2") as other:
            assert other
    async with cv.turn(fake_redis, "c1") as again:
        assert again


async def test_released_on_exception(fake_redis):
    with pytest.raises(RuntimeError):
        async with cv.turn(fake_redis, "c1") as held:
            assert held
            raise RuntimeError("boom")
    assert cv.lock_key("c1") not in fake_redis.values


async def test_lock_has_an_expiry_and_only_its_owner_releases(fake_redis):
    token = await cv.acquire_turn(fake_redis, "c1")
    assert fake_redis.ttls[cv.lock_key("c1")] == cv.default_settings().lock_ms / 1000
    await cv.release_turn(fake_redis, "c1", "not-the-token")
    assert cv.lock_key("c1") in fake_redis.values
    await cv.release_turn(fake_redis, "c1", token)
    assert cv.lock_key("c1") not in fake_redis.values


async def test_pending_is_bounded_and_taken_once(fake_redis):
    s = cv.ConversationSettings(pending_max=3)
    for i in range(5):
        await cv.add_pending(fake_redis, "c1", i, s)
    assert await cv.take_pending(fake_redis, "c1") == [2, 3, 4]
    assert await cv.take_pending(fake_redis, "c1") == []


async def test_messages_during_a_turn_join_the_next_one(fake_redis):
    bot = SimpleNamespace(redis=fake_redis, user=SimpleNamespace(id=999))
    started = []

    async def window(seconds):
        # while the first turn waits its batching window, two more calls arrive
        if not started:
            started.append(seconds)
            assert await svc.on_wake(bot, msg(2), CALL, sleep=window) is None
            assert await svc.on_wake(bot, msg(3), CALL, sleep=window) is None

    decision = await svc.on_wake(bot, msg(1), CALL, sleep=window)
    assert started == [cv.default_settings().batch_window_s]
    assert decision["pending"] == [2, 3] and decision["addressed"] == "yes"
    assert cv.lock_key("new:10:1") not in fake_redis.values


async def test_service_without_redis_still_decides():
    bot = SimpleNamespace(redis=None, user=SimpleNamespace(id=999))
    decision = await svc.on_wake(bot, msg(1), CALL)
    assert decision["reason"] == "no_redis" and decision["addressed"] == "yes"
    assert await svc.on_message(bot, msg(2, content="hi")) is None


async def test_non_waking_messages(fake_redis):
    import time as _time
    bot = SimpleNamespace(redis=fake_redis, user=SimpleNamespace(id=999))
    now = _time.time()
    conv, _ = await cv.start_or_resume(fake_redis, guild_id=5, channel_id=10, participants=[1],
                                       now=now)
    await cv.record_shade_message(fake_redis, channel_id=10, conversation_id=conv.id,
                                  message_id=900, text="hey", addressed_user_ids=[1], now=now)

    async def no_wait(_):
        return None
    decision = await svc.on_message(bot, msg(11, author=1, content="et du coup"), sleep=no_wait)
    assert (decision["conversation_id"], decision["addressed"]) == (conv.id, "maybe")
    # someone replying to the participant while a turn runs: context for the next turn
    async with cv.turn(fake_redis, conv.id):
        other = PerceivedMessage(message_id=12, channel_id=10, guild_id=5, author_id=2,
                                 author_name="y", content="je confirme", created_at=0,
                                 channel_kind="text", reply_to_id=11, reply_to_author_id=1)
        assert await svc.on_message(bot, other) is None
        assert await cv.take_pending(fake_redis, conv.id) == [12]
