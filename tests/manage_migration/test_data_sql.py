"""The bulk writes of a migration against a real PostgreSQL: twice the same
result. Skipped without one (set ``MANAGE_MIGRATION_TEST_DSN``)."""

import os
from datetime import datetime, timedelta, timezone

import pytest

from core.managemigration.base import GuildView, ModuleReport
from core.managemigration.converters import sanctions
from db import ModdyDatabase
from db.repositories.manage_migration_data import (import_balances, import_cases,
                                                   import_levels)

DSN = os.getenv("MANAGE_MIGRATION_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="no test PostgreSQL")
GUILD, USER = 700000000000000001, 100000000000000001


def convert(*items):
    view = GuildView(guild_id=GUILD, locale="fr")
    return sanctions.convert({"items": list(items)}, view, ModuleReport()).rows["cases"]


def sanction(n, kind, days_ago, **kwargs):
    at = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return {"id": f"s{n}", "userId": str(USER), "type": kind, "moderatorId": None,
            "reason": "r", "createdAt": int(at.timestamp() * 1000), "expiresAt": None,
            "liftedAt": None, "proofUrl": "https://x.example/a.png", **kwargs}


async def test_import_twice_gives_the_same_rows():
    db = ModdyDatabase(DSN, min_size=1, max_size=2)
    await db.connect()
    try:
        soon = int((datetime.now(timezone.utc) - timedelta(hours=1)).timestamp() * 1000)
        ban = sanction(1, "ban", 30)
        rest = [sanction(n, "warn", 20) for n in range(10, 2010)]
        cases = convert(ban, sanction(2, "tempban", 2, expiresAt=soon, userId="100000000000000002"),
                        sanction(3, "note", 1), *rest)
        assert await import_cases(db.pool, GUILD, cases) == len(cases)
        assert await import_cases(db.pool, GUILD, cases) == 0

        async def count(table):
            async with db.pool.acquire() as conn:
                return await conn.fetchval(
                    f"SELECT count(*) FROM {table} t JOIN cases c ON c.id = "
                    f"{'t.id' if table == 'cases' else 't.case_id'} WHERE c.scope_id = $1",
                    str(GUILD))

        assert await count("cases") == len(cases)
        assert await count("case_sanctions") == len(cases) - 1
        events = await count("case_events")
        await import_cases(db.pool, GUILD, cases)
        assert await count("case_events") == events

        # The original date is kept, and the case reads like any other.
        case = await db.get_case_by_id(cases[0]["id"])
        assert case["case"]["created_at"] == cases[0]["created_at"] and case["case"]["status"] == "open"

        # A tempban just over is lifted by the existing expiry loop, only it.
        due = [d for d in await db.expire_due_sanctions() if str(d.get("scope_id")) == str(GUILD)]
        assert len(due) == 1

        # A later export where the ban was lifted closes it; never the reverse.
        await import_cases(db.pool, GUILD, convert(ban, sanction(4, "unban", 0)))
        case = await db.get_case_by_id(cases[0]["id"])
        assert case["case"]["status"] == "closed" and case["sanctions"][0]["status"] == "revoked"
        await import_cases(db.pool, GUILD, cases)
        assert (await db.get_case_by_id(cases[0]["id"]))["case"]["status"] == "closed"

        now = datetime.now(timezone.utc)
        members = [{"member_id": USER, "xp": 500, "last_activity_at": now},
                   {"member_id": USER + 1, "xp": 5, "last_activity_at": None, "present": False}]
        wallets = [{"member_id": USER, "balance": 90, "daily_day": now.date()},
                   {"member_id": USER + 1, "balance": 0, "daily_day": None, "present": False}]
        for _ in range(2):
            await import_levels(db.pool, GUILD, members)
            await import_balances(db.pool, GUILD, wallets)
        async with db.pool.acquire() as conn:
            assert [tuple(r) for r in await conn.fetch(
                "SELECT xp, present FROM member_levels WHERE guild_id=$1 ORDER BY member_id",
                GUILD)] == [(500, True), (5, False)]
            assert [tuple(r) for r in await conn.fetch(
                "SELECT balance, daily_streak FROM economy_wallets WHERE scope_id=$1 "
                "ORDER BY member_id", GUILD)] == [(90, 1), (0, 0)]
            assert await conn.fetchval(
                "SELECT count(*) FROM economy_members WHERE guild_id=$1", GUILD) == 2
    finally:
        async with db.pool.acquire() as conn:
            await conn.execute("DELETE FROM cases WHERE scope_id = $1", str(GUILD))
            for table, column in (("member_levels", "guild_id"), ("economy_wallets", "scope_id"),
                                  ("economy_members", "guild_id")):
                await conn.execute(f"DELETE FROM {table} WHERE {column} = $1", GUILD)
        await db.close()
