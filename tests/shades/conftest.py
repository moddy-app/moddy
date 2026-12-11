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


@pytest.fixture(autouse=True)
def _no_debug_button(monkeypatch):
    """The temporary team Debug button (shades/debug_button.py) is off in the
    tests: they count the messages a turn sends. Its own tests turn it on."""
    monkeypatch.setenv("SHADES_DEBUG_BUTTON", "0")
