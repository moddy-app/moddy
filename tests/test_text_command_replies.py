"""Deleting a typed command deletes what Moddy answered."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from actions.adapters.text.replies import TTL, ReplyTracker


class Redis:
    def __init__(self):
        self.data, self.ttl = {}, {}

    async def set(self, key, value, ex=None):
        self.data[key], self.ttl[key] = value, ex

    async def mget(self, keys):
        return [self.data.get(k) for k in keys]

    async def delete(self, *keys):
        for key in keys:
            self.data.pop(key, None)


def make_bot(redis=None):
    bot = MagicMock(redis=redis)
    bot.deleted = []

    def partial(channel_id):
        channel = MagicMock()

        def message(message_id):
            async def delete():
                bot.deleted.append((channel_id, message_id))
            return MagicMock(delete=delete)

        channel.get_partial_message = message
        return channel

    bot.get_partial_messageable = partial
    return bot


def test_every_answer_of_a_line_is_deleted_with_it():
    async def go():
        bot = make_bot()
        tracker = ReplyTracker(bot)
        await tracker.record(1, MagicMock(id=10), 5)
        await tracker.record(1, MagicMock(id=11), 5)
        await tracker.record(2, MagicMock(id=20), 5)
        await tracker.deleted([1])
        await tracker.deleted([1, 99])
        assert bot.deleted == [(5, 10), (5, 11)]

    asyncio.run(go())


def test_it_survives_a_restart_through_redis():
    async def go():
        redis, bot = Redis(), None
        await ReplyTracker(make_bot(redis)).record(1, MagicMock(id=10), 5)
        assert list(redis.ttl.values()) == [TTL]
        bot = make_bot(redis)
        await ReplyTracker(bot).deleted([1, 2])
        assert bot.deleted == [(5, 10)] and not redis.data

    asyncio.run(go())


def test_a_line_deleted_while_the_command_runs():
    async def go():
        bot = make_bot()
        tracker = ReplyTracker(bot)
        with tracker.running(1):
            await tracker.deleted([1])
            await tracker.record(1, MagicMock(id=10), 5)
        assert bot.deleted == [(5, 10)]
        assert not tracker._gone and not tracker._running

    asyncio.run(go())


def test_a_redis_outage_keeps_the_memory():
    async def go():
        redis = MagicMock()
        redis.set = redis.mget = AsyncMock(side_effect=ConnectionError())
        bot = make_bot(redis)
        tracker = ReplyTracker(bot)
        await tracker.record(1, MagicMock(id=10), 5)
        await tracker.deleted([1])
        assert bot.deleted == [(5, 10)]

    asyncio.run(go())
