"""Appeals of manual server sanctions (the ``sanction_appeals`` module).

One row per appeal, from the form sent on the website to the moderators'
decision: ``draft`` (only while it is being posted) → ``pending`` →
``accepted`` / ``refused``.

Two things the shape is built around:

**One open appeal per case.** A partial unique index covers ``draft`` and
``pending``, so sending the form twice cannot open two appeals. A refused
appeal is closed: a new one may be opened once ``next_appeal_at`` has passed.

**The form is a snapshot.** ``form`` keeps the sections and questions the
member was asked, with their answers, so editing the module configuration
never rewrites an appeal already being filled in or reviewed.

Not to be confused with ``case_appeals`` (``db/repositories/appeals.py``), the
appeals of automod sanctions. See docs/features/SANCTION_APPEALS.md.
"""

import json
import logging
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Union

logger = logging.getLogger('moddy.database')

STATUS_DRAFT = "draft"
STATUS_PENDING = "pending"
STATUS_ACCEPTED = "accepted"
STATUS_REFUSED = "refused"
OPEN_STATUSES = (STATUS_DRAFT, STATUS_PENDING)

#: A form never sent is forgotten after this long.
DRAFT_RETENTION_DAYS = 7

AppealId = Union[str, uuid.UUID]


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


def _uuid(value: AppealId) -> Optional[uuid.UUID]:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


class SanctionAppealRepository:
    """CRUD for ``sanction_appeals``."""

    async def create_sanction_appeal(
        self, *, case_id: uuid.UUID, sanction_id: Optional[uuid.UUID],
        guild_id: int, user_id: int, form: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """A new draft, or ``None`` when the case already has an open appeal."""
        async with self.pool.acquire() as conn:
            record = await conn.fetchrow(
                """
                INSERT INTO sanction_appeals (id, case_id, sanction_id, guild_id, user_id, form)
                VALUES ($1, $2, $3, $4, $5, $6::jsonb)
                ON CONFLICT DO NOTHING
                RETURNING *
                """,
                uuid.uuid4(), case_id, sanction_id, guild_id, user_id, json.dumps(form),
            )
            return _row(record)

    async def get_sanction_appeal(self, appeal_id: AppealId) -> Optional[Dict[str, Any]]:
        key = _uuid(appeal_id)
        if key is None:
            return None
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "SELECT * FROM sanction_appeals WHERE id = $1", key))

    async def get_latest_sanction_appeal(self, case_id: uuid.UUID) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "SELECT * FROM sanction_appeals WHERE case_id = $1 "
                "ORDER BY created_at DESC LIMIT 1", case_id))

    async def list_case_appeal_summaries(self, case_id: AppealId) -> List[Dict[str, Any]]:
        """Every appeal sent on a case, automod ones included, newest first.

        ``source``: ``server`` (this table) or ``automod`` (``case_appeals``).
        The answers of the form are left out: a case screen says where the appeal
        stands, its forum post says the rest.
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT 'server' AS source, status, guild_id::text AS guild_id,
                       thread_id::text AS thread_id, decided_by::text AS decided_by,
                       decision_reason AS reason, next_appeal_at,
                       COALESCE(submitted_at, created_at) AS submitted_at, decided_at, created_at
                FROM sanction_appeals WHERE case_id = $1 AND status <> 'draft'
                UNION ALL
                SELECT 'automod', status, guild_id, NULL,
                       CASE WHEN decided_by_type IN ('discord_user', 'moddy_staff')
                            THEN decided_by_id END,
                       decision_note, NULL, created_at, decided_at, created_at
                FROM case_appeals WHERE case_id = $1
                ORDER BY created_at DESC
                """, _uuid(case_id))
        return [dict(r) for r in rows]

    async def save_sanction_appeal_form(self, appeal_id: AppealId,
                                        form: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Store the answers of a draft. ``None`` once it is no longer a draft."""
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "UPDATE sanction_appeals SET form = $2::jsonb "
                "WHERE id = $1 AND status = 'draft' RETURNING *",
                _uuid(appeal_id), json.dumps(form)))

    async def delete_sanction_appeal_draft(self, appeal_id: AppealId) -> bool:
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM sanction_appeals WHERE id = $1 AND status = 'draft'",
                _uuid(appeal_id))
        return result.endswith("1")

    async def set_sanction_appeal_status(
        self, appeal_id: AppealId, *, expected: str, status: str,
        decided_by: Optional[int] = None, decision_reason: Optional[str] = None,
        next_appeal_at: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Move an appeal from ``expected`` to ``status``: the first writer wins.

        ``submitted_at`` is stamped on ``pending``, the decision columns on
        ``accepted`` / ``refused``; going back to ``pending`` or ``draft``
        clears them.
        """
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                """
                UPDATE sanction_appeals SET
                    status = $3,
                    submitted_at = CASE
                        WHEN $3 = 'pending' THEN COALESCE(submitted_at, now())
                        WHEN $3 = 'draft' THEN NULL
                        ELSE submitted_at END,
                    decided_by = $4,
                    decision_reason = $5,
                    next_appeal_at = $6,
                    decided_at = CASE WHEN $3 IN ('accepted','refused') THEN now() END
                WHERE id = $1 AND status = $2
                RETURNING *
                """,
                _uuid(appeal_id), expected, status, decided_by, decision_reason,
                next_appeal_at))

    async def set_sanction_appeal_post(self, appeal_id: AppealId, *,
                                       thread_id: int, message_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE sanction_appeals SET thread_id = $2, message_id = $3 WHERE id = $1",
                _uuid(appeal_id), thread_id, message_id)

    async def set_sanction_appeal_invite(self, appeal_id: AppealId, invite_url: str) -> None:
        """Keep the invite of an accepted ban appeal for the appeal page."""
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE sanction_appeals SET form = jsonb_set(form, '{invite_url}', "
                "to_jsonb($2::text)) WHERE id = $1", _uuid(appeal_id), invite_url)

    async def list_due_appeal_reminders(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Refused appeals whose waiting time is over and were not reminded."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM sanction_appeals WHERE status = 'refused' "
                "AND reminder_sent = FALSE AND next_appeal_at <= now() "
                "ORDER BY next_appeal_at LIMIT $1", limit)
        return [_row(r) for r in rows]

    async def mark_appeal_reminder_sent(self, appeal_id: AppealId) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE sanction_appeals SET reminder_sent = TRUE WHERE id = $1",
                _uuid(appeal_id))

    async def purge_appeal_drafts(self) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM sanction_appeals WHERE status = 'draft' "
                f"AND created_at < now() - interval '{DRAFT_RETENTION_DAYS} days'")
