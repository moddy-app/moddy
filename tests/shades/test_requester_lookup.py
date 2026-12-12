"""The requester of a shade turn is resolved even when the member cache misses.

Without the startup member chunk, ``guild.get_member`` returns None for anyone
who has not joined since the bot started; the Guard then saw no permission at
all and turned the owner's own order into an approval request.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from services import shades_service as svc

GUILD, OWNER = 1, 42


class Guild:
    id = GUILD

    def __init__(self, member):
        self._member = member
        self.fetches = 0

    def get_member(self, user_id):
        return None                     # cache miss: no startup chunk

    async def fetch_member(self, user_id):
        self.fetches += 1
        return self._member


def test_requester_resolved_through_fetch_and_reused():
    member = SimpleNamespace(id=OWNER)
    guild = Guild(member)
    bot = SimpleNamespace(get_guild=lambda gid: guild)
    perceived = SimpleNamespace(guild_id=GUILD, author_id=OWNER)

    async def turn():
        await svc._resolve_requester(bot, perceived)
        return svc._member(guild, OWNER), svc._member(guild, OWNER), svc._member(guild, 7)

    first, second, other = asyncio.run(turn())
    assert first is member and second is member and other is None
    assert guild.fetches == 1
    # Outside a turn nothing leaks: the plain cache lookup.
    assert svc._member(guild, OWNER) is None


def test_lookup_failure_means_no_member_never_a_crash():
    class Broken(Guild):
        async def fetch_member(self, user_id):
            raise RuntimeError("discord down")
    guild = Broken(None)
    bot = SimpleNamespace(get_guild=lambda gid: guild)

    async def turn():
        await svc._resolve_requester(bot, SimpleNamespace(guild_id=GUILD, author_id=OWNER))
        return svc._member(guild, OWNER)

    assert asyncio.run(turn()) is None
