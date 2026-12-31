"""
Moderation cases repository.

Implements the case/sanction/event model described in the moderation cases
spec: a case is a folder decoupled from the Discord context, it carries one or
more sanctions (each with its own lifecycle) and a chronological event timeline.

The bot is the source of truth here (the schema lives in ``db/base.py``); the
internal API and dashboard read through the same tables.
"""

import json
import logging
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Union

import asyncpg

from utils.moderation_cases import (
    generate_reference,
    CaseStatus,
    EventType,
    StatusTrigger,
)

logger = logging.getLogger('moddy.database')

# How many times we retry reference generation on a UNIQUE collision.
_REFERENCE_MAX_RETRIES = 10


#: Status of the latest appeal of case ``c``, automod and server appeals alike.
_APPEAL_STATUS_SQL = """(SELECT x.status FROM (
    SELECT a.status, a.created_at FROM case_appeals a WHERE a.case_id = c.id
    UNION ALL
    SELECT a.status, a.created_at FROM sanction_appeals a
    WHERE a.case_id = c.id AND a.status <> 'draft'
) x ORDER BY x.created_at DESC LIMIT 1)"""


class ModerationRepository:
    """Case / sanction / event database operations."""

    # ------------------------------------------------------------------ utils
    @staticmethod
    def _new_uuid() -> uuid.UUID:
        return uuid.uuid4()

    def _row(self, row: Optional[asyncpg.Record]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = dict(row)
        if "payload" in d:
            d["payload"] = self._parse_jsonb(d["payload"]) if d["payload"] else None
        return d

    # ------------------------------------------------------------ create case
    async def create_case(
        self,
        *,
        case_type: str,
        subject_type: str,
        subject_id: Union[str, int],
        issuer_type: str,
        issuer_id: Optional[Union[str, int]],
        scope_type: str,
        scope_id: Optional[Union[str, int]] = None,
        reason: str,
        group_id: Optional[uuid.UUID] = None,
        # First sanction (a case is always opened with at least one sanction).
        action: Optional[str] = None,
        sanction_expires_at: Optional[datetime] = None,
        sanction_note: Optional[str] = None,
        issued_by_type: Optional[str] = None,
        issued_by_id: Optional[Union[str, int]] = None,
    ) -> Dict[str, Any]:
        """Create a case (optionally with its first sanction) and return it.

        Returns a dict with ``id`` (UUID) and ``reference`` (public id).
        """
        case_id = self._new_uuid()
        subject_id = str(subject_id)
        issuer_id = str(issuer_id) if issuer_id is not None else None
        scope_id = str(scope_id) if scope_id is not None else None

        # The first sanction issuer defaults to the case issuer.
        if action is not None:
            issued_by_type = issued_by_type or issuer_type
            issued_by_id = str(issued_by_id) if issued_by_id is not None else issuer_id

        async with self.pool.acquire() as conn:
            async with conn.transaction():
                # Insert the case, retrying the public reference on collision.
                reference = None
                for _ in range(_REFERENCE_MAX_RETRIES):
                    candidate = generate_reference()
                    try:
                        await conn.execute(
                            """
                            INSERT INTO cases (
                                id, reference, type, subject_type, subject_id,
                                issuer_type, issuer_id, scope_type, scope_id,
                                reason, status, group_id
                            ) VALUES (
                                $1, $2, $3::case_type, $4::subject_type, $5,
                                $6::issuer_type, $7, $8::scope_type, $9,
                                $10, 'open'::case_status, $11
                            )
                            """,
                            case_id, candidate, case_type, subject_type, subject_id,
                            issuer_type, issuer_id, scope_type, scope_id,
                            reason, group_id,
                        )
                        reference = candidate
                        break
                    except asyncpg.UniqueViolationError:
                        continue
                if reference is None:
                    raise RuntimeError("Could not generate a unique case reference")

                # Optionally add the first sanction + its event (same tx).
                sanction_id = None
                if action is not None:
                    sanction_id = await self._insert_sanction(
                        conn, case_id, action, issued_by_type, issued_by_id,
                        sanction_expires_at, sanction_note,
                    )

        return {"id": case_id, "reference": reference, "sanction_id": sanction_id}

    async def _insert_sanction(
        self, conn, case_id, action, issued_by_type, issued_by_id,
        expires_at, note,
    ) -> uuid.UUID:
        """Insert a sanction row + its ``sanction_added`` event (no recompute)."""
        sanction_id = self._new_uuid()
        await conn.execute(
            """
            INSERT INTO case_sanctions (
                id, case_id, action, expires_at, status,
                issued_by_type, issued_by_id, note
            ) VALUES (
                $1, $2, $3::sanction_action, $4, 'active'::sanction_status,
                $5::issuer_type, $6, $7
            )
            """,
            sanction_id, case_id, action, expires_at,
            issued_by_type, issued_by_id, note,
        )
        await self._insert_event(
            conn, case_id, EventType.SANCTION_ADDED.value,
            author_type=self._issuer_to_author(issued_by_type),
            author_id=issued_by_id,
            payload={"sanction_id": str(sanction_id), "action": action},
        )
        return sanction_id

    @staticmethod
    def _issuer_to_author(issuer_type: Optional[str]) -> Optional[str]:
        """Map an issuer_type to the matching author_type for events."""
        if issuer_type in ("discord_user",):
            return "discord_user"
        if issuer_type in ("moddy_staff",):
            return "moddy_staff"
        return "system"

    async def _insert_event(
        self, conn, case_id, event_type, *,
        author_type=None, author_id=None, content=None, payload=None,
    ) -> uuid.UUID:
        event_id = self._new_uuid()
        await conn.execute(
            """
            INSERT INTO case_events (
                id, case_id, type, author_type, author_id, content, payload
            ) VALUES (
                $1, $2, $3::event_type, $4::author_type, $5, $6, $7::jsonb
            )
            """,
            event_id, case_id, event_type, author_type,
            str(author_id) if author_id is not None else None,
            content, json.dumps(payload) if payload is not None else None,
        )
        return event_id

    # -------------------------------------------------------------- read case
    async def get_case_by_reference(self, reference: str) -> Optional[Dict[str, Any]]:
        """Fetch a case + its sanctions + timeline by public reference."""
        async with self.pool.acquire() as conn:
            case = await conn.fetchrow(
                "SELECT * FROM cases WHERE reference = $1", reference.strip().upper()
            )
            if not case:
                return None
            return await self._assemble_case(conn, case)

    async def get_case_by_id(self, case_id: uuid.UUID) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            case = await conn.fetchrow("SELECT * FROM cases WHERE id = $1", case_id)
            if not case:
                return None
            return await self._assemble_case(conn, case)

    async def _assemble_case(self, conn, case_row: asyncpg.Record) -> Dict[str, Any]:
        case_id = case_row["id"]
        sanctions = await conn.fetch(
            "SELECT * FROM case_sanctions WHERE case_id = $1 ORDER BY created_at ASC",
            case_id,
        )
        events = await conn.fetch(
            "SELECT * FROM case_events WHERE case_id = $1 ORDER BY created_at ASC",
            case_id,
        )
        return {
            "case": dict(case_row),
            "sanctions": [dict(s) for s in sanctions],
            "events": [self._row(e) for e in events],
        }

    async def list_subject_cases(
        self,
        subject_type: str,
        subject_id: Union[str, int],
        status: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """List cases for a subject (most recent first)."""
        async with self.pool.acquire() as conn:
            query = "SELECT * FROM cases WHERE subject_type = $1::subject_type AND subject_id = $2"
            params: List[Any] = [subject_type, str(subject_id)]
            if status:
                query += f" AND status = ${len(params) + 1}::case_status"
                params.append(status)
            query += f" ORDER BY created_at DESC LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
            params.extend([limit, offset])
            rows = await conn.fetch(query, *params)
            return [dict(r) for r in rows]

    async def count_subject_cases(
        self, subject_type: str, subject_id: Union[str, int],
        status: Optional[str] = None,
    ) -> int:
        async with self.pool.acquire() as conn:
            query = "SELECT COUNT(*) FROM cases WHERE subject_type = $1::subject_type AND subject_id = $2"
            params: List[Any] = [subject_type, str(subject_id)]
            if status:
                query += f" AND status = ${len(params) + 1}::case_status"
                params.append(status)
            return await conn.fetchval(query, *params)

    async def list_scope_cases(
        self, scope_type: str, scope_id: Union[str, int],
        limit: int = 25, offset: int = 0,
    ) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM cases
                WHERE scope_type = $1::scope_type AND scope_id = $2
                ORDER BY created_at DESC LIMIT $3 OFFSET $4
                """,
                scope_type, str(scope_id), limit, offset,
            )
            return [dict(r) for r in rows]

    # ------------------------------------------------------- filtered browse
    @staticmethod
    def _case_filters(
        *,
        subject_type: Optional[str], subject_id: Optional[Union[str, int]],
        scope_type: Optional[str], scope_id: Optional[Union[str, int]],
        status: Optional[str], case_type: Optional[str], action: Optional[str],
        since: Optional[datetime], until: Optional[datetime],
        issuer_id: Optional[Union[str, int]] = None,
        appeal: Optional[str] = None,
    ) -> tuple:
        """Build the shared WHERE clauses + params for the case browser.

        Returns ``(conds: list[str], params: list)``. Each filter is optional so
        the same builder powers ``search_cases`` (paged rows) and
        ``count_cases`` (total) with identical semantics.
        """
        conds: List[str] = []
        params: List[Any] = []

        if subject_type is not None and subject_id is not None:
            params.append(subject_type)
            st = len(params)
            params.append(str(subject_id))
            si = len(params)
            conds.append(f"c.subject_type = ${st}::subject_type AND c.subject_id = ${si}")
        if scope_type is not None and scope_id is not None:
            params.append(scope_type)
            sct = len(params)
            params.append(str(scope_id))
            sci = len(params)
            conds.append(f"c.scope_type = ${sct}::scope_type AND c.scope_id = ${sci}")
        if status:
            params.append(status)
            conds.append(f"c.status = ${len(params)}::case_status")
        if case_type:
            params.append(case_type)
            conds.append(f"c.type = ${len(params)}::case_type")
        if action:
            params.append(action)
            conds.append(
                "EXISTS (SELECT 1 FROM case_sanctions s "
                f"WHERE s.case_id = c.id AND s.action = ${len(params)}::sanction_action)"
            )
        if since is not None:
            params.append(since)
            conds.append(f"c.created_at >= ${len(params)}")
        if until is not None:
            params.append(until)
            conds.append(f"c.created_at <= ${len(params)}")
        if issuer_id is not None:
            # A moderator's own cases: opened by them or carrying a sanction of theirs.
            params.append(str(issuer_id))
            n = len(params)
            conds.append(
                f"(c.issuer_id = ${n} OR EXISTS (SELECT 1 FROM case_sanctions s "
                f"WHERE s.case_id = c.id AND s.issued_by_id = ${n}))"
            )
        if appeal:
            params.append(appeal)
            conds.append(f"{_APPEAL_STATUS_SQL} = ${len(params)}")

        return conds, params

    async def search_cases(
        self,
        *,
        subject_type: Optional[str] = None,
        subject_id: Optional[Union[str, int]] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[Union[str, int]] = None,
        status: Optional[str] = None,
        case_type: Optional[str] = None,
        action: Optional[str] = None,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        limit: int = 6,
        offset: int = 0,
        issuer_id: Optional[Union[str, int]] = None,
        appeal: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Filtered, paginated case listing (most recent first).

        Each row carries computed helpers used by the browser UI: ``actions``
        (distinct sanction actions on the case), ``has_active`` (whether any
        sanction is currently active) and ``appeal_status`` (its latest appeal,
        ``None`` without one). One query, no N+1.
        """
        conds, params = self._case_filters(
            subject_type=subject_type, subject_id=subject_id,
            scope_type=scope_type, scope_id=scope_id, status=status,
            case_type=case_type, action=action, since=since, until=until,
            issuer_id=issuer_id, appeal=appeal,
        )
        where_sql = (" WHERE " + " AND ".join(conds)) if conds else ""
        params.append(limit)
        lim = len(params)
        params.append(offset)
        off = len(params)
        query = f"""
            SELECT c.*,
              COALESCE((SELECT array_agg(DISTINCT s.action::text)
                        FROM case_sanctions s WHERE s.case_id = c.id), '{{}}') AS actions,
              EXISTS(SELECT 1 FROM case_sanctions s
                     WHERE s.case_id = c.id AND s.status = 'active'::sanction_status) AS has_active,
              {_APPEAL_STATUS_SQL} AS appeal_status
            FROM cases c
            {where_sql}
            ORDER BY c.created_at DESC
            LIMIT ${lim} OFFSET ${off}
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(query, *params)
            return [dict(r) for r in rows]

    async def count_cases(
        self,
        *,
        subject_type: Optional[str] = None,
        subject_id: Optional[Union[str, int]] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[Union[str, int]] = None,
        status: Optional[str] = None,
        case_type: Optional[str] = None,
        action: Optional[str] = None,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        issuer_id: Optional[Union[str, int]] = None,
        appeal: Optional[str] = None,
    ) -> int:
        """Total number of cases matching the same filters as ``search_cases``."""
        conds, params = self._case_filters(
            subject_type=subject_type, subject_id=subject_id,
            scope_type=scope_type, scope_id=scope_id, status=status,
            case_type=case_type, action=action, since=since, until=until,
            issuer_id=issuer_id, appeal=appeal,
        )
        where_sql = (" WHERE " + " AND ".join(conds)) if conds else ""
        query = f"SELECT COUNT(*) FROM cases c{where_sql}"
        async with self.pool.acquire() as conn:
            return await conn.fetchval(query, *params)

    async def list_subject_scopes(
        self, subject_type: str, subject_id: Union[str, int],
    ) -> List[Dict[str, Any]]:
        """Distinct scopes a subject has cases in, with per-scope counts.

        Powers the "filter by server" picker of the personal cases browser.
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT scope_type, scope_id, COUNT(*) AS count
                FROM cases
                WHERE subject_type = $1::subject_type AND subject_id = $2
                GROUP BY scope_type, scope_id
                ORDER BY count DESC
                """,
                subject_type, str(subject_id),
            )
            return [dict(r) for r in rows]

    # --------------------------------------------------------------- mutators
    async def update_case_reason(self, case_id: uuid.UUID, reason: str) -> bool:
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "UPDATE cases SET reason = $1, updated_at = now() WHERE id = $2",
                reason, case_id,
            )
            return result == "UPDATE 1"

    async def add_sanction(
        self,
        case_id: uuid.UUID,
        action: str,
        issued_by_type: str,
        issued_by_id: Optional[Union[str, int]],
        expires_at: Optional[datetime] = None,
        note: Optional[str] = None,
    ) -> Optional[uuid.UUID]:
        """Add a sanction to an existing case, then recompute status."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                sanction_id = await self._insert_sanction(
                    conn, case_id, action, issued_by_type,
                    str(issued_by_id) if issued_by_id is not None else None,
                    expires_at, note,
                )
                await conn.execute("UPDATE cases SET updated_at = now() WHERE id = $1", case_id)
                await self._recompute_status(conn, case_id, StatusTrigger.SYSTEM)
            return sanction_id

    async def extend_sanction_expiry(
        self, sanction_id: Union[str, uuid.UUID], expires_at: datetime,
    ) -> bool:
        """Push an ACTIVE sanction's ``expires_at`` later (never earlier)."""
        sid = sanction_id if isinstance(sanction_id, uuid.UUID) else uuid.UUID(str(sanction_id))
        async with self.pool.acquire() as conn:
            res = await conn.execute(
                "UPDATE case_sanctions SET expires_at = $2 "
                "WHERE id = $1 AND status = 'active'::sanction_status "
                "AND (expires_at IS NULL OR expires_at < $2)",
                sid, expires_at)
        return res.endswith(" 1")

    async def set_sanction_expiry(
        self, sanction_id: Union[str, uuid.UUID], expires_at: Optional[datetime],
    ) -> bool:
        """Give an ACTIVE sanction another end, or none. ``False`` when it is over."""
        sid = sanction_id if isinstance(sanction_id, uuid.UUID) else uuid.UUID(str(sanction_id))
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                case_id = await conn.fetchval(
                    "UPDATE case_sanctions SET expires_at = $2 "
                    "WHERE id = $1 AND status = 'active'::sanction_status RETURNING case_id",
                    sid, expires_at)
                if case_id is None:
                    return False
                await conn.execute("UPDATE cases SET updated_at = now() WHERE id = $1", case_id)
        return True

    async def revoke_sanction(
        self,
        sanction_id: uuid.UUID,
        by_type: str,
        by_id: Optional[Union[str, int]],
    ) -> bool:
        """Revoke an active sanction, log the event and recompute case status."""
        by_id = str(by_id) if by_id is not None else None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    UPDATE case_sanctions
                    SET status = 'revoked'::sanction_status,
                        revoked_at = now(),
                        revoked_by_type = $2::issuer_type,
                        revoked_by_id = $3
                    WHERE id = $1 AND status = 'active'::sanction_status
                    RETURNING case_id, action
                    """,
                    sanction_id, by_type, by_id,
                )
                if not row:
                    return False
                case_id = row["case_id"]
                await self._insert_event(
                    conn, case_id, EventType.SANCTION_REVOKED.value,
                    author_type=self._issuer_to_author(by_type),
                    author_id=by_id,
                    payload={"sanction_id": str(sanction_id), "by_type": by_type, "by_id": by_id},
                )
                await conn.execute("UPDATE cases SET updated_at = now() WHERE id = $1", case_id)
                await self._recompute_status(conn, case_id, StatusTrigger.REVOCATION)
                return True

    async def add_event(
        self,
        case_id: uuid.UUID,
        event_type: str,
        *,
        author_type: Optional[str] = None,
        author_id: Optional[Union[str, int]] = None,
        content: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> uuid.UUID:
        """Add a timeline event (comment / note / evidence / …)."""
        async with self.pool.acquire() as conn:
            event_id = await self._insert_event(
                conn, case_id, event_type,
                author_type=author_type, author_id=author_id,
                content=content, payload=payload,
            )
            await conn.execute("UPDATE cases SET updated_at = now() WHERE id = $1", case_id)
            return event_id

    async def remove_case_evidence(
        self,
        case_id: uuid.UUID,
        by_type: str,
        by_id: Optional[Union[str, int]],
    ) -> int:
        """Delete the proofs of a case. The timeline keeps who removed them.

        Returns how many were removed.
        """
        by_id = str(by_id) if by_id is not None else None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                rows = await conn.fetch(
                    "DELETE FROM case_events WHERE case_id = $1 "
                    "AND type = 'evidence'::event_type RETURNING id",
                    case_id,
                )
                if not rows:
                    return 0
                await self._insert_event(
                    conn, case_id, EventType.NOTE.value,
                    author_type=self._issuer_to_author(by_type),
                    author_id=by_id,
                    payload={"evidence_removed": len(rows)},
                )
                await conn.execute("UPDATE cases SET updated_at = now() WHERE id = $1", case_id)
                return len(rows)

    async def set_status_manual(
        self,
        case_id: uuid.UUID,
        status: str,
        author_type: str,
        author_id: Optional[Union[str, int]],
    ) -> bool:
        """Manually open/close a case. Locks the status against auto-recompute."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                current = await conn.fetchrow(
                    "SELECT status FROM cases WHERE id = $1", case_id
                )
                if not current:
                    return False
                old = current["status"]
                if old == status:
                    # Still lock it, but no transition event.
                    await conn.execute(
                        "UPDATE cases SET status_locked = TRUE, updated_at = now() WHERE id = $1",
                        case_id,
                    )
                    return True
                await conn.execute(
                    """
                    UPDATE cases
                    SET status = $2::case_status, status_locked = TRUE, updated_at = now()
                    WHERE id = $1
                    """,
                    case_id, status,
                )
                await self._insert_event(
                    conn, case_id, EventType.STATUS_CHANGE.value,
                    author_type=self._issuer_to_author(author_type),
                    author_id=str(author_id) if author_id is not None else None,
                    payload={"from": old, "to": status, "trigger": StatusTrigger.MANUAL.value},
                )
                return True

    async def _recompute_status(self, conn, case_id: uuid.UUID, trigger: StatusTrigger):
        """Re-derive case status from its active sanctions.

        Respects a manual ``status_locked`` override: a locked case is never
        auto-reopened/closed by sanction lifecycle changes.
        """
        case = await conn.fetchrow(
            "SELECT status, status_locked FROM cases WHERE id = $1", case_id
        )
        if not case or case["status_locked"]:
            return
        active = await conn.fetchval(
            "SELECT COUNT(*) FROM case_sanctions WHERE case_id = $1 AND status = 'active'::sanction_status",
            case_id,
        )
        new_status = CaseStatus.OPEN.value if active > 0 else CaseStatus.CLOSED.value
        if new_status == case["status"]:
            return
        await conn.execute(
            "UPDATE cases SET status = $2::case_status, updated_at = now() WHERE id = $1",
            case_id, new_status,
        )
        await self._insert_event(
            conn, case_id, EventType.STATUS_CHANGE.value,
            author_type="system", author_id=None,
            payload={"from": case["status"], "to": new_status, "trigger": trigger.value},
        )

    # ----------------------------------------------------------- expiry job
    async def expire_due_sanctions(self) -> List[Dict[str, Any]]:
        """Expire temporary sanctions whose ``expires_at`` has passed.

        Returns the list of expired sanctions (each a dict with ``action``,
        ``expires_at``, ``case_type``, ``reference``, ``subject_type``,
        ``subject_id``, ``scope_type`` and ``scope_id``) so the caller can
        reverse the matching Discord action (e.g. unban a temporary ban) and
        notify the subject. Each expiry logs an event and recomputes the parent
        case status.
        """
        expired: List[Dict[str, Any]] = []
        async with self.pool.acquire() as conn:
            due = await conn.fetch(
                """
                SELECT s.id, s.case_id, s.action, s.expires_at,
                       c.type AS case_type, c.reference, c.subject_type, c.subject_id,
                       c.scope_type, c.scope_id
                FROM case_sanctions s
                JOIN cases c ON c.id = s.case_id
                WHERE s.status = 'active'::sanction_status
                  AND s.expires_at IS NOT NULL AND s.expires_at <= now()
                """
            )
            for row in due:
                async with conn.transaction():
                    updated = await conn.execute(
                        """
                        UPDATE case_sanctions
                        SET status = 'expired'::sanction_status
                        WHERE id = $1 AND status = 'active'::sanction_status
                        """,
                        row["id"],
                    )
                    if updated != "UPDATE 1":
                        continue
                    await self._insert_event(
                        conn, row["case_id"], EventType.SANCTION_EXPIRED.value,
                        author_type="system", author_id=None,
                        payload={"sanction_id": str(row["id"]), "action": row["action"]},
                    )
                    await self._recompute_status(conn, row["case_id"], StatusTrigger.EXPIRATION)
                    expired.append(dict(row))
            if expired:
                logger.info("[Cases] Expired %d sanction(s)", len(expired))
            return expired

    # ------------------------------------------------------ source linking
    async def find_open_case(
        self,
        subject_type: str,
        subject_id: Union[str, int],
        case_type: str,
        scope_type: str,
        scope_id: Optional[Union[str, int]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Most recent OPEN case for a (subject, type, scope), or None.

        Used by the case service to append a sanction to an existing folder
        instead of opening a duplicate.
        """
        async with self.pool.acquire() as conn:
            query = """
                SELECT * FROM cases
                WHERE subject_type = $1::subject_type AND subject_id = $2
                  AND type = $3::case_type
                  AND scope_type = $4::scope_type
                  AND status = 'open'::case_status
            """
            params: List[Any] = [subject_type, str(subject_id), case_type, scope_type]
            if scope_id is None:
                query += " AND scope_id IS NULL"
            else:
                query += f" AND scope_id = ${len(params) + 1}"
                params.append(str(scope_id))
            query += " ORDER BY created_at DESC LIMIT 1"
            row = await conn.fetchrow(query, *params)
            return dict(row) if row else None

    async def revoke_active_sanctions_for(
        self,
        subject_type: str,
        subject_id: Union[str, int],
        case_type: str,
        scope_type: str,
        scope_id: Optional[Union[str, int]],
        action: str,
        by_type: str,
        by_id: Optional[Union[str, int]],
    ) -> int:
        """Revoke every active sanction of ``action`` for a subject's matching
        open case(s). Returns the number revoked. Used for lifts (unban, etc.)."""
        by_id = str(by_id) if by_id is not None else None
        async with self.pool.acquire() as conn:
            query = """
                SELECT s.id FROM case_sanctions s
                JOIN cases c ON c.id = s.case_id
                WHERE c.subject_type = $1::subject_type AND c.subject_id = $2
                  AND c.type = $3::case_type AND c.scope_type = $4::scope_type
                  AND s.action = $5::sanction_action
                  AND s.status = 'active'::sanction_status
            """
            params: List[Any] = [subject_type, str(subject_id), case_type, scope_type, action]
            if scope_id is None:
                query += " AND c.scope_id IS NULL"
            else:
                query += f" AND c.scope_id = ${len(params) + 1}"
                params.append(str(scope_id))
            rows = await conn.fetch(query, *params)

        count = 0
        for row in rows:
            if await self.revoke_sanction(row["id"], by_type, by_id):
                count += 1
        return count

    # ----------------------------------------------------------- queries
    async def list_active_bans(
        self,
        guild_id: Union[str, int],
        *,
        subject_id: Union[str, int, None] = None,
        temporary_only: bool = False,
        exclude_sanction_id: Union[str, uuid.UUID, None] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Users a server holds banned, one row per user, soonest end first.

        Each row is ``{"subject_id", "reference", "expires_at"}``; a user with a
        permanent ban sanction has ``expires_at`` None, whatever else they carry,
        and is left out with ``temporary_only``. Several bans on one user: the
        longest wins.
        """
        query = """
            SELECT c.subject_id,
                   (array_agg(c.reference ORDER BY s.expires_at DESC NULLS FIRST))[1]
                       AS reference,
                   CASE WHEN bool_or(s.expires_at IS NULL) THEN NULL
                        ELSE max(s.expires_at) END AS expires_at
            FROM case_sanctions s
            JOIN cases c ON c.id = s.case_id
            WHERE c.type = 'guild'::case_type
              AND c.scope_type = 'discord_guild'::scope_type AND c.scope_id = $1
              AND c.subject_type = 'discord_user'::subject_type
              AND s.action = 'ban'::sanction_action
              AND s.status = 'active'::sanction_status
        """
        params: List[Any] = [str(guild_id)]
        if subject_id is not None:
            params.append(str(subject_id))
            query += f" AND c.subject_id = ${len(params)}"
        if exclude_sanction_id is not None:
            params.append(exclude_sanction_id if isinstance(exclude_sanction_id, uuid.UUID)
                          else uuid.UUID(str(exclude_sanction_id)))
            query += f" AND s.id <> ${len(params)}"
        query += " GROUP BY c.subject_id"
        if temporary_only:
            query += " HAVING NOT bool_or(s.expires_at IS NULL)"
        params.append(limit)
        query += f" ORDER BY expires_at NULLS LAST LIMIT ${len(params)}"
        async with self.pool.acquire() as conn:
            return [dict(row) for row in await conn.fetch(query, *params)]

    async def has_active_sanction(
        self,
        subject_type: str,
        subject_id: Union[str, int],
        *,
        case_type: Optional[str] = None,
        action: Optional[str] = None,
    ) -> bool:
        """Whether a subject currently has an active sanction matching filters."""
        async with self.pool.acquire() as conn:
            query = """
                SELECT EXISTS(
                    SELECT 1 FROM case_sanctions s
                    JOIN cases c ON c.id = s.case_id
                    WHERE c.subject_type = $1::subject_type
                      AND c.subject_id = $2
                      AND s.status = 'active'::sanction_status
                      AND (s.expires_at IS NULL OR s.expires_at > now())
            """
            params: List[Any] = [subject_type, str(subject_id)]
            if case_type:
                query += f" AND c.type = ${len(params) + 1}::case_type"
                params.append(case_type)
            if action:
                query += f" AND s.action = ${len(params) + 1}::sanction_action"
                params.append(action)
            query += ")"
            return await conn.fetchval(query, *params)

    async def list_group_cases(
        self, group_id: Union[str, uuid.UUID]
    ) -> List[Dict[str, Any]]:
        """Every case sharing a ``group_id``, with its sanctions.

        A single infraction usually spans several cases — the offending user
        *and* their server — linked by one group. The group is what the subject
        is notified about and what staff commands act on as a whole.
        """
        if isinstance(group_id, str):
            group_id = uuid.UUID(group_id)
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM cases WHERE group_id = $1 ORDER BY created_at",
                group_id,
            )
            out: List[Dict[str, Any]] = []
            for row in rows:
                sanctions = await conn.fetch(
                    "SELECT * FROM case_sanctions WHERE case_id = $1 ORDER BY created_at",
                    row["id"],
                )
                case = dict(row)
                case["sanctions"] = [dict(s) for s in sanctions]
                out.append(case)
        return out

    async def get_case_group_id(
        self, reference: str
    ) -> Optional[uuid.UUID]:
        """Group of the case behind a public reference (``None`` if ungrouped)."""
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT group_id FROM cases WHERE reference = $1", reference.upper()
            )

    async def list_active_global_actions(
        self,
        subject_type: str,
        subject_id: Union[str, int],
    ) -> List[Dict[str, Any]]:
        """Sanctions currently active on a subject's *global* cases.

        Feeds ``utils.global_sanctions``: the Moddy-team sanction level of a
        user or a server is derived from these actions (``warn`` / ``restrict``
        / ``ban``), never from an attribute.

        Each item is ``{"action": str, "expires_at": datetime | None}`` —
        global sanctions may be temporary, and the caller uses the soonest
        expiry to bound how long it caches the resolved level.
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT s.action::text AS action, s.expires_at
                FROM case_sanctions s
                JOIN cases c ON c.id = s.case_id
                WHERE c.subject_type = $1::subject_type
                  AND c.subject_id = $2
                  AND c.type = 'global'::case_type
                  AND s.status = 'active'::sanction_status
                  AND (s.expires_at IS NULL OR s.expires_at > now())
                """,
                subject_type, str(subject_id),
            )
        return [{"action": r["action"], "expires_at": r["expires_at"]} for r in rows]

    async def latest_global_group(self, subject_id: Union[str, int], *,
                                  prefer: str = "discord_user") -> Optional[str]:
        """Group of the latest Moddy-team sanction of a user or a server.

        Active ones first. An id belongs to one or the other, ``prefer`` only
        breaks a tie that should not happen.
        """
        async with self.pool.acquire() as conn:
            group_id = await conn.fetchval(
                """
                SELECT c.group_id FROM cases c
                WHERE c.subject_id = $1 AND c.type = 'global'::case_type
                  AND c.group_id IS NOT NULL
                ORDER BY EXISTS (
                    SELECT 1 FROM case_sanctions s
                    WHERE s.case_id = c.id AND s.status = 'active'::sanction_status
                      AND (s.expires_at IS NULL OR s.expires_at > now())
                ) DESC, (c.subject_type::text = $2) DESC, c.created_at DESC
                LIMIT 1
                """,
                str(subject_id), prefer,
            )
        return str(group_id) if group_id else None

    async def migrate_legacy_blacklist_attributes(self) -> int:
        """One-shot migration of the legacy ``BLACKLISTED`` attribute to cases.

        Global sanctions used to be stored as a ``BLACKLISTED`` attribute on
        ``users`` / ``guilds``. They now live entirely in the cases system, so
        every remaining attribute is converted into a global ``ban`` case
        (suspension) and then dropped. Idempotent: a subject that already has
        an active global ban only loses the attribute.

        Returns the number of subjects migrated.
        """
        migrated = 0
        for table, column, subject_type in (
            ("users", "user_id", "discord_user"),
            ("guilds", "guild_id", "discord_guild"),
        ):
            try:
                async with self.pool.acquire() as conn:
                    rows = await conn.fetch(
                        f"SELECT {column} AS subject_id FROM {table} "
                        "WHERE attributes ? 'BLACKLISTED'"
                    )
            except Exception as exc:
                logger.error("Legacy blacklist migration: read failed on %s: %s", table, exc)
                continue

            for row in rows:
                subject_id = row["subject_id"]
                try:
                    already = await self.has_active_sanction(
                        subject_type, subject_id, case_type='global', action='ban',
                    )
                    if not already:
                        await self.create_case(
                            case_type='global',
                            subject_type=subject_type,
                            subject_id=subject_id,
                            issuer_type='system',
                            issuer_id=None,
                            scope_type='platform',
                            scope_id=None,
                            reason="Migrated from the legacy BLACKLISTED attribute.",
                            action='ban',
                        )
                        migrated += 1
                    async with self.pool.acquire() as conn:
                        await conn.execute(
                            f"UPDATE {table} SET attributes = attributes - 'BLACKLISTED' "
                            f"WHERE {column} = $1",
                            subject_id,
                        )
                except Exception as exc:
                    logger.error(
                        "Legacy blacklist migration failed for %s %s: %s",
                        subject_type, subject_id, exc,
                    )

        if migrated:
            logger.info("Legacy blacklist migration: %s subject(s) converted to global cases", migrated)
        return migrated

    async def list_automod_evidence_message_ids(
        self,
        subject_id: Union[str, int],
        guild_id: Union[str, int],
        limit: int = 25,
    ) -> List[Dict[str, Any]]:
        """Message ids already moderated by automod for a subject in a guild.

        Reads ``evidence`` events tagged ``payload.source = 'automod'`` on the
        subject's guild cases. Feeds nano's ``messages_deja_moderes`` so it never
        re-sanctions the current message for conduct already actioned earlier.
        Each item: ``{"id": <message_id>, "extrait": <short content>}``.
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT e.payload, e.content, e.created_at
                FROM case_events e
                JOIN cases c ON c.id = e.case_id
                WHERE c.subject_type = 'discord_user'::subject_type
                  AND c.subject_id = $1
                  AND c.scope_type = 'discord_guild'::scope_type
                  AND c.scope_id = $2
                  AND e.type = 'evidence'::event_type
                  AND e.payload ->> 'source' = 'automod'
                  AND e.payload ->> 'message_id' IS NOT NULL
                  -- A sanction whose appeal was ACCEPTED was a false positive:
                  -- drop its message so it never counts as "already moderated".
                  AND NOT EXISTS (
                      SELECT 1 FROM case_appeals ap
                      JOIN case_sanctions s2 ON s2.id = ap.sanction_id
                      WHERE s2.case_id = c.id AND ap.status = 'accepted'
                  )
                ORDER BY e.created_at DESC
                LIMIT $3
                """,
                str(subject_id), str(guild_id), limit,
            )
        out: List[Dict[str, Any]] = []
        for r in rows:
            payload = self._parse_jsonb(r["payload"]) if r["payload"] else {}
            mid = payload.get("message_id")
            if not mid:
                continue
            out.append({"id": str(mid), "extrait": (payload.get("extrait") or "")[:120]})
        return out

    # Fallback gravity when a manual sanction carries no automod evidence to
    # read a gravity from (the barème still needs one to weigh recidivism).
    _GRAVITE_PAR_ACTION = {"warn": "basse", "mute": "moyenne", "ban": "haute"}

    async def list_member_sanctions(
        self,
        guild_id: Union[str, int],
        user_id: Union[str, int],
        *,
        since: Optional[datetime] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Recidivism input for the automod barème (session 2).

        Returns the member's guild sanctions since ``since`` as dicts
        ``{action, categorie, gravite, date, source_fiabilite}``. ``categorie`` /
        ``gravite`` come from the automod evidence event (else derived from the
        action); ``source_fiabilite`` is derived from the issuer + the appeal
        state so the barème can weight each past sanction:

        * automod sanction, appeal **accepted** → ``automod_appel_accepte`` (a
          proven false positive; the barème weights it 0).
        * automod sanction, appeal **refused**  → ``automod_confirme`` (a human
          confirmed it; weighted above a plain automod sanction).
        * automod sanction, no ruling           → ``automod``.
        * human-issued sanction                 → ``manuel``.
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT s.id, s.action::text AS action, s.created_at,
                       s.issued_by_type::text AS issued_by_type,
                       (SELECT e.payload FROM case_events e
                          WHERE e.case_id = c.id AND e.type = 'evidence'::event_type
                            AND e.payload ->> 'source' = 'automod'
                          ORDER BY e.created_at ASC LIMIT 1) AS evidence,
                       (SELECT a.status FROM case_appeals a
                          WHERE a.sanction_id = s.id
                          ORDER BY a.created_at DESC LIMIT 1) AS appeal_status
                FROM case_sanctions s
                JOIN cases c ON c.id = s.case_id
                WHERE c.subject_type = 'discord_user'::subject_type
                  AND c.subject_id = $1
                  AND c.scope_type = 'discord_guild'::scope_type
                  AND c.scope_id = $2
                  AND c.type = 'guild'::case_type
                  AND ($3::timestamptz IS NULL OR s.created_at >= $3)
                ORDER BY s.created_at DESC
                LIMIT $4
                """,
                str(user_id), str(guild_id), since, limit,
            )

        out: List[Dict[str, Any]] = []
        for r in rows:
            evidence = self._parse_jsonb(r["evidence"]) if r["evidence"] else {}
            action = r["action"]
            categorie = (evidence.get("categorie") or "") if evidence else ""
            gravite = (evidence.get("gravite") if evidence else None) \
                or self._GRAVITE_PAR_ACTION.get(action, "moyenne")
            out.append({
                "action": action,
                "categorie": categorie,
                "gravite": gravite,
                "date": r["created_at"],
                "source_fiabilite": self._derive_source_fiabilite(
                    r["issued_by_type"], r["appeal_status"]),
            })
        return out

    @staticmethod
    def _derive_source_fiabilite(issued_by_type: Optional[str],
                                 appeal_status: Optional[str]) -> str:
        """Map (issuer, appeal state) onto a barème reliability weight key."""
        if issued_by_type == "automod":
            if appeal_status == "accepted":
                return "automod_appel_accepte"
            if appeal_status == "refused":
                return "automod_confirme"
            return "automod"
        if issued_by_type in ("discord_user", "moddy_staff"):
            return "manuel"
        return "automod"

    async def get_active_subject_sanctions(
        self, subject_type: str, subject_id: Union[str, int],
        case_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """All active sanctions for a subject (joined with their case)."""
        async with self.pool.acquire() as conn:
            query = """
                SELECT s.*, c.reference, c.type AS case_type
                FROM case_sanctions s
                JOIN cases c ON c.id = s.case_id
                WHERE c.subject_type = $1::subject_type AND c.subject_id = $2
                  AND s.status = 'active'::sanction_status
            """
            params: List[Any] = [subject_type, str(subject_id)]
            if case_type:
                query += f" AND c.type = ${len(params) + 1}::case_type"
                params.append(case_type)
            query += " ORDER BY s.created_at DESC"
            rows = await conn.fetch(query, *params)
            return [dict(r) for r in rows]
