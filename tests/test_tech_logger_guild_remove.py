"""Guild Left card: a real departure is logged, a ghost guild is not."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from utils.tech_logger import TechLogger

GUILD = 1583861624119238748


def _removed(payload):
    logger = TechLogger(SimpleNamespace(guilds=[], user=None))
    logger._dispatch = AsyncMock()
    guild = discord.Guild(data={"id": str(GUILD), **payload}, state=MagicMock(shard_count=None))
    asyncio.run(logger.log_guild_remove(guild))
    return logger._dispatch


def test_ghost_guild_from_ready_is_not_logged():
    _removed({"unavailable": True}).assert_not_awaited()


@pytest.mark.parametrize("unavailable", [False, True])
def test_real_departure_is_logged_even_during_an_outage(unavailable):
    dispatch = _removed({"name": "Server", "owner_id": "1", "unavailable": unavailable})
    dispatch.assert_awaited_once()
    assert dispatch.await_args.args[0] == "guild_remove"
