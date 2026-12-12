"""In-memory Redis for the Shades evaluation harness and the Shades tests.

Only the redis.asyncio commands Shades uses (``decode_responses=True``).
Moved here from ``tests/shades/conftest.py`` in P1-09 so the offline eval
(``shades/eval/run.py``) can run the real turn without a Redis server.
"""

from __future__ import annotations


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
        self.lists, self.values, self.ttls, self.calls, self.sets = {}, {}, {}, [], {}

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
        self.lists[key] = lst[start:(stop + 1) if stop >= 0 else (None if stop == -1 else stop + 1)]
        return True

    async def lrange(self, key, start, stop):
        lst = self.lists.get(key, [])
        return lst[start:(stop + 1) if stop >= 0 else (None if stop == -1 else stop + 1)]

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

    async def incrby(self, key, amount):
        self.values[key] = int(self.values.get(key, 0)) + int(amount)
        return self.values[key]

    async def hincrby(self, key, field, amount=1):
        h = self.values.setdefault(key, {})
        h[field] = int(h.get(field, 0)) + int(amount)
        return h[field]

    async def hgetall(self, key):
        h = self.values.get(key)
        return {k: str(v) for k, v in h.items()} if isinstance(h, dict) else {}

    async def get(self, key):
        v = self.values.get(key)
        return None if v is None else str(v)

    async def set(self, key, value, ex=None, px=None, nx=False):
        if nx and key in self.values:
            return None
        self.values[key] = value
        if ex is not None or px is not None:
            self.ttls[key] = ex if ex is not None else px / 1000
        return True

    async def ttl(self, key):
        if key not in self.values and key not in self.lists and key not in self.sets:
            return -2
        ttl = self.ttls.get(key)
        return int(ttl) if ttl is not None else -1

    async def mget(self, *keys):
        if len(keys) == 1 and isinstance(keys[0], (list, tuple)):
            keys = tuple(keys[0])
        return [None if self.values.get(k) is None else str(self.values[k]) for k in keys]

    async def delete(self, *keys):
        n = 0
        for k in keys:
            for store in (self.values, self.lists, self.sets):
                if k in store:
                    del store[k]
                    n += 1
        return n

    async def exists(self, *keys):
        return sum(1 for k in keys if k in self.values or k in self.lists or k in self.sets)

    async def sadd(self, key, *members):
        st = self.sets.setdefault(key, set())
        before = len(st)
        st.update(str(m) for m in members)
        return len(st) - before

    async def smembers(self, key):
        return set(self.sets.get(key, set()))

    async def sismember(self, key, member):
        return int(str(member) in self.sets.get(key, set()))

    async def srem(self, key, *members):
        st = self.sets.get(key, set())
        n = sum(1 for m in members if str(m) in st)
        st.difference_update(str(m) for m in members)
        return n

    async def rpush(self, key, *values):
        lst = self.lists.setdefault(key, [])
        lst.extend(values)
        return len(lst)

    async def pexpire(self, key, ms):
        self.ttls[key] = ms / 1000
        return True


    async def scan_iter(self, match="*", count=None):
        from fnmatch import fnmatchcase

        for k in list(self.values) + list(self.lists) + list(self.sets):
            if fnmatchcase(k, match):
                yield k

    def __getattr__(self, name):
        # Sorted sets (P2-06, the memory extraction queue), loaded on first use:
        # this module counts in the Shades import budget (bench_ram.py).
        if name.startswith(("z", "_z")):
            from shades.eval import memredis_zset
            fn = getattr(memredis_zset, name, None)
            if fn is not None:
                return fn.__get__(self)
        raise AttributeError(name)
