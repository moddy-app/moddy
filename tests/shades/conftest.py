"""Shared fakes for the Shades tests (P1-03 onwards)."""

from __future__ import annotations

import pytest


from shades.eval.memredis import FakePipeline, FakeRedis  # noqa: F401 (re-exported)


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
