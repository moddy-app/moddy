"""Staff applications (the ``recruitment`` module) and its announcement message.

One row per application: ``draft`` (only while it is being posted) →
``pending`` → ``accepted`` / ``refused``.

**One open application per member and position.** A partial unique index
covers ``draft`` and ``pending``, so sending the form twice cannot create two
applications, nor two forum posts.

**The form is a snapshot.** ``form`` keeps the position, the questions asked and
the answers, so editing or deleting a position never rewrites an application.

The announcement message lives in its own table, not in the module config: the
dashboard writes that config and must not be able to lose it.

See docs/features/RECRUITMENT.md.
"""

import json
import logging
import uuid
from typing import Any, Dict, List, Optional, Union

logger = logging.getLogger('moddy.database')

STATUS_DRAFT = "draft"
STATUS_PENDING = "pending"
STATUS_ACCEPTED = "accepted"
STATUS_REFUSED = "refused"

#: An application that never reached the forum is forgotten after this long.
DRAFT_RETENTION_DAYS = 1

ApplicationId = Union[str, uuid.UUID]


def _row(record: Any) -> Optional[Dict[str, Any]]:
    if record is None:
        return None
    row = dict(record)
    form = row.get("form")
    if isinstance(form, str):
        try:
            form = json.loads(form)
        except ValueError:
            form = {}
    row["form"] = form if isinstance(form, dict) else {}
    return row


def _uuid(value: ApplicationId) -> Optional[uuid.UUID]:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


class RecruitmentRepository:
    """CRUD for ``recruitment_applications`` and ``recruitment_panels``."""

    async def create_recruitment_application(
        self, *, guild_id: int, user_id: int, position_id: str, form: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """A new draft, or ``None`` when this member already has an open one."""
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                """
                INSERT INTO recruitment_applications (id, guild_id, user_id, position_id, form)
                VALUES ($1, $2, $3, $4, $5::jsonb)
                ON CONFLICT DO NOTHING
                RETURNING *
                """,
                uuid.uuid4(), guild_id, user_id, position_id, json.dumps(form)))

    async def get_recruitment_application(
            self, application_id: ApplicationId) -> Optional[Dict[str, Any]]:
        key = _uuid(application_id)
        if key is None:
            return None
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "SELECT * FROM recruitment_applications WHERE id = $1", key))

    async def get_latest_recruitment_application(
            self, guild_id: int, user_id: int, position_id: str) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "SELECT * FROM recruitment_applications WHERE guild_id = $1 "
                "AND user_id = $2 AND position_id = $3 ORDER BY created_at DESC LIMIT 1",
                guild_id, user_id, position_id))

    async def set_recruitment_status(
        self, application_id: ApplicationId, *, expected: str, status: str,
        decided_by: Optional[int] = None, decision_reason: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Move from ``expected`` to ``status``: the first writer wins."""
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                """
                UPDATE recruitment_applications SET
                    status = $3,
                    submitted_at = CASE
                        WHEN $3 = 'pending' THEN COALESCE(submitted_at, now())
                        ELSE submitted_at END,
                    decided_by = $4,
                    decision_reason = $5,
                    decided_at = CASE WHEN $3 IN ('accepted','refused') THEN now() END
                WHERE id = $1 AND status = $2
                RETURNING *
                """,
                _uuid(application_id), expected, status, decided_by, decision_reason))

    async def delete_recruitment_draft(self, application_id: ApplicationId) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM recruitment_applications WHERE id = $1 AND status = 'draft'",
                _uuid(application_id))

    async def set_recruitment_post(self, application_id: ApplicationId, *,
                                   thread_id: int, message_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE recruitment_applications SET thread_id = $2, message_id = $3 "
                "WHERE id = $1", _uuid(application_id), thread_id, message_id)

    async def list_recruitment_guilds_with_decided(self) -> List[int]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT DISTINCT guild_id FROM recruitment_applications "
                "WHERE status IN ('accepted','refused')")
        return [r["guild_id"] for r in rows]

    async def purge_recruitment_applications(self, guild_id: int, days: int) -> int:
        """Delete the applications of ``guild_id`` decided more than ``days`` ago."""
        if days <= 0:
            return 0
        async with self.pool.acquire() as conn:
            status = await conn.execute(
                "DELETE FROM recruitment_applications WHERE guild_id = $1 "
                "AND status IN ('accepted','refused') "
                "AND decided_at < now() - make_interval(days => $2)", guild_id, days)
        try:
            return int(status.rsplit(" ", 1)[-1])
        except (ValueError, IndexError):
            return 0

    async def purge_recruitment_drafts(self) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM recruitment_applications WHERE status = 'draft' "
                f"AND created_at < now() - interval '{DRAFT_RETENTION_DAYS} days'")

    # ------------------------------------------------------- the announcement

    async def get_recruitment_panel(self, guild_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT channel_id, message_id FROM recruitment_panels WHERE guild_id = $1",
                guild_id)
        return dict(row) if row else None

    async def set_recruitment_panel(self, guild_id: int, channel_id: int,
                                    message_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO recruitment_panels (guild_id, channel_id, message_id) "
                "VALUES ($1, $2, $3) ON CONFLICT (guild_id) DO UPDATE SET "
                "channel_id = EXCLUDED.channel_id, message_id = EXCLUDED.message_id",
                guild_id, channel_id, message_id)

    async def delete_recruitment_panel(self, guild_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("DELETE FROM recruitment_panels WHERE guild_id = $1", guild_id)
