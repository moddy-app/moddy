"""``/lock`` and ``/unlock``: the Discord side of ``core/channelmod/lock.py``.

Lock, in order:

1. read what every overwrite we are about to touch says now (the *snapshot*);
2. write the lock row (snapshot + optional ``unlock_at``) — BEFORE anything
   changes, so a crash half way still leaves something to restore from;
3. give the write permissions to Moddy and to the staff roles first, then deny
   them to @everyone — nobody who must keep writing ever loses access in between;
4. post the "locked" notice in the channel (best effort).

Any Discord refusal while applying rolls back what was already changed and
removes the row: a failed lock leaves the channel exactly as it was.

Unlock restores the snapshot **per permission** (not the whole overwrite), so a
change an admin made to something else in the meantime is left alone, and
deletes the row. The sweeper calls :meth:`auto_unlock` for locks whose time is up.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import discord

from core.channelmod import lock as rules
from core.channelmod.lock import SnapshotTarget

logger = logging.getLogger("moddy.channel_lock")

#: Channels with a lock / unlock in flight (two at once would race on the same
#: overwrites). One bot process serves a guild, so memory is enough.
_BUSY: set = set()


def try_acquire(channel_id: int) -> bool:
    if channel_id in _BUSY:
        return False
    _BUSY.add(channel_id)
    return True


def release(channel_id: int) -> None:
    _BUSY.discard(channel_id)


class LockError(Exception):
    """A refusal the command turns into an answer card. ``code`` picks the text."""

    def __init__(self, code: str, **info: Any):
        super().__init__(code)
        self.code = code
        self.info = info


@dataclass
class LockOutcome:
    channel_id: int
    unlock_at: Optional[datetime]
    reason: Optional[str]
    staff_roles: int = 0
    staff_roles_total: int = 0
    notice_posted: bool = False
    keys: List[str] = field(default_factory=list)


@dataclass
class UnlockOutcome:
    channel_id: int
    had_schedule: bool
    restored: int = 0
    skipped: int = 0
    locked_by: Optional[int] = None


def _target_of(guild: discord.Guild, kind: str, target_id: int):
    if kind == "role":
        return guild.get_role(target_id)
    me = guild.me
    if me is not None and me.id == target_id:
        return me
    return guild.get_member(target_id)


class ChannelLockService:
    """Lock / unlock a text channel, with the row that makes it reversible."""

    def __init__(self, bot):
        self.bot = bot

    # ------------------------------------------------------------------ lock
    async def lock(self, channel: discord.TextChannel, moderator, *,
                   reason: Optional[str], duration: Optional[timedelta],
                   audit_reason: str, notice_factory=None) -> LockOutcome:
        """Lock ``channel``. Raises :class:`LockError` for a refusal Moddy can name."""
        guild = channel.guild
        me = guild.me
        everyone = guild.default_role

        existing = await self.bot.db.get_channel_lock(channel.id)
        if existing is not None:
            if rules.already_closed(rules.overwrite_values(
                    channel.overwrites_for(everyone), ("send_messages",))):
                raise LockError("already_locked", locked_by=existing["locked_by"],
                                locked_at=existing["locked_at"], unlock_at=existing["unlock_at"])
            # Stale row: somebody reopened the channel by hand. The old
            # snapshot no longer describes anything, so it goes.
            await self.bot.db.delete_channel_lock(channel.id)

        if rules.already_closed(rules.overwrite_values(
                channel.overwrites_for(everyone), ("send_messages",))):
            raise LockError("already_closed")

        held = [k for k, v in channel.permissions_for(me) if v] if me else []
        keys = rules.lockable_keys(held)
        if "send_messages" not in keys:
            # Discord only lets Moddy deny a permission it holds itself.
            raise LockError("bot_cannot_deny")

        staff_all = rules.count_staff_roles(guild.roles)
        staff_ids = rules.staff_role_ids(guild.roles)
        staff_roles = [r for r in (guild.get_role(i) for i in staff_ids) if r is not None]

        # 1. snapshot, before anything changes
        targets: List[SnapshotTarget] = []
        for role in staff_roles:
            targets.append(SnapshotTarget("role", role.id, rules.overwrite_values(
                channel.overwrites_for(role), keys)))
        if me is not None:
            targets.append(SnapshotTarget("member", me.id, rules.overwrite_values(
                channel.overwrites_for(me), keys)))
        targets.append(SnapshotTarget("role", everyone.id, rules.overwrite_values(
            channel.overwrites_for(everyone), keys)))

        unlock_at = datetime.now(timezone.utc) + duration if duration else None

        # 2. the row, before the first change
        created = await self.bot.db.create_channel_lock(
            channel.id, guild.id, locked_by=moderator.id, reason=reason,
            unlock_at=unlock_at, snapshot=rules.dump_snapshot(targets))
        if not created:
            raise LockError("busy")

        # 3. apply: staff + Moddy first, @everyone last
        applied: List[SnapshotTarget] = []
        try:
            for target in targets:
                obj = _target_of(guild, target.kind, target.id)
                if obj is None:
                    continue
                kind = "everyone" if obj == everyone else "keep"
                await self._write(channel, obj, rules.lock_values(kind, keys), audit_reason)
                applied.append(target)
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.info("Lock of channel %s failed, rolling back: %s", channel.id, exc)
            await self._restore_targets(channel, applied, audit_reason)
            await self.bot.db.delete_channel_lock(channel.id)
            raise

        # 4. the notice (best effort — the lock itself is done)
        outcome = LockOutcome(
            channel_id=channel.id, unlock_at=unlock_at, reason=reason,
            staff_roles=len(staff_roles), staff_roles_total=staff_all, keys=keys)
        if notice_factory is not None:
            try:
                sent = await channel.send(
                    embed=notice_factory(unlock_at), allowed_mentions=discord.AllowedMentions.none())
                outcome.notice_posted = True
                await self.bot.db.set_channel_lock_notice(channel.id, sent.id)
            except (discord.Forbidden, discord.HTTPException) as exc:
                logger.info("Lock notice not posted in channel %s: %s", channel.id, exc)
        return outcome

    # ---------------------------------------------------------------- unlock
    async def unlock(self, channel: discord.TextChannel, *, audit_reason: str,
                     notice_factory=None) -> UnlockOutcome:
        """Put back what the lock changed. Raises :class:`LockError` ``not_locked``
        for a channel Moddy did not lock: it never touches permissions it did not set."""
        row = await self.bot.db.get_channel_lock(channel.id)
        if row is None:
            raise LockError("not_locked")

        targets = rules.load_snapshot(row["snapshot"])
        restored, skipped = await self._restore_targets(
            channel, targets, audit_reason, raise_on_error=True)
        await self.bot.db.delete_channel_lock(channel.id)

        await self._take_down_notice(channel, row.get("notice_message_id"))
        if notice_factory is not None:
            try:
                await channel.send(embed=notice_factory(row),
                                   allowed_mentions=discord.AllowedMentions.none())
            except (discord.Forbidden, discord.HTTPException) as exc:
                logger.info("Unlock notice not posted in channel %s: %s", channel.id, exc)

        return UnlockOutcome(
            channel_id=channel.id, had_schedule=row["unlock_at"] is not None,
            restored=restored, skipped=skipped, locked_by=row["locked_by"])

    async def auto_unlock(self, row: Dict[str, Any], *, audit_reason: str,
                          notice_factory=None) -> bool:
        """Lift a lock whose time is up. Never raises. ``True`` when it is gone."""
        guild = self.bot.get_guild(row["guild_id"])
        if guild is None:
            # Moddy left the server (or the cache is not ready): retry a few
            # times, then forget the row — nothing can be restored without it.
            if (row.get("attempts") or 0) >= rules.MAX_UNLOCK_ATTEMPTS:
                await self.bot.db.delete_channel_lock(row["channel_id"])
                return True
            return False
        channel = guild.get_channel(row["channel_id"])
        if channel is None:
            # The channel was deleted: nothing to restore.
            await self.bot.db.delete_channel_lock(row["channel_id"])
            return True

        if not try_acquire(channel.id):
            return False
        try:
            await self.unlock(channel, audit_reason=audit_reason, notice_factory=notice_factory)
            return True
        except LockError:
            # Already unlocked by hand while we waited.
            await self.bot.db.delete_channel_lock(channel.id)
            return True
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("Automatic unlock of channel %s failed (attempt %s): %s",
                           channel.id, row.get("attempts"), exc)
            if (row.get("attempts") or 0) >= rules.MAX_UNLOCK_ATTEMPTS:
                logger.error("Giving up on unlocking channel %s", channel.id)
                await self.bot.db.delete_channel_lock(channel.id)
                return True
            return False
        except Exception:  # noqa: BLE001 - one channel must not stop the sweep
            logger.error("Unexpected error unlocking channel %s", channel.id, exc_info=True)
            return False
        finally:
            release(channel.id)

    # --------------------------------------------------------------- helpers
    async def _write(self, channel, target, values: Dict[str, bool], reason: str) -> None:
        overwrite = channel.overwrites_for(target)
        for key, value in values.items():
            setattr(overwrite, key, value)
        await channel.set_permissions(target, overwrite=overwrite, reason=reason[:512])

    async def _restore_targets(self, channel, targets: List[SnapshotTarget],
                               reason: str, *, raise_on_error: bool = False) -> tuple:
        """Set every snapshot key back to its old value. ``(restored, skipped)``.

        A target that no longer exists (a deleted role, a member who left) is
        skipped. With ``raise_on_error`` a Discord refusal propagates (the row
        then stays, so ``/unlock`` can be retried); otherwise it is logged
        (rollback of a failed lock must keep going).
        """
        guild = channel.guild
        restored = skipped = 0
        for target in targets:
            obj = _target_of(guild, target.kind, target.id)
            if obj is None:
                skipped += 1
                continue
            overwrite = channel.overwrites_for(obj)
            for key, value in target.values.items():
                setattr(overwrite, key, value)
            try:
                if overwrite.is_empty():
                    await channel.set_permissions(obj, overwrite=None, reason=reason[:512])
                else:
                    await channel.set_permissions(obj, overwrite=overwrite, reason=reason[:512])
                restored += 1
            except discord.NotFound:
                skipped += 1
            except (discord.Forbidden, discord.HTTPException) as exc:
                logger.warning("Could not restore %s %s in channel %s: %s",
                               target.kind, target.id, channel.id, exc)
                if raise_on_error:
                    raise
                skipped += 1
        return restored, skipped

    async def _take_down_notice(self, channel, message_id: Optional[int]) -> None:
        if not message_id:
            return
        try:
            await channel.get_partial_message(message_id).delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass
