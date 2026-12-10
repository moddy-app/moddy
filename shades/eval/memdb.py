"""In-memory ``bot.db.shades`` (+ ``bot.db.actions``) for the Shades eval harness
and the Shades tests (moved from ``tests/shades/shade_fakes.py`` in P1-09)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


class FakeRepo:
    """``db.shades``: turns, blocks (P1-06), suspensions and attempts in memory."""

    def __init__(self, fail=False):
        self.turns = []
        self.fail = fail
        self.blocks = []
        self.suspensions = []
        self.attempts = []
        self.privacy = set()

    def _check(self):
        if self.fail:
            raise RuntimeError("db down")

    async def insert_turn(self, **kwargs):
        self._check()
        self.turns.append(kwargs)
        return len(self.turns)

    @staticmethod
    def _active(row):
        from datetime import datetime, timezone

        return row["lifted_at"] is None and (
            row["expires_at"] is None or row["expires_at"] > datetime.now(timezone.utc))

    async def add_block(self, *, user_id, source, guild_id=None, level=None, reason=None,
                        author_id=None, expires_at=None):
        self._check()
        if guild_id is None and source != "team":
            raise ValueError("only the Moddy team blocks across every shade")
        row = dict(id=len(self.blocks) + 1, user_id=user_id, guild_id=guild_id, source=source,
                   level=level, reason=reason, author_id=author_id, expires_at=expires_at,
                   lifted_at=None, lifted_by=None)
        self.blocks.append(row)
        return row["id"]

    async def active_blocks_for(self, user_id, guild_id):
        self._check()
        return [dict(r) for r in self.blocks if r["user_id"] == user_id and self._active(r)
                and (r["guild_id"] is None or r["guild_id"] == guild_id)]

    async def active_blocks_in_guild(self, guild_id, limit=100):
        self._check()
        return [dict(r) for r in self.blocks if r["guild_id"] == guild_id and self._active(r)][:limit]

    async def all_active_blocks(self, limit=50000):
        self._check()
        return [dict(r) for r in self.blocks if self._active(r)][:limit]

    async def lift_block(self, block_id, lifted_by, *, guild_id=None):
        self._check()
        for r in self.blocks:
            if r["id"] != block_id or r["lifted_at"] is not None:
                continue
            if guild_id is not None and (r["guild_id"] != guild_id or r["source"] == "team"):
                return False
            r["lifted_at"], r["lifted_by"] = "now", lifted_by
            return True
        return False

    async def add_guild_suspension(self, *, guild_id, author_id, reason=None, expires_at=None):
        self._check()
        row = dict(id=len(self.suspensions) + 1, guild_id=guild_id, author_id=author_id,
                   reason=reason, expires_at=expires_at, lifted_at=None)
        self.suspensions.append(row)
        return row["id"]

    async def active_guild_suspension(self, guild_id):
        self._check()
        rows = [r for r in self.suspensions if r["guild_id"] == guild_id and self._active(r)]
        return dict(rows[-1]) if rows else None

    async def all_active_guild_suspensions(self):
        self._check()
        return [dict(r) for r in self.suspensions if self._active(r)]

    async def lift_guild_suspension(self, guild_id, lifted_by):
        self._check()
        n = 0
        for r in self.suspensions:
            if r["guild_id"] == guild_id and r["lifted_at"] is None:
                r["lifted_at"] = "now"
                n += 1
        return n

    async def insert_attempt(self, *, guild_id, user_id, level, expires_at, signals=None,
                             turn_id=None):
        self._check()
        if level == "play":
            raise ValueError("play is not stored")
        self.attempts.append(dict(guild_id=guild_id, user_id=user_id, level=level,
                                  signals=signals, expires_at=expires_at))
        return len(self.attempts)


    # P1-07: privacy + retention ---------------------------------------- #

    async def set_opt_out(self, user_id, scope):
        self._check()
        self.privacy.add((user_id, 0 if scope in ("global", 0) else int(scope)))

    async def clear_opt_out(self, user_id, scope):
        self._check()
        key = (user_id, 0 if scope in ("global", 0) else int(scope))
        had = key in self.privacy
        self.privacy.discard(key)
        return had

    async def opted_out_scopes(self, user_id):
        self._check()
        return {scope for uid, scope in self.privacy if uid == user_id}

    async def all_opt_outs(self, limit=200000):
        self._check()
        return [{"user_id": u, "scope_guild_id": g} for u, g in sorted(self.privacy)][:limit]

    async def delete_user_turns(self, user_id, limit=1000):
        self._check()
        gone = [t for t in self.turns if t.get("requester_id") == user_id
                or user_id in (t.get("participants") or ())][:limit]
        self.turns = [t for t in self.turns if all(t is not g for g in gone)]
        return len(gone)

    async def delete_user_attempts(self, user_id, *, keep_levels=("severe",), limit=1000):
        self._check()
        gone = [a for a in self.attempts if a["user_id"] == user_id
                and a["level"] not in keep_levels][:limit]
        self.attempts = [a for a in self.attempts if all(a is not g for g in gone)]
        return len(gone)

    async def recent_turns_meta(self, guild_id, limit=10):
        keep = ("outcome", "provider", "model", "tier", "cost_micros", "latency_ms",
                "tokens_in", "tokens_out", "flagged", "flag_reason")
        rows = [t for t in self.turns if t.get("guild_id") == guild_id][-limit:][::-1]
        return [{k: t.get(k) for k in keep} for t in rows]

    async def delete_expired_turns(self, limit=1000):
        from datetime import datetime, timezone
        self._check()
        now = datetime.now(timezone.utc)
        gone = [t for t in self.turns if t["expires_at"] < now and not t.get("flagged")][:limit]
        self.turns = [t for t in self.turns if all(t is not g for g in gone)]
        return len(gone)

    async def delete_stale_flagged_turns(self, max_age_days, limit=1000):
        from datetime import datetime, timedelta, timezone
        self._check()
        cut = datetime.now(timezone.utc) - timedelta(days=max_age_days)
        gone = [t for t in self.turns if t.get("flagged")
                and t.get("created_at", datetime.now(timezone.utc)) < cut][:limit]
        self.turns = [t for t in self.turns if all(t is not g for g in gone)]
        return len(gone)

    async def delete_expired_attempts(self, limit=1000):
        from datetime import datetime, timezone
        self._check()
        now = datetime.now(timezone.utc)
        gone = [a for a in self.attempts if a["expires_at"] < now][:limit]
        self.attempts = [a for a in self.attempts if all(a is not g for g in gone)]
        return len(gone)


class FakeActionsRepo:
    def __init__(self):
        self.runs = []

    async def insert_run(self, **row):
        self.runs.append(row)
        return len(self.runs)
