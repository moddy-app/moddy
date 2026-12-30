"""What is taken over from Manage for tickets and recruitment.

``legacy_transcripts`` holds the HTML transcripts of the tickets Manage closed,
compressed (``utils/compression.py``). The other methods write rows with the
dates they had on Manage, which the live repositories do not take.
See docs/integration/TICKETS_INTEGRATION.md.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from utils.compression import compress, decompress

#: Namespace of the application ids: the same Manage application, the same row.
_APPLICATIONS = uuid.UUID("7b1f3a52-6a0e-4f43-9a34-2b6d0c4e8a11")


class LegacyTranscriptRepository:
    async def has_legacy_transcript(self, guild_id: int, kind: str, manage_id: int) -> bool:
        async with self.pool.acquire() as conn:
            return bool(await conn.fetchval(
                "SELECT 1 FROM legacy_transcripts "
                "WHERE guild_id = $1 AND kind = $2 AND manage_id = $3",
                guild_id, kind, manage_id))

    async def save_legacy_transcript(
        self, *, guild_id: int, kind: str, manage_id: int, html: str,
        number: Optional[int] = None, channel_id: Optional[int] = None,
        channel_name: Optional[str] = None, user_id: Optional[int] = None,
        category_label: Optional[str] = None, claimed_by: Optional[int] = None,
        closed_by: Optional[int] = None, opened_at: Optional[datetime] = None,
        closed_at: Optional[datetime] = None,
    ) -> None:
        raw = html.encode("utf-8")
        payload, codec = compress(raw)
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO legacy_transcripts (
                    guild_id, kind, manage_id, number, channel_id, channel_name,
                    user_id, category_label, claimed_by, closed_by, opened_at,
                    closed_at, codec, payload, payload_size)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
                ON CONFLICT (guild_id, kind, manage_id) DO NOTHING
                """,
                guild_id, kind, manage_id, number, channel_id, channel_name, user_id,
                category_label, claimed_by, closed_by, opened_at, closed_at, codec,
                payload, len(raw))

    async def get_legacy_transcript(self, guild_id: int, kind: str,
                                    manage_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM legacy_transcripts "
                "WHERE guild_id = $1 AND kind = $2 AND manage_id = $3",
                guild_id, kind, manage_id)
        if row is None:
            return None
        out = dict(row)
        out["html"] = decompress(out.pop("payload"), out["codec"]).decode("utf-8")
        return out

    async def set_imported_ticket_date(self, channel_id: int, opened_at: datetime) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("UPDATE tickets SET opened_at = $2 WHERE channel_id = $1",
                               channel_id, opened_at)

    async def import_recruitment_application(self, guild_id: int,
                                             row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Insert one application from Manage; None when it is already there (or
        the member already has an open one for this position)."""
        async with self.pool.acquire() as conn:
            stored = await conn.fetchrow(
                """
                INSERT INTO recruitment_applications (
                    id, guild_id, user_id, position_id, status, form, decided_by,
                    decided_at, submitted_at, created_at)
                VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7,$8,$9,COALESCE($9, now()))
                ON CONFLICT DO NOTHING
                RETURNING *
                """,
                uuid.uuid5(_APPLICATIONS, f"{guild_id}:{row['manage_id']}"), guild_id,
                row["user_id"], row["position_id"], row["status"], json.dumps(row["form"]),
                row["decided_by"], row["decided_at"], row["submitted_at"])
        if stored is None:
            return None
        return {**dict(stored), "form": row["form"]}
