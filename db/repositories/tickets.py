"""
Tickets repository — the live state of every ticket channel.

The *configuration* of the Tickets module (panels, categories, permissions)
lives in ``guilds.data.modules.tickets`` like every other module. This table
holds the opposite half: one row per ticket **channel** that exists in Discord,
which is what every runtime action needs to resolve.

``channel_id`` is UNIQUE, and it is the only lookup key the runtime uses: a
ticket action always happens *inside* the ticket channel, so the channel id is
the ticket's identity. That is also why the ticket control buttons can use
static custom_ids (see ``utils/ticket_views.py``).

``number`` is a per-guild counter (``UNIQUE (guild_id, number)``) used in
channel names and references — humans say "ticket 42", not a snowflake.

``close_request_to_staff`` is the direction of a pending close request: a
member asking the staff to close (``TRUE``) or the staff offering the closure to
the opener (``FALSE``). It is stored because who may answer the card depends on
it, and the card is answered long after the request was made.

``claimed_by`` is who is currently handling the ticket (the claim system);
``pre_escalation_claim`` is where that value is parked while the ticket is
escalated, so cancelling an escalation restores the claim it interrupted.

See docs/features/TICKETS.md.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger('moddy.database')

STATUS_OPEN = "open"
STATUS_CLOSED = "closed"
STATUSES = (STATUS_OPEN, STATUS_CLOSED)

# How many times ``create_ticket`` retries when two members open a ticket at the
# exact same moment and land on the same ``number``.
_NUMBER_RETRIES = 5


def _parse_info(value) -> Dict[str, Any]:
    """``participant_info``: asyncpg hands JSONB over as text."""
    if isinstance(value, str):
        value = json.loads(value)
    return value or {}


def _row_to_dict(row) -> Dict[str, Any]:
    """Convert an asyncpg Record into a plain ticket dict."""
    return {
        "id": row["id"],
        "guild_id": row["guild_id"],
        "channel_id": row["channel_id"],
        "panel_id": row["panel_id"],
        "category_id": row["category_id"],
        "number": row["number"],
        "owner_id": row["owner_id"],
        "status": row["status"],
        "escalated": row["escalated"],
        "staff_thread_id": row["staff_thread_id"],
        "participants": list(row["participants"] or []),
        "participant_roles": list(row["participant_roles"] or []),
        "dm_participants": list(row["dm_participants"] or []),
        "participant_info": _parse_info(row["participant_info"]),
        "close_requested_by": row["close_requested_by"],
        "close_request_reason": row["close_request_reason"],
        "close_request_to_staff": row["close_request_to_staff"],
        "claimed_by": row["claimed_by"],
        "claimed_at": row["claimed_at"],
        "pre_escalation_claim": row["pre_escalation_claim"],
        "escalation_mute": row["escalation_mute"],
        "opened_at": row["opened_at"],
        "closed_at": row["closed_at"],
        "closed_by": row["closed_by"],
        "close_reason": row["close_reason"],
        "source": row["source"],
        "channel_guild_id": row["channel_guild_id"],
        "follow_up_since": row["follow_up_since"],
        "follow_up_count": row["follow_up_count"],
        "owner_left_at": row["owner_left_at"],
    }


class TicketsRepository:
    """CRUD for the ``tickets`` table."""

    # ------------------------------------------------------------------ #
    # Creation
    # ------------------------------------------------------------------ #

    async def next_ticket_number(self, guild_id: int) -> int:
        """The number the next ticket of this guild would get.

        Read *before* the channel is created so it can go straight into the
        channel name: renaming a channel afterwards would spend one of the two
        renames Discord allows per channel per 10 minutes, and a staffer's
        ``/ticket rename`` right after opening would then hang.

        It is a prediction, not a reservation — see ``create_ticket``.
        """
        async with self.pool.acquire() as conn:
            return (await conn.fetchval(
                "SELECT COALESCE(MAX(number), 0) + 1 FROM tickets WHERE guild_id = $1",
                guild_id) or 1)

    async def create_ticket(
        self,
        *,
        guild_id: int,
        channel_id: int,
        panel_id: str,
        category_id: str,
        owner_id: int,
        number: Optional[int] = None,
        source: str = "panel",
        channel_guild_id: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Insert a ticket row, allocating the next per-guild number.

        ``number`` is the value ``next_ticket_number`` predicted, so the channel
        could already be named with it. Two simultaneous opens can still collide
        on ``UNIQUE (guild_id, number)``; the insert then falls back to a fresh
        ``MAX(number) + 1`` and retries, which is cheaper and simpler than
        holding an advisory lock for what is a rare race. The channel name is
        left as it is in that case — a ticket named one off from its number
        beats a rename that may not go through for ten minutes.
        """
        async with self.pool.acquire() as conn:
            for attempt in range(_NUMBER_RETRIES):
                try:
                    if number is not None and attempt == 0:
                        row = await conn.fetchrow("""
                            INSERT INTO tickets (
                                guild_id, channel_id, panel_id, category_id,
                                number, owner_id, source, channel_guild_id
                            )
                            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                            RETURNING *
                        """, guild_id, channel_id, panel_id, category_id,
                             number, owner_id, source, channel_guild_id)
                    else:
                        row = await conn.fetchrow("""
                            INSERT INTO tickets (
                                guild_id, channel_id, panel_id, category_id,
                                number, owner_id, source, channel_guild_id
                            )
                            VALUES (
                                $1, $2, $3, $4,
                                (SELECT COALESCE(MAX(number), 0) + 1
                                   FROM tickets WHERE guild_id = $1),
                                $5, $6, $7
                            )
                            RETURNING *
                        """, guild_id, channel_id, panel_id, category_id, owner_id,
                             source, channel_guild_id)
                    return _row_to_dict(row) if row else None
                except Exception as e:  # asyncpg.UniqueViolationError and friends
                    if 'tickets_guild_number' in str(e) or 'unique' in str(e).lower():
                        continue
                    logger.error(f"[Tickets] Could not create ticket: {e}")
                    return None
        logger.error(f"[Tickets] Gave up allocating a number for guild {guild_id}")
        return None

    # ------------------------------------------------------------------ #
    # Reads
    # ------------------------------------------------------------------ #

    async def get_ticket_by_channel(self, channel_id: int) -> Optional[Dict[str, Any]]:
        """The ticket owning this channel, whatever its status."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM tickets WHERE channel_id = $1", channel_id)
            return _row_to_dict(row) if row else None

    async def get_ticket_by_number(self, guild_id: int, number: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM tickets WHERE guild_id = $1 AND number = $2",
                guild_id, number)
            return _row_to_dict(row) if row else None

    async def list_open_ticket_channels(self) -> List[int]:
        """Every open ticket's channel id — hydrates the service's cache.

        One query at boot instead of one per message forever.
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT channel_id FROM tickets WHERE status = $1", STATUS_OPEN)
        return [r['channel_id'] for r in rows]

    async def list_member_open_tickets(self, guild_id: int, user_id: int, *,
                                       owned_only: bool = False
                                       ) -> List[Dict[str, Any]]:
        """This member's open tickets in this guild.

        By default both the ones they opened and the ones they were added to —
        which is what "give them their access back" needs when they rejoin.
        ``owned_only`` narrows it to the ones they opened, which is what
        "should this ticket still be open?" needs when they leave: a ticket
        does not lose its point because a bystander left.
        """
        # Whoever was added to the channel is a member of the server it is in.
        clause = "guild_id = $1 AND owner_id = $2" if owned_only else \
                 "((guild_id = $1 AND owner_id = $2) OR " \
                 "(COALESCE(channel_guild_id, guild_id) = $1 AND $2 = ANY(participants)))"
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT * FROM tickets WHERE status = $3 "
                f"AND {clause} ORDER BY number",
                guild_id, user_id, STATUS_OPEN)
        return [_row_to_dict(r) for r in rows]

    async def list_user_modmails(self, user_id: int) -> List[Dict[str, Any]]:
        """The open modmails this user talks in, on every server, oldest first:
        the ones they opened and the ones they were added to by DM.

        Moddy opens one at a time, but an import from another bot may bring
        several: callers must cope with more than one.
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM tickets "
                "WHERE (owner_id = $1 OR $1 = ANY(dm_participants)) "
                "AND source = 'modmail' AND status = $2 ORDER BY opened_at",
                user_id, STATUS_OPEN)
        return [_row_to_dict(r) for r in rows]

    async def count_open_modmails(self, guild_id: int) -> int:
        """Open conversations by DM of this server, wherever their channel is."""
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT COUNT(*) FROM tickets WHERE guild_id = $1 "
                "AND source = 'modmail' AND status = $2", guild_id, STATUS_OPEN) or 0

    async def count_open_tickets(self, guild_id: int, owner_id: int,
                                 category_id: Optional[str] = None) -> int:
        """Open tickets a member owns — the per-category anti-spam limit."""
        async with self.pool.acquire() as conn:
            if category_id is None:
                return await conn.fetchval("""
                    SELECT COUNT(*) FROM tickets
                    WHERE guild_id = $1 AND owner_id = $2 AND status = 'open'
                """, guild_id, owner_id) or 0
            return await conn.fetchval("""
                SELECT COUNT(*) FROM tickets
                WHERE guild_id = $1 AND owner_id = $2 AND category_id = $3
                  AND status = 'open'
            """, guild_id, owner_id, category_id) or 0

    async def list_guild_tickets(self, guild_id: int, *, status: Optional[str] = None,
                                 limit: int = 50) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            if status:
                rows = await conn.fetch("""
                    SELECT * FROM tickets
                    WHERE guild_id = $1 AND status = $2
                    ORDER BY number DESC LIMIT $3
                """, guild_id, status, limit)
            else:
                rows = await conn.fetch("""
                    SELECT * FROM tickets WHERE guild_id = $1
                    ORDER BY number DESC LIMIT $2
                """, guild_id, limit)
            return [_row_to_dict(r) for r in rows]

    # ------------------------------------------------------------------ #
    # Updates
    # ------------------------------------------------------------------ #

    async def set_ticket_status(self, channel_id: int, status: str, *,
                                actor_id: Optional[int] = None,
                                reason: Optional[str] = None) -> None:
        """Close or reopen a ticket. Reopening clears the closure metadata."""
        if status not in STATUSES:
            raise ValueError(f"unknown ticket status: {status}")
        async with self.pool.acquire() as conn:
            if status == STATUS_CLOSED:
                await conn.execute("""
                    UPDATE tickets
                    SET status = 'closed', closed_at = now(), closed_by = $2,
                        close_reason = $3, close_requested_by = NULL,
                        close_request_reason = NULL,
                        close_request_to_staff = NULL, follow_up_since = NULL,
                        owner_left_at = NULL
                    WHERE channel_id = $1
                """, channel_id, actor_id, reason)
            else:
                await conn.execute("""
                    UPDATE tickets
                    SET status = 'open', closed_at = NULL, closed_by = NULL,
                        close_reason = NULL
                    WHERE channel_id = $1
                """, channel_id)

    async def set_close_request(self, channel_id: int, requester_id: Optional[int],
                                reason: Optional[str], *,
                                to_staff: Optional[bool] = None) -> None:
        """Record (or clear, with ``requester_id=None``) a pending close request.

        ``to_staff`` is the direction: ``True`` when a member asks the staff to
        close, ``False`` when the staff offers the closure to the opener. It is
        stored rather than recomputed because the buttons on the card are
        answered later — possibly after the requester's roles have changed, or
        after they left the server — and who may answer depends on which way
        the request points.
        """
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE tickets
                SET close_requested_by = $2, close_request_reason = $3,
                    close_request_to_staff = $4
                WHERE channel_id = $1
            """, channel_id, requester_id, reason,
                None if requester_id is None else to_staff)

    async def set_ticket_category(self, channel_id: int, panel_id: str,
                                  category_id: str) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE tickets SET panel_id = $2, category_id = $3
                WHERE channel_id = $1
            """, channel_id, panel_id, category_id)

    async def set_escalated(self, channel_id: int, escalated: bool, *,
                            mute_participants: bool = False) -> None:
        """Escalate or de-escalate, moving the claim out of the way and back.

        Escalating parks the current claim in ``pre_escalation_claim`` and
        clears it: an escalated ticket belongs to the responsibles, and the
        agent who had it must not keep the channel. De-escalating puts the same
        person back on it, so cancelling an escalation really does restore the
        state it interrupted instead of leaving the ticket unassigned.
        """
        async with self.pool.acquire() as conn:
            if escalated:
                await conn.execute("""
                    UPDATE tickets
                    SET escalated = TRUE, escalation_mute = $2,
                        pre_escalation_claim = COALESCE(pre_escalation_claim,
                                                        claimed_by),
                        claimed_by = NULL, claimed_at = NULL
                    WHERE channel_id = $1
                """, channel_id, mute_participants)
            else:
                await conn.execute("""
                    UPDATE tickets
                    SET escalated = FALSE, escalation_mute = FALSE,
                        claimed_by = COALESCE(claimed_by, pre_escalation_claim),
                        claimed_at = CASE
                            WHEN claimed_by IS NULL AND pre_escalation_claim IS NOT NULL
                            THEN now() ELSE claimed_at END,
                        pre_escalation_claim = NULL
                    WHERE channel_id = $1
                """, channel_id)

    async def set_ticket_claim(self, channel_id: int,
                               claimer_id: Optional[int]) -> None:
        """Assign the ticket to a staffer, or release it with ``None``.

        Named ``set_ticket_claim`` and not ``set_claim`` because every
        repository is mixed into one ``ModdyDatabase``: a plain ``set_claim``
        collided with ``AppealRepository.set_claim``, which sits earlier in the
        MRO and silently won. See ``tests/test_database_repositories.py``.
        """
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE tickets
                SET claimed_by = $2,
                    claimed_at = CASE WHEN $2::BIGINT IS NULL THEN NULL ELSE now() END
                WHERE channel_id = $1
            """, channel_id, claimer_id)

    # ------------------------------------------------------------------ #
    # Automatic follow-up (services/ticket_follow_up.py)
    # ------------------------------------------------------------------ #

    async def start_ticket_follow_up(self, channel_id: int, since=None) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE tickets SET follow_up_since = COALESCE($2::TIMESTAMPTZ, now()), "
                "follow_up_count = 0 WHERE channel_id = $1", channel_id, since)

    async def restart_ticket_follow_up(self, channel_id: int) -> None:
        """Wait from now, without counting an occurrence."""
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE tickets SET follow_up_since = now() "
                "WHERE channel_id = $1 AND follow_up_since IS NOT NULL", channel_id)

    async def stop_ticket_follow_up(self, channel_id: int) -> bool:
        """End the wait and the countdown of a departure. ``False`` when neither
        was running: somebody else ended it first."""
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                "UPDATE tickets SET follow_up_since = NULL, owner_left_at = NULL "
                "WHERE channel_id = $1 AND (follow_up_since IS NOT NULL "
                "OR owner_left_at IS NOT NULL) RETURNING TRUE",
                channel_id) or False

    async def advance_ticket_follow_up(self, channel_id: int, since) -> Optional[int]:
        """Count one occurrence and start the next wait. Returns the new count,
        or ``None`` when the wait that began at ``since`` is already over."""
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                "UPDATE tickets SET follow_up_since = now(), "
                "follow_up_count = follow_up_count + 1 "
                "WHERE channel_id = $1 AND status = 'open' AND follow_up_since = $2 "
                "AND owner_left_at IS NULL "
                "RETURNING follow_up_count", channel_id, since)

    async def start_ticket_departure(self, channel_id: int):
        """The opener left: start the countdown. Returns its start, or ``None``
        when somebody of the staff has the ticket and is not waiting for them."""
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                "UPDATE tickets SET owner_left_at = now() "
                "WHERE channel_id = $1 AND status = 'open' AND NOT escalated "
                "AND (claimed_by IS NULL OR follow_up_since IS NOT NULL) "
                "RETURNING owner_left_at", channel_id)

    async def end_ticket_departure(self, channel_id: int) -> bool:
        """The opener is back: no countdown, and their wait, if any, starts over."""
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                "UPDATE tickets SET owner_left_at = NULL, follow_up_since = "
                "CASE WHEN follow_up_since IS NOT NULL THEN now() END "
                "WHERE channel_id = $1 AND owner_left_at IS NOT NULL RETURNING TRUE",
                channel_id) or False

    async def list_ticket_follow_ups(self) -> List[Dict[str, Any]]:
        """The open tickets waiting for their member, or closing because they left."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT channel_id, owner_left_at FROM tickets WHERE status = 'open' "
                "AND (follow_up_since IS NOT NULL OR owner_left_at IS NOT NULL) "
                "ORDER BY COALESCE(owner_left_at, follow_up_since)")
        return [dict(row) for row in rows]

    async def set_staff_thread(self, channel_id: int,
                               thread_id: Optional[int]) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE tickets SET staff_thread_id = $2 WHERE channel_id = $1",
                channel_id, thread_id)

    async def set_participants(self, channel_id: int, *,
                               users: Optional[Sequence[int]] = None,
                               roles: Optional[Sequence[int]] = None,
                               dm: Optional[Sequence[int]] = None,
                               info: Optional[Dict[str, Any]] = None) -> None:
        """Replace who was added by hand to a ticket. ``None`` leaves a list alone.

        ``users`` / ``roles`` are in the channel, ``dm`` follow a modmail from
        their DMs, ``info`` says who added each of them and when.
        """
        columns = {
            'participants': None if users is None else list(users),
            'participant_roles': None if roles is None else list(roles),
            'dm_participants': None if dm is None else list(dm),
            'participant_info': None if info is None else json.dumps(info),
        }
        changes = [(name, value) for name, value in columns.items() if value is not None]
        if not changes:
            return
        assignments = ", ".join(
            f"{name} = ${index}{'::jsonb' if name == 'participant_info' else ''}"
            for index, (name, _value) in enumerate(changes, start=2))
        async with self.pool.acquire() as conn:
            await conn.execute(
                f"UPDATE tickets SET {assignments} WHERE channel_id = $1",
                channel_id, *(value for _name, value in changes))

    # ------------------------------------------------------------------ #
    # Deletion
    # ------------------------------------------------------------------ #

    async def delete_ticket(self, channel_id: int) -> None:
        """Forget a ticket — called when its channel is deleted in Discord."""
        async with self.pool.acquire() as conn:
            await conn.execute("DELETE FROM tickets WHERE channel_id = $1", channel_id)
