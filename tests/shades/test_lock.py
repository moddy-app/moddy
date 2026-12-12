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
    # context only: never answered on its own
    assert cv.asks_key(conv.id) not in fake_redis.values


# --------------------------------------------------------------------------- #
# Asks: a message that arrives while the turn is already answering
# --------------------------------------------------------------------------- #

def _spawning_bot(redis):
    tasks = []
    return SimpleNamespace(redis=redis, user=SimpleNamespace(id=999), tasks=tasks,
                           spawn=lambda coro, name=None: tasks.append(coro))


async def _drain(bot):
    while bot.tasks:
        await bot.tasks.pop(0)


async def _no_wait(_):
    return None


def _record_turns(monkeypatch, during=None):
    """Replace the turn body: records who it answered; ``during`` runs inside
    the first turn (the lock is held)."""
    answered = []

    async def fake_turn(bot, redis, perceived, attachment, pending, busy, decision):
        answered.append((perceived.message_id, list(pending)))
        if during is not None and len(answered) == 1:
            await during(bot)
    monkeypatch.setattr(svc, "_turn", fake_turn)
    return answered


async def test_a_message_asked_mid_turn_is_answered_right_after(fake_redis, monkeypatch):
    async def during(bot):
        assert await svc.on_wake(bot, msg(2), CALL, sleep=_no_wait) is None
    answered = _record_turns(monkeypatch, during)
    bot = _spawning_bot(fake_redis)
    await svc.on_wake(bot, msg(1), CALL, sleep=_no_wait)
    await _drain(bot)
    assert answered == [(1, []), (2, [2])]
    assert cv.asks_key("new:10:1") not in fake_redis.values
    assert "new:10:1" not in fake_redis.sets.get(cv.ASKS_INDEX, set())


async def test_only_the_latest_ask_gets_a_turn_the_rest_is_batched(fake_redis, monkeypatch):
    async def during(bot):
        for mid in (2, 3):
            assert await svc.on_wake(bot, msg(mid), CALL, sleep=_no_wait) is None
    answered = _record_turns(monkeypatch, during)
    bot = _spawning_bot(fake_redis)
    await svc.on_wake(bot, msg(1), CALL, sleep=_no_wait)
    await _drain(bot)
    assert answered == [(1, []), (3, [2, 3])]


async def test_batched_in_the_window_is_not_answered_twice(fake_redis, monkeypatch):
    answered = _record_turns(monkeypatch)
    bot = _spawning_bot(fake_redis)

    async def window(_):
        if not answered and cv.lock_key("new:10:1") in fake_redis.values \
                and cv.pending_key("new:10:1") not in fake_redis.values:
            assert await svc.on_wake(bot, msg(2), CALL, sleep=_no_wait) is None
    await svc.on_wake(bot, msg(1), CALL, sleep=window)
    await _drain(bot)
    assert answered == [(1, [2])]
    assert cv.asks_key("new:10:1") not in fake_redis.values


async def test_someone_else_batched_in_the_window_still_gets_an_answer(fake_redis):
    payload = {"perceived": msg(2, author=7).to_json(),
               "attachment": {"conversation_id": "c1", "addressed": "yes",
                              "reason": "call", "busy": False},
               "signal": None, "author_id": 7}
    await cv.add_ask(fake_redis, "c1", payload)
    await cv.drop_ask(fake_redis, "c1", author_id=1)
    assert cv.asks_key("c1") in fake_redis.values
    await cv.drop_ask(fake_redis, "c1", author_id=7)
    assert cv.asks_key("c1") not in fake_redis.values


async def test_an_ask_left_by_a_dead_turn_is_answered_by_the_sweep(fake_redis, monkeypatch):
    answered = _record_turns(monkeypatch)
    bot = _spawning_bot(fake_redis)
    dead = await cv.acquire_turn(fake_redis, "new:10:1")   # the old container's lock
    assert dead
    assert await svc.on_wake(bot, msg(5), CALL, sleep=_no_wait) is None
    assert await svc.sweep_asks(bot) == 0                    # lock still held: wait
    fake_redis.values.pop(cv.lock_key("new:10:1"))           # the lock expires
    assert await svc.sweep_asks(bot) == 1
    assert await svc.sweep_asks(bot) == 0                    # taken once
    for task in list(bot.tasks):
        bot.tasks.remove(task)
        # the spawned turn would wait the real batch window: run it without
        task.close()
    ask_turn = svc.run_turn(bot, msg(5), cv.Attachment(None, "yes", "call"),
                            signal=CALL, sleep=_no_wait)
    await ask_turn
    assert answered and answered[0][0] == 5


async def test_an_old_ask_is_dropped(fake_redis):
    import time as _time
    payload = {"perceived": msg(2).to_json(),
               "attachment": {"conversation_id": None, "addressed": "yes",
                              "reason": "call", "busy": False},
               "signal": None, "author_id": 1}
    await cv.add_ask(fake_redis, "k", payload)
    later = _time.time() + cv.ASK_MAX_AGE_S + 1
    assert await cv.orphan_asks(fake_redis, now=later) == []
    assert cv.asks_key("k") not in fake_redis.values


async def test_dispatch_restores_the_message_attachment_and_signal(fake_redis, monkeypatch):
    seen = []

    async def fake_run_turn(bot, perceived, attachment, *, signal=None, sleep=None):
        seen.append((perceived, attachment, signal))
    monkeypatch.setattr(svc, "run_turn", fake_run_turn)
    bot = _spawning_bot(fake_redis)
    att = cv.Attachment("c9", "maybe", "attentive")
    assert svc.dispatch_ask(bot, svc._ask_payload(msg(4), att, CALL))
    await _drain(bot)
    assert seen == [(msg(4), att, CALL)]
    assert not svc.dispatch_ask(bot, {"perceived": "not json"})
