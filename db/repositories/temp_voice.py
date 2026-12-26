"""Temporary voice channels — the live state of every channel that exists.

The module's *configuration* (creator channels, template, allowed actions…)
lives in ``guilds.data.modules.temp_voice`` like every other module. These
tables hold the opposite half: one row per temporary channel that exists in
Discord right now, who owns it, who may join it, and the activity log.

``channel_id`` is the key everything resolves from. A panel button is clicked
*inside* the channel's own text chat, so the channel the click comes from is
the channel it is about — which is why the panel's buttons need no id of their
own.

A deleted channel is a deleted row (``ON DELETE CASCADE`` takes its access
list with it): the table never holds history, only what is alive. History is
``temp_voice_logs``, pruned by age.

``empty_since`` is the whole cleanup mechanism: set when the last person leaves,
cleared when someone joins, read by a sweeper. Nothing waits in memory, so a
restart loses no deletion — a channel that emptied while the bot was down is
simply due when it comes back.

See docs/features/TEMP_VOICE.md.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger('moddy.database')

ACCESS_KINDS = ("allow", "deny", "temp")

#: Columns ``tv_update_channel`` may write. The names are interpolated into
#: SQL, so this whitelist is what keeps that safe.
_UPDATABLE = frozenset({
    "owner_id", "name", "user_limit", "locked", "hidden",
    "waiting_channel_id", "panel_message_id",
})


def _channel(row) -> Dict[str, Any]:
    return {
        "channel_id": row["channel_id"],
        "guild_id": row["guild_id"],
        "owner_id": row["owner_id"],
        "creator_channel_id": row["creator_channel_id"],
        "name": row["name"],
        "user_limit": row["user_limit"],
        "locked": row["locked"],
        "hidden": row["hidden"],
        "waiting_channel_id": row["waiting_channel_id"],
        "panel_message_id": row["panel_message_id"],
        "created_at": row["created_at"],
        "empty_since": row["empty_since"],
    }


class TempVoiceRepository:
    """``temp_voice_channels``, ``temp_voice_access`` and ``temp_voice_logs``."""

    # ------------------------------------------------------------------ #
    # Channels
    # ------------------------------------------------------------------ #

    async def tv_create_channel(self, *, channel_id: int, guild_id: int, owner_id: int,
                                name: str, user_limit: int = 0, locked: bool = False,
                                hidden: bool = False,
                                creator_channel_id: Optional[int] = None
                                ) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                INSERT INTO temp_voice_channels (
                    channel_id, guild_id, owner_id, creator_channel_id,
                    name, user_limit, locked, hidden
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                ON CONFLICT (channel_id) DO NOTHING
                RETURNING *
            """, channel_id, guild_id, owner_id, creator_channel_id,
                 name, user_limit, locked, hidden)
        return _channel(row) if row else None

    async def tv_get_channel(self, channel_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM temp_voice_channels WHERE channel_id = $1", channel_id)
        return _channel(row) if row else None

    async def tv_get_by_waiting(self, waiting_channel_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM temp_voice_channels WHERE waiting_channel_id = $1",
                waiting_channel_id)
        return _channel(row) if row else None

    async def tv_list_channels(self, guild_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Every live channel, or one guild's, oldest first."""
        async with self.pool.acquire() as conn:
            if guild_id is None:
                rows = await conn.fetch(
                    "SELECT * FROM temp_voice_channels ORDER BY created_at")
            else:
                rows = await conn.fetch(
                    "SELECT * FROM temp_voice_channels WHERE guild_id = $1 "
                    "ORDER BY created_at", guild_id)
        return [_channel(r) for r in rows]

    async def tv_list_owned(self, guild_id: int, owner_id: int) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM temp_voice_channels WHERE guild_id = $1 AND owner_id = $2 "
                "ORDER BY created_at", guild_id, owner_id)
        return [_channel(r) for r in rows]

    async def tv_count_channels(self, guild_id: int) -> int:
        async with self.pool.acquire() as conn:
            return int(await conn.fetchval(
                "SELECT COUNT(*) FROM temp_voice_channels WHERE guild_id = $1",
                guild_id) or 0)

    async def tv_update_channel(self, channel_id: int, **fields: Any) -> bool:
        """Change some columns of one channel. Unknown names are refused."""
        unknown = set(fields) - _UPDATABLE
        if unknown:
            raise ValueError(f"temp_voice_channels has no updatable column {sorted(unknown)}")
        if not fields:
            return False
        names = list(fields)
        assignments = ", ".join(f"{name} = ${i}" for i, name in enumerate(names, start=2))
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                f"UPDATE temp_voice_channels SET {assignments} WHERE channel_id = $1",
                channel_id, *[fields[n] for n in names])
        return result.endswith("1")

    async def tv_delete_channel(self, channel_id: int) -> bool:
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM temp_voice_channels WHERE channel_id = $1", channel_id)
        return result.endswith("1")

    async def tv_delete_guild_channels(self, guild_id: int) -> int:
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM temp_voice_channels WHERE guild_id = $1", guild_id)
        return int(result.split()[-1]) if result else 0

    # ------------------------------------------------------------------ #
    # Emptiness
    # ------------------------------------------------------------------ #

    async def tv_mark_empty(self, channel_id: int) -> Optional[datetime]:
        """The channel just became empty. Keeps the *first* moment: calling it
        again for a channel that is already marked changes nothing."""
        async with self.pool.acquire() as conn:
            return await conn.fetchval("""
                UPDATE temp_voice_channels
                   SET empty_since = COALESCE(empty_since, now())
                 WHERE channel_id = $1
             RETURNING empty_since
            """, channel_id)

    async def tv_mark_occupied(self, channel_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE temp_voice_channels SET empty_since = NULL "
                "WHERE channel_id = $1 AND empty_since IS NOT NULL", channel_id)

    async def tv_list_empty(self) -> List[Dict[str, Any]]:
        """Channels marked empty — the sweeper's one query."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM temp_voice_channels WHERE empty_since IS NOT NULL")
        return [_channel(r) for r in rows]

    # ------------------------------------------------------------------ #
    # Access (who may join, who is blocked)
    # ------------------------------------------------------------------ #

    async def tv_set_access(self, channel_id: int, user_id: int, kind: str,
                            added_by: Optional[int] = None) -> None:
        """Give ``user_id`` an access kind. ``allow`` and ``deny`` exclude each
        other: setting one removes the other."""
        if kind not in ACCESS_KINDS:
            raise ValueError(f"unknown access kind {kind!r}")
        opposite = {"allow": "deny", "deny": "allow"}.get(kind)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                if opposite:
                    await conn.execute(
                        "DELETE FROM temp_voice_access "
                        "WHERE channel_id = $1 AND user_id = $2 AND kind = $3",
                        channel_id, user_id, opposite)
                await conn.execute("""
                    INSERT INTO temp_voice_access (channel_id, user_id, kind, added_by)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (channel_id, user_id, kind)
                    DO UPDATE SET added_by = EXCLUDED.added_by, created_at = now()
                """, channel_id, user_id, kind, added_by)

    async def tv_remove_access(self, channel_id: int, user_id: int, kind: str) -> bool:
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM temp_voice_access "
                "WHERE channel_id = $1 AND user_id = $2 AND kind = $3",
                channel_id, user_id, kind)
        return result.endswith("1")

    async def tv_list_access(self, channel_id: int,
                             kind: Optional[str] = None) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            if kind is None:
                rows = await conn.fetch(
                    "SELECT * FROM temp_voice_access WHERE channel_id = $1 "
                    "ORDER BY created_at", channel_id)
            else:
                rows = await conn.fetch(
                    "SELECT * FROM temp_voice_access WHERE channel_id = $1 AND kind = $2 "
                    "ORDER BY created_at", channel_id, kind)
        return [{"channel_id": r["channel_id"], "user_id": r["user_id"],
                 "kind": r["kind"], "added_by": r["added_by"],
                 "created_at": r["created_at"]} for r in rows]

    async def tv_has_access(self, channel_id: int, user_id: int, kind: str) -> bool:
        async with self.pool.acquire() as conn:
            return bool(await conn.fetchval(
                "SELECT 1 FROM temp_voice_access "
                "WHERE channel_id = $1 AND user_id = $2 AND kind = $3",
                channel_id, user_id, kind))

    # ------------------------------------------------------------------ #
    # Logs
    # ------------------------------------------------------------------ #

    async def tv_add_log(self, guild_id: int, action: str, *,
                         channel_id: Optional[int] = None,
                         actor_id: Optional[int] = None,
                         target_id: Optional[int] = None,
                         details: Optional[Dict[str, Any]] = None) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO temp_voice_logs
                    (guild_id, channel_id, actor_id, target_id, action, details)
                VALUES ($1, $2, $3, $4, $5, $6::jsonb)
            """, guild_id, channel_id, actor_id, target_id, action,
                 json.dumps(details or {}, ensure_ascii=False))

    async def tv_list_logs(self, guild_id: int, limit: int = 50) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM temp_voice_logs WHERE guild_id = $1 "
                "ORDER BY created_at DESC, id DESC LIMIT $2",
                guild_id, max(1, min(limit, 200)))
        out = []
        for r in rows:
            details = r["details"]
            if isinstance(details, str):
                try:
                    details = json.loads(details)
                except ValueError:
                    details = {}
            out.append({"id": r["id"], "guild_id": r["guild_id"],
                        "channel_id": r["channel_id"], "actor_id": r["actor_id"],
                        "target_id": r["target_id"], "action": r["action"],
                        "details": details or {}, "created_at": r["created_at"]})
        return out

    async def tv_prune_logs(self, retention_days: int = 30) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM temp_voice_logs WHERE created_at < $1", cutoff)
        return int(result.split()[-1]) if result else 0
