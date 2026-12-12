"""db/repositories/shades.py and the part 1 tables.

Two layers:

- unit tests on a recording fake connection (always run): parameters, guards
  that live in the code (``play`` never stored, a server never lifts a team
  block, bounded purges), blob compression;
- an integration test on a real PostgreSQL, run only when
  ``SHADES_TEST_DATABASE_URL`` points at a **throwaway** database: it runs the
  real ``ModdyDatabase._init_tables()`` (twice: idempotent) then every method.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from db.repositories.shades import GLOBAL_SCOPE, MAX_DELETE_BATCH, ShadesRepository, _affected
from utils.compression import decompress


class RecordingConn:
    def __init__(self, results):
        self.calls = []
        self.results = results

    async def _answer(self, kind, sql, args):
        self.calls.append((kind, " ".join(sql.split()), args))
        return self.results.get(kind)

    async def execute(self, sql, *args):
        return await self._answer("execute", sql, args)

    async def fetchval(self, sql, *args):
        return await self._answer("fetchval", sql, args)

    async def fetchrow(self, sql, *args):
        return await self._answer("fetchrow", sql, args)

    async def fetch(self, sql, *args):
        return await self._answer("fetch", sql, args)


class RecordingPool:
    def __init__(self, **results):
        self.conn = RecordingConn(results)

    def acquire(self):
        conn = self.conn

        class Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *exc):
                return False
        return Ctx()


def _repo(**results):
    db = type("DB", (), {})()
    db.pool = RecordingPool(**results)
    return ShadesRepository(db), db.pool.conn


LATER = datetime(2026, 12, 15, tzinfo=timezone.utc)


class TestUnit:
    async def test_not_connected_is_a_clear_error(self):
        repo = ShadesRepository(type("DB", (), {"pool": None})())
        with pytest.raises(RuntimeError):
            await repo.opted_out_scopes(1)

    async def test_insert_turn_compresses_both_blobs_and_stores_the_codec(self):
        repo, conn = _repo(fetchval=42)
        turn_id = await repo.insert_turn(
            guild_id=1, channel_id=2, conversation_id="c", turn_index=0, shade_id="moddy",
            kind="reply", outcome="reply", expires_at=LATER, requester_id=7,
            participants=[9, 7, 9], input_data={"messages": ["hi"]}, output_data="hello",
            verdicts={"moderation": "ok"})
        assert turn_id == 42
        _, sql, args = conn.calls[0]
        assert sql.startswith("INSERT INTO shade_turns")
        assert args[7] == [7, 9]  # participants, sorted and deduplicated
        in_blob, out_blob, codec = args[21], args[22], args[23]
        assert json.loads(decompress(in_blob, codec)) == {"messages": ["hi"]}
        assert decompress(out_blob, codec) == b"hello"
        assert json.loads(args[25]) == {"moderation": "ok"} and args[24] is None

    @pytest.mark.parametrize("field,value", [("kind", "chat"), ("outcome", "ok")])
    async def test_unknown_kind_or_outcome_refused(self, field, value):
        repo, conn = _repo()
        kw = dict(guild_id=1, channel_id=2, conversation_id="c", turn_index=0,
                  shade_id="moddy", kind="reply", outcome="reply", expires_at=LATER)
        kw[field] = value
        with pytest.raises(ValueError):
            await repo.insert_turn(**kw)
        assert conn.calls == []

    async def test_purge_is_bounded_and_spares_flagged_turns(self):
        repo, conn = _repo(execute="DELETE 3")
        assert await repo.delete_expired_turns(10**9) == 3
        _, sql, args = conn.calls[0]
        assert "LIMIT $1" in sql and "NOT flagged" in sql and args == (MAX_DELETE_BATCH,)
        await repo.delete_expired_turns(0)
        assert conn.calls[1][2] == (1,)

    async def test_play_attempts_are_never_stored(self):
        repo, conn = _repo()
        with pytest.raises(ValueError):
            await repo.insert_attempt(guild_id=1, user_id=2, level="play", expires_at=LATER)
        assert conn.calls == []

    async def test_only_the_team_blocks_everywhere(self):
        repo, conn = _repo(fetchval=1)
        with pytest.raises(ValueError):
            await repo.add_block(user_id=1, source="guild", guild_id=None)
        with pytest.raises(ValueError):
            await repo.add_block(user_id=1, source="moderator", guild_id=5)
        assert await repo.add_block(user_id=1, source="team") == 1

    async def test_a_server_never_lifts_a_team_block(self):
        repo, conn = _repo(execute="UPDATE 0")
        assert await repo.lift_block(3, lifted_by=9, guild_id=5) is False
        _, sql, args = conn.calls[0]
        assert "source <> 'team'" in sql and "guild_id = $3" in sql and args == (3, 9, 5)

    async def test_privacy_scopes(self):
        repo, conn = _repo(fetch=[{"scope_guild_id": 0}, {"scope_guild_id": 55}])
        await repo.set_opt_out(1, "global")
        await repo.set_opt_out(1, 55)
        assert conn.calls[0][2] == (1, GLOBAL_SCOPE) and conn.calls[1][2] == (1, 55)
        with pytest.raises(ValueError):
            await repo.set_opt_out(1, -3)
        assert await repo.opted_out_scopes(1) == {0, 55}

    def test_affected_rows(self):
        assert _affected("DELETE 12") == 12 and _affected(None) == 0


def test_shades_repository_is_a_namespace_not_a_mixin():
    from db.base import ModdyDatabase
    assert ShadesRepository not in ModdyDatabase.__mro__
    assert isinstance(ModdyDatabase("postgresql://unused").shades, ShadesRepository)


# --------------------------------------------------------------------------- #
# Real PostgreSQL (opt-in)
# --------------------------------------------------------------------------- #

DB_URL = os.environ.get("SHADES_TEST_DATABASE_URL")


@pytest.mark.skipif(not DB_URL, reason="SHADES_TEST_DATABASE_URL not set")
async def test_tables_and_repository_on_postgres():
    from db.base import ModdyDatabase

    db = ModdyDatabase(DB_URL, min_size=1, max_size=2)
    await db.connect()
    try:
        await db._init_tables()  # idempotent: a second boot changes nothing
        async with db.pool.acquire() as conn:
            for table in ("shade_turns", "shade_blocks", "shade_guild_suspensions",
                          "shade_attempts", "shade_privacy"):
                await conn.execute(f"TRUNCATE {table}")
            indexes = {r["indexname"] for r in await conn.fetch(
                "SELECT indexname FROM pg_indexes WHERE tablename LIKE 'shade_%'")}
        assert {"idx_shade_turns_guild", "idx_shade_turns_expiry",
                "idx_shade_turns_participants", "idx_shade_turns_requester",
                "idx_shade_blocks_active", "idx_shade_guild_suspensions_active",
                "idx_shade_attempts_user"} <= indexes

        repo = db.shades
        now = datetime.now(timezone.utc)
        past, future = now - timedelta(days=1), now + timedelta(days=3)

        # turns
        keep = await repo.insert_turn(
            guild_id=1, channel_id=2, conversation_id="c1", turn_index=0, shade_id="moddy",
            kind="reply", outcome="reply", expires_at=future, participants=[5, 6],
            input_data={"prompt": "é"}, output_data="ok", actions=[{"a": 1}])
        old = await repo.insert_turn(
            guild_id=1, channel_id=2, conversation_id="c1", turn_index=1, shade_id="moddy",
            kind="initiative", outcome="silence", expires_at=past)
        flagged = await repo.insert_turn(
            guild_id=1, channel_id=2, conversation_id="c1", turn_index=2, shade_id="moddy",
            kind="reply", outcome="blocked_output", expires_at=past)
        assert await repo.flag_turn(flagged, "output filter")
        turn = await repo.get_turn(keep)
        assert json.loads(turn["input"]) == {"prompt": "é"} and turn["output"] == b"ok"
        assert turn["participants"] == [5, 6] and turn["requester_id"] is None
        assert await repo.delete_expired_turns(100) == 1
        assert await repo.get_turn(old) is None
        assert (await repo.get_turn(flagged))["flag_reason"] == "output filter"

        # blocks: guild + global, expiry, team protection
        guild_block = await repo.add_block(user_id=10, guild_id=1, source="guild",
                                           author_id=3, reason="spam")
        team_block = await repo.add_block(user_id=10, source="team", level="severe")
        await repo.add_block(user_id=10, guild_id=1, source="auto", level="serious",
                             expires_at=past)
        await repo.add_block(user_id=10, guild_id=2, source="guild")
        ids = {b["id"] for b in await repo.active_blocks_for(10, 1)}
        assert ids == {guild_block, team_block}
        assert not await repo.lift_block(team_block, lifted_by=3, guild_id=1)
        assert await repo.lift_block(guild_block, lifted_by=3, guild_id=1)
        assert await repo.lift_block(team_block, lifted_by=99)
        assert await repo.active_blocks_for(10, 1) == []

        # guild suspensions
        await repo.add_guild_suspension(guild_id=1, author_id=99, reason="abuse",
                                        expires_at=future)
        assert (await repo.active_guild_suspension(1))["reason"] == "abuse"
        assert await repo.lift_guild_suspension(1, lifted_by=99) == 1
        assert await repo.active_guild_suspension(1) is None

        # attempts: the CHECK accepts the whole vocabulary, the code refuses play
        assert await repo.insert_attempt(guild_id=1, user_id=10, level="serious",
                                         signals={"filter": "output"}, turn_id=keep,
                                         expires_at=future)

        # privacy
        await repo.set_opt_out(10, "global")
        await repo.set_opt_out(10, 1)
        await repo.set_opt_out(10, 1)  # idempotent
        assert await repo.opted_out_scopes(10) == {0, 1}
        assert await repo.clear_opt_out(10, 1)
        assert await repo.opted_out_scopes(10) == {0}
    finally:
        await db.close()
