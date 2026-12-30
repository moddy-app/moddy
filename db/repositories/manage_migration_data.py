"""Bulk writes of a migration from Manage: cases, levels and balances.

Silent on purpose (no log, no DM, no statistics). Every write is absolute or
keyed by a stable id, so a second run gives the same result.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

from utils.moderation_cases import generate_reference

_CASES = """
INSERT INTO cases (id, reference, type, subject_type, subject_id, issuer_type, issuer_id,
                   scope_type, scope_id, reason, status, created_at, updated_at)
SELECT r.id, r.reference, 'guild'::case_type, 'discord_user'::subject_type, r.subject_id,
       r.issuer_type::issuer_type, r.issuer_id, 'discord_guild'::scope_type, $1,
       r.reason, r.status::case_status, r.created_at, r.updated_at
  FROM unnest($2::uuid[], $3::text[], $4::text[], $5::text[], $6::text[], $7::text[],
              $8::text[], $9::timestamptz[], $10::timestamptz[])
    AS r(id, reference, subject_id, issuer_type, issuer_id, reason, status, created_at,
         updated_at)
ON CONFLICT DO NOTHING
RETURNING id
"""

# An earlier import may have left a sanction active that a later export shows
# lifted: it can only ever go from active to ended.
_SANCTION = """
INSERT INTO case_sanctions (id, case_id, action, expires_at, status, issued_by_type,
                            issued_by_id, created_at, revoked_at, revoked_by_type,
                            revoked_by_id)
VALUES ($1, $2, $3::sanction_action, $4, $5::sanction_status, $6::issuer_type, $7, $8, $9,
        $10::issuer_type, $11)
ON CONFLICT (id) DO UPDATE
   SET status = EXCLUDED.status, revoked_at = EXCLUDED.revoked_at,
       revoked_by_type = EXCLUDED.revoked_by_type, revoked_by_id = EXCLUDED.revoked_by_id
 WHERE case_sanctions.status = 'active' AND EXCLUDED.status <> 'active'
RETURNING case_id
"""

_EVENT = """
INSERT INTO case_events (id, case_id, type, author_type, author_id, content, payload, created_at)
VALUES ($1, $2, $3::event_type, $4::author_type, $5, $6, $7::jsonb, $8)
ON CONFLICT (id) DO NOTHING
"""


async def import_cases(pool, guild_id: int, cases: List[Dict[str, Any]]) -> int:
    """Write the cases of one server in one transaction. Returns how many are new."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            known = {row["id"] for row in await conn.fetch(
                "SELECT id FROM cases WHERE id = ANY($1::uuid[])", [c["id"] for c in cases])}
            missing = [c for c in cases if c["id"] not in known]
            created = len(missing)
            for _ in range(5):   # a reference already taken: draw another one
                if not missing:
                    break
                rows = await conn.fetch(
                    _CASES, str(guild_id), [c["id"] for c in missing],
                    [generate_reference() for _ in missing],
                    *([c[key] for c in missing] for key in (
                        "user_id", "issuer_type", "issuer_id", "reason", "status",
                        "created_at", "updated_at")))
                done = {row["id"] for row in rows}
                missing = [c for c in missing if c["id"] not in done]
            if missing:
                raise RuntimeError("no free case reference")

            changed = []
            for case in cases:
                s = case["sanction"]
                if not s:
                    continue
                row = await conn.fetchrow(
                    _SANCTION, s["id"], case["id"], s["action"], s["expires_at"], s["status"],
                    s["issuer_type"], s["issuer_id"], s["created_at"], s["revoked_at"],
                    s["revoked_by_type"], s["revoked_by_id"])
                if row and case["id"] in known:
                    changed.append(case["id"])
            await conn.executemany(_EVENT, [
                (e["id"], case["id"], e["type"], e["author_type"], e["author_id"], e["content"],
                 json.dumps(e["payload"]), e["created_at"])
                for case in cases for e in case["events"]])
            if changed:
                await conn.execute(
                    """
                    UPDATE cases c SET status = 'closed', updated_at = now()
                     WHERE c.id = ANY($1::uuid[]) AND NOT c.status_locked AND NOT EXISTS (
                           SELECT 1 FROM case_sanctions s
                            WHERE s.case_id = c.id AND s.status = 'active')
                    """, changed)
    return created


async def import_levels(pool, guild_id: int, members: List[Dict[str, Any]]) -> None:
    """Set the XP of every exported member. ``present``: False for those who left."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """
                INSERT INTO member_levels (guild_id, member_id, xp, present, last_activity_at)
                SELECT $1, r.member_id, r.xp, r.present, COALESCE(r.at, now())
                  FROM unnest($2::bigint[], $3::bigint[], $4::boolean[], $5::timestamptz[])
                    AS r(member_id, xp, present, at)
                ON CONFLICT (guild_id, member_id) DO UPDATE
                   SET xp = EXCLUDED.xp, present = EXCLUDED.present,
                       last_activity_at = EXCLUDED.last_activity_at, updated_at = now()
                """,
                guild_id, [m["member_id"] for m in members], [m["xp"] for m in members],
                [m.get("present", True) for m in members],
                [m["last_activity_at"] for m in members])


async def import_balances(pool, guild_id: int, members: List[Dict[str, Any]]) -> None:
    """Set the balance of every exported member in the server's own currency
    (whose scope is the server id)."""
    ids = [m["member_id"] for m in members]
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """
                INSERT INTO economy_wallets (scope_id, member_id, balance, daily_day,
                                             daily_streak)
                SELECT $1, r.member_id, r.balance, r.daily_day,
                       CASE WHEN r.daily_day IS NULL THEN 0 ELSE 1 END
                  FROM unnest($2::bigint[], $3::bigint[], $4::date[])
                    AS r(member_id, balance, daily_day)
                ON CONFLICT (scope_id, member_id) DO UPDATE
                   SET balance = EXCLUDED.balance, daily_day = EXCLUDED.daily_day,
                       daily_streak = EXCLUDED.daily_streak, updated_at = now()
                """,
                guild_id, ids, [m["balance"] for m in members],
                [m["daily_day"] for m in members])
            await conn.execute(
                """
                INSERT INTO economy_members (guild_id, member_id, present)
                SELECT $1, r.member_id, r.present
                  FROM unnest($2::bigint[], $3::boolean[]) AS r(member_id, present)
                ON CONFLICT (guild_id, member_id) DO UPDATE SET present = EXCLUDED.present
                """,
                guild_id, ids, [m.get("present", True) for m in members])
