"""Balances and purchases (``bot.db.economy``).

- ``economy_wallets``: one balance per member and scope (0 = Oddies, shared by
  every server; a server id = that server's own currency);
- ``economy_members``: who is in which server, for the leaderboard;
- ``economy_purchases``: what was bought, and what is still owed;
- ``economy_secrets``: the hidden content of articles, sold or not;
- ``economy_item_images``: the picture of an article.

Money and stock move in the same transaction: a purchase either happens whole
or not at all. See docs/features/ECONOMY.md.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from core.economy.money import MAX_BALANCE, daily_gift


class EconomyRepository:
    """``bot.db.economy``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    # ----------------------------------------------------------------- #
    # Balances
    # ----------------------------------------------------------------- #

    async def earn(self, scope: int, member_id: int, amount: int, *, day: date,
                   daily_limit: Optional[int] = None) -> int:
        """Add a gain, up to what is left of ``daily_limit``. Returns the balance."""
        async with self._pool.acquire() as conn:
            return await conn.fetchval("""
                INSERT INTO economy_wallets AS w
                    (scope_id, member_id, balance, earned_day, earned_today)
                VALUES ($1, $2, LEAST($3::bigint, $5::bigint), $4::date,
                        LEAST($3::bigint, $5::bigint))
                ON CONFLICT (scope_id, member_id) DO UPDATE SET
                    balance = LEAST($6::bigint, w.balance + LEAST($3::bigint, GREATEST(0,
                        $5::bigint - CASE WHEN w.earned_day = $4::date
                                          THEN w.earned_today ELSE 0 END))),
                    earned_today = LEAST($5::bigint, $3::bigint
                        + CASE WHEN w.earned_day = $4::date THEN w.earned_today ELSE 0 END),
                    earned_day = $4::date,
                    updated_at = now()
                RETURNING balance
            """, scope, member_id, amount, day,
                MAX_BALANCE if daily_limit is None else daily_limit, MAX_BALANCE)

    async def daily(self, scope: int, member_id: int, *, base: int, grows: bool,
                    day: date) -> Optional[Dict[str, int]]:
        """Take the gift of ``day``: ``{amount, streak, balance}``, None when it
        was already taken."""
        async with self._pool.acquire() as conn, conn.transaction():
            row = await self._lock(conn, scope, member_id)
            if row["daily_day"] is not None and row["daily_day"] >= day:
                return None
            streak = (row["daily_streak"] + 1
                      if row["daily_day"] == day - timedelta(days=1) else 1)
            amount = daily_gift(base, streak, grows=grows)
            balance = await conn.fetchval("""
                UPDATE economy_wallets SET balance = LEAST($4::bigint, balance + $3::bigint),
                    daily_day = $5, daily_streak = $6, updated_at = now()
                WHERE scope_id = $1 AND member_id = $2 RETURNING balance
            """, scope, member_id, amount, MAX_BALANCE, day, streak)
        return {"amount": amount, "streak": streak, "balance": balance}

    async def edit(self, scope: int, member_id: int, *, delta: int = 0,
                   value: Optional[int] = None) -> Tuple[int, int]:
        """Staff change: add ``delta`` (never under 0) or set ``value``.
        Returns ``(before, after)``."""
        async with self._pool.acquire() as conn, conn.transaction():
            before = (await self._lock(conn, scope, member_id))["balance"]
            after = max(0, min(MAX_BALANCE, before + delta if value is None else value))
            await self._set(conn, scope, member_id, after)
        return before, after

    @staticmethod
    async def _lock(conn, scope: int, member_id: int):
        """The wallet row, created if needed, locked until the transaction ends."""
        await conn.execute("""
            INSERT INTO economy_wallets (scope_id, member_id) VALUES ($1, $2)
            ON CONFLICT DO NOTHING
        """, scope, member_id)
        return await conn.fetchrow("""
            SELECT balance, daily_day, daily_streak FROM economy_wallets
            WHERE scope_id = $1 AND member_id = $2 FOR UPDATE
        """, scope, member_id)

    @staticmethod
    async def _set(conn, scope: int, member_id: int, balance: int) -> None:
        await conn.execute("""
            UPDATE economy_wallets SET balance = $3, updated_at = now()
            WHERE scope_id = $1 AND member_id = $2
        """, scope, member_id, balance)

    async def get(self, guild_id: int, scope: int, member_id: int) -> Dict[str, Any]:
        """``{balance, rank, daily_day, daily_streak}``. ``rank`` is among the
        members of ``guild_id``, None without money."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT w.balance, w.daily_day, w.daily_streak,
                       (SELECT count(*) + 1 FROM economy_wallets o
                        JOIN economy_members m ON m.guild_id = $1 AND m.member_id = o.member_id
                        WHERE o.scope_id = $2 AND m.present AND o.balance > w.balance) AS rank
                FROM economy_wallets w WHERE w.scope_id = $2 AND w.member_id = $3
            """, guild_id, scope, member_id)
        if row is None:
            return {"balance": 0, "rank": None, "daily_day": None, "daily_streak": 0}
        return {**dict(row), "rank": row["rank"] if row["balance"] else None}

    async def top(self, guild_id: int, scope: int, *, limit: int, offset: int = 0
                  ) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT w.member_id, w.balance FROM economy_members m
                JOIN economy_wallets w ON w.scope_id = $2 AND w.member_id = m.member_id
                WHERE m.guild_id = $1 AND m.present AND w.balance > 0
                ORDER BY w.balance DESC, w.member_id LIMIT $3 OFFSET $4
            """, guild_id, scope, limit, offset)
        return [dict(r) for r in rows]

    async def count(self, guild_id: int, scope: int) -> int:
        async with self._pool.acquire() as conn:
            return await conn.fetchval("""
                SELECT count(*) FROM economy_members m
                JOIN economy_wallets w ON w.scope_id = $2 AND w.member_id = m.member_id
                WHERE m.guild_id = $1 AND m.present AND w.balance > 0
            """, guild_id, scope)

    async def seen(self, guild_id: int, member_id: int) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO economy_members (guild_id, member_id) VALUES ($1, $2)
                ON CONFLICT (guild_id, member_id) DO UPDATE SET present = TRUE
                WHERE NOT economy_members.present
            """, guild_id, member_id)

    async def set_present(self, guild_id: int, member_id: int, present: bool) -> None:
        """Joined or left, for someone already known here."""
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE economy_members SET present = $3 WHERE guild_id = $1 AND member_id = $2
            """, guild_id, member_id, present)

    # ----------------------------------------------------------------- #
    # Purchases
    # ----------------------------------------------------------------- #

    async def buy(self, guild_id: int, scope: int, member_id: int, item: Mapping[str, Any], *,
                  note: Optional[str] = None) -> Tuple[str, Dict[str, Any]]:
        """Take the money and the article, in one transaction.

        Returns ``("ok", purchase)`` or ``(refusal, values)`` with refusal
        ``sold_out``, ``limit`` or ``funds``. A secret article is complete at
        once (``purchase["content"]``); the others are ``pending`` until
        :meth:`settle`.
        """
        async with self._pool.acquire() as conn, conn.transaction():
            # Every buyer of this article waits here: the stock is counted alone.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                               f"economy:{guild_id}:{item['id']}")
            sold = await conn.fetchrow("""
                SELECT count(*) AS total, count(*) FILTER (WHERE member_id = $3) AS own
                FROM economy_purchases
                WHERE guild_id = $1 AND item_id = $2 AND status <> 'refunded'
            """, guild_id, item["id"], member_id)
            if item["stock"] and sold["total"] >= item["stock"]:
                return "sold_out", {}
            if item["per_member"] and sold["own"] >= item["per_member"]:
                return "limit", {"max": item["per_member"]}
            secret = None
            if item["kind"] == "secret":
                secret = await conn.fetchrow("""
                    SELECT id, content, shared FROM economy_secrets
                    WHERE guild_id = $1 AND item_id = $2 AND purchase_id IS NULL
                    ORDER BY id LIMIT 1
                """, guild_id, item["id"])
                if secret is None:
                    return "sold_out", {}
            balance = (await self._lock(conn, scope, member_id))["balance"]
            if balance < item["price"]:
                return "funds", {"missing": item["price"] - balance}
            await self._set(conn, scope, member_id, balance - item["price"])
            row = dict(await conn.fetchrow("""
                INSERT INTO economy_purchases (guild_id, scope_id, member_id, item_id, item_name,
                    kind, price, note, role_id, expires_at, status)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9,
                        now() + make_interval(days => NULLIF($10::int, 0)), $11)
                RETURNING *
            """, guild_id, scope, member_id, item["id"], item["name"], item["kind"],
                item["price"], note, item["role_id"], item["days"],
                "done" if secret else "pending"))
            if secret:
                row["content"] = secret["content"]
                if not secret["shared"]:
                    await conn.execute("UPDATE economy_secrets SET purchase_id = $2 WHERE id = $1",
                                       secret["id"], row["id"])
        row["balance"] = balance - item["price"]
        return "ok", row

    async def settle(self, guild_id: int, purchase_id: int, *, refund: bool,
                     handled_by: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Finish a pending purchase, giving the money back if ``refund``. None
        when it is not pending any more: never refunded twice."""
        async with self._pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow("""
                UPDATE economy_purchases SET status = $3, handled_by = $4, handled_at = now()
                WHERE id = $2 AND guild_id = $1 AND status = 'pending' RETURNING *
            """, guild_id, purchase_id, "refunded" if refund else "done", handled_by)
            if row is None:
                return None
            if refund:
                wallet = await self._lock(conn, row["scope_id"], row["member_id"])
                await self._set(conn, row["scope_id"], row["member_id"],
                                min(MAX_BALANCE, wallet["balance"] + row["price"]))
        return dict(row)

    async def set_order_message(self, purchase_id: int, channel_id: int, message_id: int) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE economy_purchases SET order_channel_id = $2, order_message_id = $3
                WHERE id = $1
            """, purchase_id, channel_id, message_id)

    async def purchase(self, guild_id: int, purchase_id: int) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM economy_purchases WHERE guild_id = $1 AND id = $2",
                guild_id, purchase_id)
        return dict(row) if row else None

    async def purchases_of(self, guild_id: int, member_id: int, limit: int = 10
                           ) -> List[Dict[str, Any]]:
        """The latest first, each with the hidden ``content`` it gave, if any."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT p.*, (SELECT content FROM economy_secrets s
                             WHERE p.kind = 'secret' AND s.guild_id = $1
                               AND s.item_id = p.item_id
                               AND (s.purchase_id = p.id OR s.shared)
                             ORDER BY s.purchase_id NULLS LAST LIMIT 1) AS content
                FROM economy_purchases p WHERE p.guild_id = $1 AND p.member_id = $2
                ORDER BY p.id DESC LIMIT $3
            """, guild_id, member_id, limit)
        return [dict(r) for r in rows]

    async def sold(self, guild_id: int, item_ids: Sequence[str]) -> Dict[str, int]:
        """Item id -> how many were sold (refunds excluded)."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT item_id, count(*) AS total FROM economy_purchases
                WHERE guild_id = $1 AND item_id = ANY($2::text[]) AND status <> 'refunded'
                GROUP BY item_id
            """, guild_id, list(item_ids))
        return {r["item_id"]: r["total"] for r in rows}

    async def expired_roles(self, limit: int = 100) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM economy_purchases
                WHERE status = 'done' AND expires_at <= now() ORDER BY expires_at LIMIT $1
            """, limit)
        return [dict(r) for r in rows]

    async def role_expired(self, purchase_id: int, *, retry: Optional[timedelta] = None) -> None:
        """The role was taken back; or try again after ``retry``."""
        async with self._pool.acquire() as conn:
            if retry is None:
                await conn.execute(
                    "UPDATE economy_purchases SET status = 'expired' WHERE id = $1", purchase_id)
            else:
                await conn.execute(
                    "UPDATE economy_purchases SET expires_at = now() + $2 WHERE id = $1",
                    purchase_id, retry)

    async def interrupted(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Paid, but Moddy stopped before giving the role or posting the order."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM economy_purchases
                WHERE status = 'pending' AND order_message_id IS NULL
                  AND created_at < now() - interval '5 minutes' ORDER BY id LIMIT $1
            """, limit)
        return [dict(r) for r in rows]

    # ----------------------------------------------------------------- #
    # Hidden contents and pictures of the articles
    # ----------------------------------------------------------------- #

    async def set_secrets(self, guild_id: int, item_id: str, contents: Sequence[str], *,
                          shared: bool) -> None:
        """Replace what is left to sell. ``shared``: everyone gets the one text;
        otherwise each buyer gets the next one. What was sold stays."""
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("""
                DELETE FROM economy_secrets
                WHERE guild_id = $1 AND item_id = $2 AND purchase_id IS NULL
            """, guild_id, item_id)
            await conn.executemany("""
                INSERT INTO economy_secrets (guild_id, item_id, content, shared)
                VALUES ($1, $2, $3, $4)
            """, [(guild_id, item_id, content, shared) for content in contents])

    async def secrets_left(self, guild_id: int, item_ids: Sequence[str]
                           ) -> Dict[str, Optional[int]]:
        """Item id -> codes left; None = one text for everyone, never runs out.
        An article with nothing left is absent."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT item_id, count(*) AS total, bool_or(shared) AS shared FROM economy_secrets
                WHERE guild_id = $1 AND item_id = ANY($2::text[]) AND purchase_id IS NULL
                GROUP BY item_id
            """, guild_id, list(item_ids))
        return {r["item_id"]: None if r["shared"] else r["total"] for r in rows}

    async def set_image(self, guild_id: int, item_id: str, image: Optional[bytes]) -> None:
        async with self._pool.acquire() as conn:
            if image is None:
                await conn.execute(
                    "DELETE FROM economy_item_images WHERE guild_id = $1 AND item_id = $2",
                    guild_id, item_id)
            else:
                await conn.execute("""
                    INSERT INTO economy_item_images (guild_id, item_id, image) VALUES ($1, $2, $3)
                    ON CONFLICT (guild_id, item_id) DO UPDATE SET image = $3
                """, guild_id, item_id, image)

    async def get_image(self, guild_id: int, item_id: str) -> Optional[bytes]:
        async with self._pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT image FROM economy_item_images WHERE guild_id = $1 AND item_id = $2",
                guild_id, item_id)

    async def forget_items(self, guild_id: int, kept: Sequence[str]) -> None:
        """Drop the picture and the unsold contents of articles that are gone."""
        async with self._pool.acquire() as conn:
            for query in (
                    "DELETE FROM economy_item_images WHERE guild_id = $1 "
                    "AND NOT item_id = ANY($2::text[])",
                    "DELETE FROM economy_secrets WHERE guild_id = $1 AND purchase_id IS NULL "
                    "AND NOT item_id = ANY($2::text[])"):
                await conn.execute(query, guild_id, list(kept))
