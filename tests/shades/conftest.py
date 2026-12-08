"""Shared fakes for the Shades tests (P1-03 onwards)."""

from __future__ import annotations

import pytest


class FakePipeline:
    def __init__(self, redis):
        self.redis, self.ops = redis, []

    def __getattr__(self, name):
        def queue(*args, **kwargs):
            self.ops.append((name, args, kwargs))
            return self
        return queue

    async def execute(self):
        out = []
        for name, args, kwargs in self.ops:
            out.append(await getattr(self.redis, name)(*args, **kwargs))
        self.ops = []
        return out


class FakeRedis:
    """The few redis.asyncio commands the perception uses (decode_responses=True)."""

    def __init__(self):
        self.lists, self.values, self.ttls, self.calls = {}, {}, {}, []

    def pipeline(self, transaction=True):
        return FakePipeline(self)

    async def lpush(self, key, *values):
        self.calls.append("lpush")
        lst = self.lists.setdefault(key, [])
        for v in values:
            lst.insert(0, v)
        return len(lst)

    async def ltrim(self, key, start, stop):
        lst = self.lists.get(key, [])
        self.lists[key] = lst[start:stop + 1 if stop >= 0 else None]
        return True

    async def lrange(self, key, start, stop):
        lst = self.lists.get(key, [])
        return lst[start:stop + 1 if stop >= 0 else None]

    async def lset(self, key, index, value):
        self.lists[key][index] = value
        return True

    async def lrem(self, key, count, value):
        lst = self.lists.get(key, [])
        before = len(lst)
        self.lists[key] = [v for v in lst if v != value]
        return before - len(self.lists[key])

    async def expire(self, key, seconds):
        self.ttls[key] = seconds
        return True

    async def incr(self, key):
        self.values[key] = int(self.values.get(key, 0)) + 1
        return self.values[key]

    async def get(self, key):
        v = self.values.get(key)
        return None if v is None else str(v)


class BrokenRedis:
    """Every command raises, like a Redis that went away."""

    def pipeline(self, transaction=True):
        raise ConnectionError("redis down")

    def __getattr__(self, name):
        async def fail(*args, **kwargs):
            raise ConnectionError("redis down")
        return fail


@pytest.fixture
def fake_redis():
    return FakeRedis()


@pytest.fixture
def broken_redis():
    return BrokenRedis()
