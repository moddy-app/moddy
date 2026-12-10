"""Sorted-set commands of the in-memory Redis (``memredis.FakeRedis``), P2-06."""

from __future__ import annotations


def _zset(self, key):
    return self.__dict__.setdefault("zsets", {}).setdefault(key, {})


async def zadd(self, key, mapping):
    zset = self._zset(key)
    added = sum(1 for m in mapping if str(m) not in zset)
    for member, score in mapping.items():
        zset[str(member)] = float(score)
    return added


async def zcard(self, key):
    return len(self._zset(key))


async def zrem(self, key, *members):
    zset = self._zset(key)
    return sum(1 for m in members if zset.pop(str(m), None) is not None)


async def zrangebyscore(self, key, low, high, start=None, num=None):
    low = float("-inf") if low == "-inf" else float(low)
    high = float("inf") if high == "+inf" else float(high)
    items = sorted((s, m) for m, s in self._zset(key).items() if low <= s <= high)
    out = [m for _, m in items]
    if start is not None and num is not None:
        out = out[start:start + num]
    return out


async def zremrangebyrank(self, key, start, stop):
    zset = self._zset(key)
    items = [m for _, m in sorted((s, m) for m, s in zset.items())]
    stop = len(items) + stop if stop < 0 else stop
    victims = items[start:stop + 1]
    for m in victims:
        zset.pop(m, None)
    return len(victims)
