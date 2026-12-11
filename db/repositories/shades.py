"""Shades tables of part 1 (PLAN §13): turns, blocks, guild suspensions,
attempts, privacy opt-outs.

Exposed as ``bot.db.shades`` (an attribute, not a mixin of ``ModdyDatabase``):
the names here (``insert_turn``, ``add_block``...) are Shades verbs, and a
namespace keeps them from ever shadowing another repository's methods
(tests/test_database_repositories.py).

Every query is parameterised. Deletions go in bounded batches (``LIMIT``
through a sub-select) so a purge never locks a table for long. Later sessions
add their methods here (P1-05 turns, P1-06 blocks, P1-07 privacy).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Union

from utils.compression import compress, decompress

logger = logging.getLogger("moddy.database.shades")

TURN_KINDS = ("reply", "initiative", "wakeup", "event", "trigger")
TURN_OUTCOMES = ("reply", "silence", "refused", "blocked_output", "error", "private")
BLOCK_SOURCES = ("shade", "auto", "guild", "team")
BLOCK_LEVELS = ("serious", "severe")
#: ``play`` is never stored (info log only, PLAN §8.7 a).
STORED_ATTEMPT_LEVELS = ("insistent", "serious", "severe")

#: ``shade_privacy.scope_guild_id`` for an opt-out valid everywhere.
GLOBAL_SCOPE = 0

#: Upper bound of one purge batch.
MAX_DELETE_BATCH = 5000

Scope = Union[int, str]


def _scope_id(scope: Scope) -> int:
    """``"global"`` / 0 -> 0, a guild id -> itself."""
    if scope == "global" or scope == GLOBAL_SCOPE:
        return GLOBAL_SCOPE
    value = int(scope)
    if value <= 0:
        raise ValueError(f"invalid privacy scope {scope!r}")
    return value


def _pack(data: Any) -> tuple:
    """``(bytes, codec)`` for a blob column, or ``(None, None)``."""
    if data is None:
        return None, None
    if isinstance(data, str):
        raw = data.encode("utf-8")
    elif isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
    else:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return compress(raw)


def _json(value: Any) -> Optional[str]:
    return None if value is None else json.dumps(value, ensure_ascii=False)


class ShadesRepository:
    """``bot.db.shades``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    # ------------------------------------------------------------------ #
    # shade_turns (PLAN §9.6) — short retention
    # ------------------------------------------------------------------ #

    async def insert_turn(
        self, *, guild_id: int, channel_id: int, conversation_id: str, turn_index: int,
        shade_id: str, kind: str, outcome: str, expires_at: datetime,
        chapter: int = 0, requester_id: Optional[int] = None,
        participants: Iterable[int] = (), provider: Optional[str] = None,
        model: Optional[str] = None, tier: Optional[int] = None,
        prompt_version: Optional[str] = None, charter_version: Optional[str] = None,
        catalog_version: Optional[str] = None, tokens_in: Optional[int] = None,
        tokens_out: Optional[int] = None, tokens_cached: Optional[int] = None,
        cost_micros: Optional[int] = None, latency_ms: Optional[int] = None,
        input_data: Any = None, output_data: Any = None,
        actions: Any = None, verdicts: Any = None,
        flagged: bool = False, flag_reason: Optional[str] = None,
    ) -> int:
        """Store one turn; returns its id.

        ``input_data`` is what the model **really received** and
        ``output_data`` what it produced (str, bytes or JSON-serialisable);
        both are compressed with ``utils/compression.py`` and the codec is
        stored next to them (``blob_codec``).
        """
        if kind not in TURN_KINDS:
            raise ValueError(f"unknown turn kind {kind!r}")
        if outcome not in TURN_OUTCOMES:
            raise ValueError(f"unknown turn outcome {outcome!r}")
        in_blob, in_codec = _pack(input_data)
        out_blob, out_codec = _pack(output_data)
        # One codec per row: both blobs come from the same build, same call.
        codec = in_codec or out_codec
        async with self._pool.acquire() as conn:
            return await conn.fetchval("""
                INSERT INTO shade_turns (
                    guild_id, channel_id, conversation_id, chapter, turn_index, shade_id,
                    requester_id, participants, kind, outcome, provider, model, tier,
                    prompt_version, charter_version, catalog_version,
                    tokens_in, tokens_out, tokens_cached, cost_micros, latency_ms,
                    input_blob, output_blob, blob_codec, actions, verdicts,
                    flagged, flag_reason, expires_at
                ) VALUES (
                    $1, $2, $3, $4, $5, $6, $7, $8::bigint[], $9, $10, $11, $12, $13,
                    $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24,
                    $25::jsonb, $26::jsonb, $27, $28, $29
                ) RETURNING id
            """, guild_id, channel_id, conversation_id, chapter, turn_index, shade_id,
                requester_id, sorted({int(p) for p in participants}), kind, outcome,
                provider, model, tier, prompt_version, charter_version, catalog_version,
                tokens_in, tokens_out, tokens_cached, cost_micros, latency_ms,
                in_blob, out_blob, codec, _json(actions), _json(verdicts),
                flagged, flag_reason, expires_at)

    async def get_turn(self, turn_id: int) -> Optional[Dict[str, Any]]:
        """One turn with its blobs decompressed (``input`` / ``output`` bytes)."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM shade_turns WHERE id = $1", turn_id)
        if row is None:
            return None
        turn = dict(row)
        codec = turn.pop("blob_codec", None)
        for column, key in (("input_blob", "input"), ("output_blob", "output")):
            blob = turn.pop(column, None)
            turn[key] = decompress(bytes(blob), codec) if blob is not None else None
        return turn

    async def recent_turns_meta(self, guild_id: int, limit: int = 10) -> List[Dict[str, Any]]:
        """The last turns of a server, **metadata only** (``/dev shades inspect``):
        never ``input_data`` / ``output_data``."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT id, created_at, outcome, provider, model, tier, cost_micros,
                       latency_ms, tokens_in, tokens_out, flagged, flag_reason
                FROM shade_turns WHERE guild_id = $1
                ORDER BY created_at DESC LIMIT $2
            """, guild_id, limit)
        return [dict(r) for r in rows]

    async def channel_turns(self, channel_id: int, limit: int = 10) -> List[Dict[str, Any]]:
        """The last turns of a channel **with their content** (``/dev shades
        export``, Moddy devs only), oldest first, blobs decompressed."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM shade_turns WHERE channel_id = $1
                ORDER BY created_at DESC LIMIT $2
            """, channel_id, max(1, min(int(limit), 50)))
        turns = []
        for row in reversed(rows):
            turn = dict(row)
            codec = turn.pop("blob_codec", None)
            for column, key in (("input_blob", "input"), ("output_blob", "output")):
                blob = turn.pop(column, None)
                turn[key] = decompress(bytes(blob), codec) if blob is not None else None
            turns.append(turn)
        return turns

    async def delete_expired_turns(self, limit: int = 1000) -> int:
        """Delete at most ``limit`` expired, unflagged turns; returns the count.

        Flagged turns are kept (PLAN §9.6: the team handles them first).
        """
        limit = max(1, min(int(limit), MAX_DELETE_BATCH))
        async with self._pool.acquire() as conn:
            status = await conn.execute("""
                DELETE FROM shade_turns WHERE id IN (
                    SELECT id FROM shade_turns
                    WHERE expires_at < now() AND NOT flagged
                    ORDER BY expires_at
                    LIMIT $1
                )
            """, limit)
        return _affected(status)

    async def delete_stale_flagged_turns(self, max_age_days: float, limit: int = 1000) -> int:
        """Flagged turns are kept for the team, but not forever (PLAN §9.6):
        delete at most ``limit`` flagged turns created more than
        ``max_age_days`` ago."""
        limit = max(1, min(int(limit), MAX_DELETE_BATCH))
        async with self._pool.acquire() as conn:
            status = await conn.execute("""
                DELETE FROM shade_turns WHERE id IN (
                    SELECT id FROM shade_turns
                    WHERE flagged AND created_at < now() - make_interval(secs => $1)
                    ORDER BY created_at
                    LIMIT $2
                )
            """, float(max_age_days) * 86400, limit)
        return _affected(status)

    async def delete_user_turns(self, user_id: int, limit: int = 1000) -> int:
        """Erasure (PLAN §9.7): delete at most ``limit`` turns where ``user_id``
        is the requester or appears in ``participants`` (every author whose
        words reached the prompt). Whole turns are deleted, never rewritten."""
        limit = max(1, min(int(limit), MAX_DELETE_BATCH))
        async with self._pool.acquire() as conn:
            status = await conn.execute("""
                DELETE FROM shade_turns WHERE id IN (
                    SELECT id FROM shade_turns
                    WHERE requester_id = $1 OR participants @> ARRAY[$1]::bigint[]
                    LIMIT $2
                )
            """, user_id, limit)
        return _affected(status)

    # Discord archive (PLAN §9.6, P2-20). "Due" = an unflagged turn past its
    # ``expires_at``, or a flagged turn older than the flagged retention.

    _DUE = """((NOT flagged AND expires_at < now())
               OR (flagged AND created_at < now() - make_interval(secs => $1)))"""

    async def archivable_turns(self, *, flagged_age_days: float, conversations: int = 200,
                               limit: int = 2000) -> List[Dict[str, Any]]:
        """Due turns of at most ``conversations`` conversations (whole: every
        due turn of each), blobs decompressed (``input`` / ``output`` bytes)."""
        limit = max(1, min(int(limit), MAX_DELETE_BATCH))
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(f"""
                WITH due AS (
                    SELECT conversation_id FROM shade_turns WHERE {self._DUE}
                    GROUP BY conversation_id ORDER BY min(created_at) LIMIT $2
                )
                SELECT t.* FROM shade_turns t JOIN due USING (conversation_id)
                WHERE ((NOT t.flagged AND t.expires_at < now())
                       OR (t.flagged AND t.created_at < now() - make_interval(secs => $1)))
                ORDER BY t.conversation_id, t.chapter, t.turn_index, t.id
                LIMIT $3
            """, float(flagged_age_days) * 86400, max(1, int(conversations)), limit)
        out = []
        for row in rows:
            turn = dict(row)
            codec = turn.pop("blob_codec", None)
            for column, key in (("input_blob", "input"), ("output_blob", "output")):
                blob = turn.pop(column, None)
                turn[key] = decompress(bytes(blob), codec) if blob is not None else None
            out.append(turn)
        return out

    async def delete_turns(self, ids: Iterable[int]) -> List[int]:
        """Delete these turns; returns the ids really deleted (an erasure may
        have removed some meanwhile)."""
        ids = sorted({int(i) for i in ids})
        if not ids:
            return []
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "DELETE FROM shade_turns WHERE id = ANY($1::bigint[]) RETURNING id", ids)
        return [int(r["id"]) for r in rows]

    async def delete_overdue_turns(self, *, flagged_age_days: float, cap_hours: float,
                                   limit: int = 1000) -> int:
        """Turns still not archived ``cap_hours`` after they became due: deleted
        anyway (privacy wins over debugging)."""
        limit = max(1, min(int(limit), MAX_DELETE_BATCH))
        async with self._pool.acquire() as conn:
            status = await conn.execute("""
                DELETE FROM shade_turns WHERE id IN (
                    SELECT id FROM shade_turns
                    WHERE (NOT flagged AND expires_at < now() - make_interval(secs => $2))
                       OR (flagged AND created_at < now() - make_interval(secs => $1 + $2))
                    LIMIT $3
                )
            """, float(flagged_age_days) * 86400, float(cap_hours) * 3600, limit)
        return _affected(status)

    async def add_archive_index(self, rows: Iterable[Dict[str, Any]]) -> int:
        """``shade_archive_index`` rows: user_id, message_id, channel_id, kind,
        conversation_id, guild_id."""
        values = _index_values(rows)
        if not values:
            return 0
        async with self._pool.acquire() as conn:
            await conn.executemany("""
                INSERT INTO shade_archive_index
                    (user_id, message_id, channel_id, kind, conversation_id, guild_id,
                     archived_at)
                VALUES ($1, $2, $3, $4, $5, $6, COALESCE($7, now()))
            """, values)
        return len(values)

    async def archive_messages_for_user(self, user_id: int) -> List[Dict[str, Any]]:
        """Distinct archive messages where ``user_id`` appears."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT DISTINCT message_id, channel_id, kind FROM shade_archive_index
                WHERE user_id = $1 AND user_id <> 0
            """, int(user_id))
        return [dict(r) for r in rows]

    async def archive_index_for_message(self, message_id: int) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT user_id, message_id, channel_id, kind, conversation_id, guild_id,
                       archived_at
                FROM shade_archive_index WHERE message_id = $1
            """, int(message_id))
        return [dict(r) for r in rows]

    async def replace_archive_message(self, old_message_id: int,
                                      rows: Iterable[Dict[str, Any]] = ()) -> None:
        """Drop every index row of ``old_message_id`` and insert ``rows`` (the
        republished message), in one transaction."""
        values = _index_values(rows)
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("DELETE FROM shade_archive_index WHERE message_id = $1",
                                   int(old_message_id))
                if values:
                    await conn.executemany("""
                        INSERT INTO shade_archive_index
                            (user_id, message_id, channel_id, kind, conversation_id,
                             guild_id, archived_at)
                        VALUES ($1, $2, $3, $4, $5, $6, COALESCE($7, now()))
                    """, values)

    async def expired_archive_messages(self, max_age_days: float,
                                       limit: int = 100) -> List[Dict[str, Any]]:
        """Archive messages older than ``max_age_days`` (marker rows, user 0)."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT DISTINCT message_id, channel_id, kind FROM shade_archive_index
                WHERE user_id = 0 AND archived_at < now() - make_interval(secs => $1)
                LIMIT $2
            """, float(max_age_days) * 86400, max(1, int(limit)))
        return [dict(r) for r in rows]

    async def flag_turn(self, turn_id: int, reason: str) -> bool:
        async with self._pool.acquire() as conn:
            status = await conn.execute("""
                UPDATE shade_turns SET flagged = TRUE, flag_reason = $2 WHERE id = $1
            """, turn_id, reason)
        return _affected(status) > 0

    # ------------------------------------------------------------------ #
    # shade_blocks (PLAN §8.7 a / a bis)
    # ------------------------------------------------------------------ #

    async def active_blocks_for(self, user_id: int,
                                guild_id: Optional[int]) -> List[Dict[str, Any]]:
        """Blocks in force for ``user_id`` in ``guild_id`` (its own + global ones)."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM shade_blocks
                WHERE user_id = $1
                  AND (guild_id IS NULL OR guild_id = $2)
                  AND lifted_at IS NULL
                  AND (expires_at IS NULL OR expires_at > now())
                ORDER BY created_at DESC
            """, user_id, guild_id)
        return [dict(r) for r in rows]

    async def add_block(self, *, user_id: int, source: str, guild_id: Optional[int] = None,
                        level: Optional[str] = None, reason: Optional[str] = None,
                        author_id: Optional[int] = None,
                        expires_at: Optional[datetime] = None) -> int:
        """Block ``user_id`` from the shade(s). ``guild_id`` None = every shade
        (team only); ``expires_at`` None = permanent. Returns the block id."""
        if source not in BLOCK_SOURCES:
            raise ValueError(f"unknown block source {source!r}")
        if level is not None and level not in BLOCK_LEVELS:
            raise ValueError(f"unknown block level {level!r}")
        if guild_id is None and source != "team":
            raise ValueError("only the Moddy team blocks across every shade")
        async with self._pool.acquire() as conn:
            return await conn.fetchval("""
                INSERT INTO shade_blocks (user_id, guild_id, source, level, reason,
                                          author_id, expires_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING id
            """, user_id, guild_id, source, level, reason, author_id, expires_at)

    async def lift_block(self, block_id: int, lifted_by: int, *,
                         guild_id: Optional[int] = None) -> bool:
        """Lift a block. With ``guild_id`` (a server lifting it), only that
        guild's blocks and never one posed by the team (PLAN §8.7 a bis)."""
        async with self._pool.acquire() as conn:
            if guild_id is None:
                status = await conn.execute("""
                    UPDATE shade_blocks SET lifted_at = now(), lifted_by = $2
                    WHERE id = $1 AND lifted_at IS NULL
                """, block_id, lifted_by)
            else:
                status = await conn.execute("""
                    UPDATE shade_blocks SET lifted_at = now(), lifted_by = $2
                    WHERE id = $1 AND lifted_at IS NULL
                      AND guild_id = $3 AND source <> 'team'
                """, block_id, lifted_by, guild_id)
        return _affected(status) > 0

    async def active_blocks_in_guild(self, guild_id: int,
                                     limit: int = 100) -> List[Dict[str, Any]]:
        """Blocks in force posed for ``guild_id`` (not the global team ones)."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM shade_blocks
                WHERE guild_id = $1 AND lifted_at IS NULL
                  AND (expires_at IS NULL OR expires_at > now())
                ORDER BY created_at DESC LIMIT $2
            """, guild_id, limit)
        return [dict(r) for r in rows]

    async def all_active_blocks(self, limit: int = 50000) -> List[Dict[str, Any]]:
        """Every block in force (Redis cache warm-up)."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM shade_blocks
                WHERE lifted_at IS NULL AND (expires_at IS NULL OR expires_at > now())
                ORDER BY created_at LIMIT $1
            """, limit)
        return [dict(r) for r in rows]

    async def all_active_guild_suspensions(self) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM shade_guild_suspensions
                WHERE lifted_at IS NULL AND (expires_at IS NULL OR expires_at > now())
            """)
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ #
    # shade_guild_suspensions (PLAN §8.7 a bis) — AI features off for a guild
    # ------------------------------------------------------------------ #

    async def add_guild_suspension(self, *, guild_id: int, author_id: Optional[int],
                                   reason: Optional[str] = None,
                                   expires_at: Optional[datetime] = None) -> int:
        async with self._pool.acquire() as conn:
            return await conn.fetchval("""
                INSERT INTO shade_guild_suspensions (guild_id, reason, author_id, expires_at)
                VALUES ($1, $2, $3, $4) RETURNING id
            """, guild_id, reason, author_id, expires_at)

    async def active_guild_suspension(self, guild_id: int) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT * FROM shade_guild_suspensions
                WHERE guild_id = $1 AND lifted_at IS NULL
                  AND (expires_at IS NULL OR expires_at > now())
                ORDER BY created_at DESC LIMIT 1
            """, guild_id)
        return dict(row) if row else None

    async def lift_guild_suspension(self, guild_id: int, lifted_by: int) -> int:
        """Lift every suspension in force for ``guild_id``; returns the count."""
        async with self._pool.acquire() as conn:
            status = await conn.execute("""
                UPDATE shade_guild_suspensions SET lifted_at = now(), lifted_by = $2
                WHERE guild_id = $1 AND lifted_at IS NULL
            """, guild_id, lifted_by)
        return _affected(status)

    # ------------------------------------------------------------------ #
    # shade_attempts (PLAN §8.7 a)
    # ------------------------------------------------------------------ #

    async def insert_attempt(self, *, guild_id: Optional[int], user_id: int, level: str,
                             expires_at: datetime, signals: Any = None,
                             turn_id: Optional[int] = None) -> int:
        """Record a classified attempt. ``play`` is refused: it is an info log
        only, never a row (PLAN §8.7 a)."""
        if level not in STORED_ATTEMPT_LEVELS:
            raise ValueError(f"attempt level {level!r} is not stored")
        async with self._pool.acquire() as conn:
            return await conn.fetchval("""
                INSERT INTO shade_attempts (guild_id, user_id, level, signals, turn_id,
                                            expires_at)
                VALUES ($1, $2, $3, $4::jsonb, $5, $6) RETURNING id
            """, guild_id, user_id, level, _json(signals or {}), turn_id, expires_at)

    async def delete_expired_attempts(self, limit: int = 1000) -> int:
        limit = max(1, min(int(limit), MAX_DELETE_BATCH))
        async with self._pool.acquire() as conn:
            status = await conn.execute("""
                DELETE FROM shade_attempts WHERE id IN (
                    SELECT id FROM shade_attempts WHERE expires_at < now()
                    ORDER BY expires_at LIMIT $1
                )
            """, limit)
        return _affected(status)

    async def delete_user_attempts(self, user_id: int, *, keep_levels: Iterable[str] = ("severe",),
                                   limit: int = 1000) -> int:
        """Erasure: delete a member's attempts except ``keep_levels`` (kept for
        their retention time on legitimate security grounds, PLAN §9.7)."""
        limit = max(1, min(int(limit), MAX_DELETE_BATCH))
        async with self._pool.acquire() as conn:
            status = await conn.execute("""
                DELETE FROM shade_attempts WHERE id IN (
                    SELECT id FROM shade_attempts
                    WHERE user_id = $1 AND NOT (level = ANY($2::text[]))
                    LIMIT $3
                )
            """, user_id, list(keep_levels), limit)
        return _affected(status)

    # ------------------------------------------------------------------ #
    # shade_privacy (PLAN §9.7)
    # ------------------------------------------------------------------ #

    async def set_opt_out(self, user_id: int, scope: Scope) -> None:
        """``scope``: ``"global"`` (everywhere) or a guild id. Idempotent."""
        async with self._pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO shade_privacy (user_id, scope_guild_id) VALUES ($1, $2)
                ON CONFLICT (user_id, scope_guild_id) DO NOTHING
            """, user_id, _scope_id(scope))

    async def clear_opt_out(self, user_id: int, scope: Scope) -> bool:
        async with self._pool.acquire() as conn:
            status = await conn.execute("""
                DELETE FROM shade_privacy WHERE user_id = $1 AND scope_guild_id = $2
            """, user_id, _scope_id(scope))
        return _affected(status) > 0

    async def opted_out_scopes(self, user_id: int) -> Set[int]:
        """Scopes the user opted out of: ``0`` = everywhere, else guild ids."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT scope_guild_id FROM shade_privacy WHERE user_id = $1", user_id)
        return {int(r["scope_guild_id"]) for r in rows}

    async def all_opt_outs(self, limit: int = 200000) -> List[Dict[str, int]]:
        """Every opt-out (Redis cache rebuild after a flush)."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT user_id, scope_guild_id FROM shade_privacy LIMIT $1", limit)
        return [{"user_id": int(r["user_id"]), "scope_guild_id": int(r["scope_guild_id"])}
                for r in rows]


def _index_values(rows: Iterable[Dict[str, Any]]) -> List[tuple]:
    """``shade_archive_index`` tuples; ``archived_at`` kept on a rewrite so the
    archive retention clock never restarts."""
    return [(int(r["user_id"]), int(r["message_id"]), int(r["channel_id"]), str(r["kind"]),
             str(r["conversation_id"]), r.get("guild_id"), r.get("archived_at")) for r in rows]


def _affected(status: Any) -> int:
    """Row count from an asyncpg status string (``"DELETE 3"`` -> 3)."""
    try:
        return int(str(status).rsplit(" ", 1)[-1])
    except (TypeError, ValueError):
        return 0
