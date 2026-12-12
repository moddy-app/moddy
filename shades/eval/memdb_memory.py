"""In-memory ``bot.db.memories`` (P2-06) for the Shades eval harness and tests.

Its own module, imported on first use: the eval harness is part of the
Shades import cost measured by ``shades/eval/bench_ram.py``."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


class FakeMemoriesRepo:
    """``db.memories`` (P2-06): the same methods as
    ``db/repositories/shade_memories.py``, in memory."""

    def __init__(self, fail=False):
        self.notes = {}       # id -> row dict (embedding as a list)
        self.scopes = {}      # user_id -> scope
        self.fail = fail

    def _check(self):
        if self.fail:
            raise RuntimeError("db down")

    @staticmethod
    def _public(row):
        return {k: v for k, v in row.items() if k != "embedding"}

    def _slot(self, row):
        return (row["level"], row["subject_type"], row["subject_id"], row["guild_id"], row["key"])

    def add(self, **row):
        """Test helper: store a note as it is (no validation)."""
        now = datetime.now(timezone.utc)
        row.setdefault("id", f"mem_{len(self.notes) + 1:04d}")
        for key, value in (("category", "fact"), ("value", "-"), ("confidence", 0.8), ("channel_id", None), ("shade_id", "moddy"),
                           ("message_id", None), ("public_channel", True),
                           ("visibility", "same_shade"), ("author_id", None),
                           ("source", "action"), ("created_at", now), ("updated_at", now),
                           ("expires_at", None), ("embedding", None)):
            row.setdefault(key, value)
        row.setdefault("subject_type", {"member": "user", "guild": "guild",
                                        "channel": "channel"}.get(row["level"], "shade"))
        self.notes[row["id"]] = row
        return row

    async def upsert(self, **row):
        self._check()
        now = datetime.now(timezone.utc)
        for existing in self.notes.values():
            if self._slot(existing) == self._slot(row):
                keep = existing["id"], existing["created_at"]
                existing.update(row)
                existing["id"], existing["created_at"] = keep
                existing.update(updated_at=now, embedding=None)
                return {**self._public(existing), "inserted": False}
        stored = {**row, "created_at": now, "updated_at": now, "embedding": None}
        self.notes[row["id"]] = stored
        return {**self._public(stored), "inserted": True}

    async def set_embedding(self, note_id, vector):
        self._check()
        if note_id in self.notes:
            self.notes[note_id]["embedding"] = list(vector) if vector else None

    async def count_subject(self, level, subject_type, subject_id, guild_id):
        self._check()
        return sum(1 for r in self.notes.values() if (r["level"], r["subject_type"],
                   r["subject_id"], r["guild_id"]) == (level, subject_type, subject_id, guild_id))

    async def has_key(self, level, subject_type, subject_id, guild_id, key):
        self._check()
        return any(self._slot(r) == (level, subject_type, subject_id, guild_id, key)
                   for r in self.notes.values())

    async def candidates(self, *, user_id, guild_id, channel_ids, limit=200):
        self._check()
        now = datetime.now(timezone.utc)
        channels = {int(c) for c in channel_ids if c}
        out = []
        for r in self.notes.values():
            if r.get("expires_at") is not None and r["expires_at"] <= now:
                continue
            if ((r["level"] == "member" and r["subject_type"] == "user"
                 and r["subject_id"] == user_id)
                    or (r["level"] == "guild" and r["guild_id"] == guild_id
                        and r["subject_id"] == guild_id)
                    or (r["level"] == "channel" and r["guild_id"] == guild_id
                        and r["subject_id"] in channels)):
                row = dict(r)
                row["embedding"] = list(r.get("embedding") or ())
                row["member_scope"] = (self.scopes.get(r["subject_id"])
                                       if r["level"] == "member" else None)
                out.append(row)
        out.sort(key=lambda r: r["updated_at"], reverse=True)
        return out[:limit]

    def _of_user(self, user_id, guild_id=None):
        rows = [r for r in self.notes.values() if r["level"] == "member"
                and r["subject_type"] == "user" and r["subject_id"] == user_id
                and (guild_id is None or r["guild_id"] == guild_id)]
        return sorted(rows, key=lambda r: (r["updated_at"], r["id"]), reverse=True)

    async def for_user(self, user_id, *, guild_id=None, limit=10, offset=0):
        self._check()
        return [self._public(r) for r in self._of_user(user_id, guild_id)[offset:offset + limit]]

    async def count_for_user(self, user_id, *, guild_id=None):
        self._check()
        return len(self._of_user(user_id, guild_id))

    async def delete_user_note(self, note_id, user_id):
        self._check()
        row = self.notes.get(note_id)
        if row and row["level"] == "member" and row["subject_id"] == user_id:
            del self.notes[note_id]
            return True
        return False

    async def delete_user_notes(self, user_id, *, guild_id=None, limit=5000):
        self._check()
        rows = self._of_user(user_id, guild_id)[:limit]
        for r in rows:
            del self.notes[r["id"]]
        return len(rows)

    async def delete_key(self, *, level, subject_type, subject_id, key, guild_id=None):
        self._check()
        ids = [i for i, r in self.notes.items() if (r["level"], r["subject_type"],
               r["subject_id"], r["key"]) == (level, subject_type, subject_id, key)
               and (guild_id is None or r["guild_id"] == guild_id)]
        for i in ids:
            del self.notes[i]
        return len(ids)

    async def forget_author(self, user_id):
        self._check()
        n = 0
        for r in self.notes.values():
            if r.get("author_id") == user_id:
                r["author_id"] = None
                n += 1
        return n

    async def get_scope(self, user_id):
        self._check()
        return self.scopes.get(user_id)

    async def set_scope(self, user_id, scope):
        self._check()
        self.scopes[user_id] = scope

    async def delete_scope(self, user_id):
        self._check()
        return 1 if self.scopes.pop(user_id, None) else 0

    async def guild_notes(self, guild_id, *, limit=10):
        self._check()
        rows = [r for r in self.notes.values() if r["guild_id"] == guild_id
                and r["level"] in ("guild", "channel")]
        rows.sort(key=lambda r: (r["updated_at"], r["id"]), reverse=True)
        return [self._public(r) for r in rows[:limit]]

    async def count_guild(self, guild_id):
        self._check()
        out = {}
        for r in self.notes.values():
            if r["guild_id"] == guild_id:
                out[r["level"]] = out.get(r["level"], 0) + 1
        return out

    async def delete_guild_note(self, note_id, guild_id):
        self._check()
        row = self.notes.get(note_id)
        if row and row["guild_id"] == guild_id and row["level"] in ("guild", "channel"):
            del self.notes[note_id]
            return True
        return False

    async def purge_guild(self, guild_id, level, limit=5000):
        self._check()
        ids = [i for i, r in self.notes.items() if r["guild_id"] == guild_id
               and r["level"] == level][:limit]
        for i in ids:
            del self.notes[i]
        return len(ids)

    async def set_departed(self, user_id, guild_id, days):
        self._check()
        until = datetime.now(timezone.utc) + timedelta(days=days)
        n = 0
        for r in self._of_user(user_id, guild_id):
            r["expires_at"] = min(r["expires_at"] or until, until)
            n += 1
        return n

    async def set_returned(self, user_id, guild_id, days):
        self._check()
        now = datetime.now(timezone.utc)
        n = 0
        for r in self._of_user(user_id, guild_id):
            if r["expires_at"] is not None and r["expires_at"] > now:
                r["expires_at"] = r["updated_at"] + timedelta(days=days)
                n += 1
        return n

    async def delete_expired(self, limit=5000):
        self._check()
        now = datetime.now(timezone.utc)
        ids = [i for i, r in self.notes.items()
               if r.get("expires_at") is not None and r["expires_at"] <= now][:limit]
        for i in ids:
            del self.notes[i]
        return len(ids)

    async def missing_embeddings(self, limit=50):
        self._check()
        return [{"id": r["id"], "key": r["key"], "value": r["value"]}
                for r in self.notes.values() if not r.get("embedding")][:limit]

    async def trim_over_cap(self, level, cap, limit=5000):
        self._check()
        groups = {}
        for r in self.notes.values():
            if r["level"] == level:
                groups.setdefault((r["subject_type"], r["subject_id"], r["guild_id"]),
                                  []).append(r)
        victims = []
        for rows in groups.values():
            rows.sort(key=lambda r: r["updated_at"], reverse=True)
            victims += rows[cap:]
        for r in victims[:limit]:
            del self.notes[r["id"]]
        return min(len(victims), limit)
