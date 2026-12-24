"""The Discord side of the anti-raid (``core/nativeautomod/antiraid.py``).

Joins are kept in memory, per server, just long enough for the longest window.
A **lockdown** is stored in ``guilds.data.discord_automod.lockdown`` so it
survives a restart and the dashboard can read it:

- invites are paused through Discord's incident actions (24 h at most), and
  put back to what they were when the lockdown is lifted;
- channels @everyone can write in are locked with the same service as ``/lock``,
  which snapshots every overwrite it touches, so lifting restores exactly that.
  A channel somebody else had already locked is left alone, both ways.

The lockdown row is written **before** anything changes, so a crash half way
still leaves the list of what to reopen.

See docs/features/DISCORD_AUTOMOD.md.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, List, Mapping, Optional, Set, Tuple

import discord

from core.nativeautomod import antiraid as core
from services import channel_lock_service
from services.channel_lock_service import ChannelLockService, LockError
from utils.i18n import t

logger = logging.getLogger("moddy.antiraid")

MODULE_ID = "discord_automod"
_DATA_PATH = "discord_automod.lockdown"
_P = "modules.discord_automod.antiraid"
#: Joins remembered per server: far more than any threshold can ask for.
_JOINS_KEPT = 500
#: One alert card per server in this many seconds (a lockdown always posts).
_ALERT_COOLDOWN = 60.0
#: A larger wave is removed without a DM to each account: Discord treats a bot
#: that sends hundreds of DMs to strangers as spam.
_DM_UP_TO = 5


@dataclass
class LockdownReport:
    locked: int = 0
    failed: int = 0
    invites_paused: bool = False
    until: Optional[datetime] = None
    #: Nothing could be closed: there is no lockdown after all.
    empty: bool = False


@dataclass
class LiftReport:
    reopened: int = 0
    failed: int = 0
    invites_restored: bool = False
    #: Discord refused to reopen the invites (they still expire on their own).
    invites_failed: bool = False


@dataclass
class RaidOutcome:
    hits: List[core.Hit] = field(default_factory=list)
    kicked: List[int] = field(default_factory=list)
    refused: int = 0
    lockdown: Optional[LockdownReport] = None
    removed_newest: bool = False


def _parse(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def lockable_channels(guild: discord.Guild) -> List[discord.TextChannel]:
    """The text channels @everyone can currently write in."""
    everyone = guild.default_role
    out = []
    for channel in guild.text_channels:
        perms = channel.permissions_for(everyone)
        if perms.view_channel and perms.send_messages:
            out.append(channel)
    return out


class AntiraidService:
    def __init__(self, bot):
        self.bot = bot
        self._joins: Dict[int, Deque[core.Join]] = {}
        #: Accounts already removed, so a second detection does not try again.
        self._removed: Dict[int, Set[int]] = {}
        self._alerted: Dict[int, float] = {}
        self._locks: Dict[int, asyncio.Lock] = {}
        #: guild -> stored lockdown (None = none). Only this bot writes it.
        self._state: Dict[int, Optional[Dict[str, Any]]] = {}

    def _lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    # -- State ----------------------------------------------------------------- #

    async def lockdown(self, guild_id: int) -> Optional[Dict[str, Any]]:
        """The active lockdown of a server, or None."""
        if guild_id not in self._state:
            data = (await self.bot.db.get_guild(guild_id) or {}).get("data") or {}
            stored = (data.get("discord_automod") or {}).get("lockdown")
            self._state[guild_id] = stored if stored and stored.get("active") else None
        return self._state[guild_id]

    async def _store(self, guild_id: int, state: Optional[Dict[str, Any]]) -> None:
        await self.bot.db.update_guild_data(guild_id, _DATA_PATH, state)
        self._state[guild_id] = state

    # -- Lockdown -------------------------------------------------------------- #

    async def start_lockdown(self, guild: discord.Guild, settings: Mapping[str, Any], *,
                             reason: str, by: Optional[int] = None) -> Optional[LockdownReport]:
        """Lock the server. None when it already is.

        ``settings`` is the ``lockdown`` block of the module config; ``reason``
        is a detection id or ``"manual"``.
        """
        async with self._lock(guild.id):
            if await self.lockdown(guild.id) is not None:
                return None
            return await self._start(guild, settings, reason=reason, by=by)

    async def _start(self, guild, settings, *, reason: str, by: Optional[int]) -> LockdownReport:
        now = datetime.now(timezone.utc)
        minutes = settings["minutes"]
        until = now + timedelta(minutes=minutes) if minutes else None
        report = LockdownReport(until=until)

        channels = []
        if settings["lock_channels"]:
            for channel in lockable_channels(guild):
                # Already locked with /lock: that lock is not ours to lift.
                if await self.bot.db.get_channel_lock(channel.id) is None:
                    channels.append(channel)

        previous = guild.invites_paused_until
        state = {
            "active": True,
            "reason": reason,
            "started_by": by,
            "started_at": now.isoformat(),
            "until": until.isoformat() if until else None,
            "channel_ids": [c.id for c in channels],
            "invites_paused": bool(settings["pause_invites"]),
            "previous_invites_until": previous.isoformat() if previous and previous > now else None,
        }
        await self._store(guild.id, state)

        audit = f"Moddy anti-raid: lockdown ({reason})"
        if settings["pause_invites"]:
            report.invites_paused = await self._pause_invites(
                guild, now + timedelta(minutes=minutes or core.MAX_INVITE_PAUSE_MINUTES), audit)
            if not report.invites_paused:
                state["invites_paused"] = False

        service = ChannelLockService(self.bot)
        locked: List[int] = []
        for channel in channels:
            if not channel_lock_service.try_acquire(channel.id):
                continue
            try:
                await service.lock(
                    channel, guild.me, reason="Anti-raid", duration=None, audit_reason=audit)
                locked.append(channel.id)
            except LockError as exc:
                # Closed in the meantime, or a channel Moddy cannot close.
                if exc.code not in ("already_closed", "already_locked"):
                    report.failed += 1
            except discord.HTTPException as exc:
                logger.info("Lockdown of channel %s failed: %s", channel.id, exc)
                report.failed += 1
            except Exception:  # noqa: BLE001 - one channel must not stop the lockdown
                logger.error("Lockdown of channel %s failed", channel.id, exc_info=True)
                report.failed += 1
            finally:
                channel_lock_service.release(channel.id)
        report.locked = len(locked)
        state["channel_ids"] = locked
        # Never announce a lockdown Discord refused.
        report.empty = not (locked or report.invites_paused or settings["kick_new_joins"])
        await self._store(guild.id, None if report.empty else state)
        return report

    async def _pause_invites(self, guild, until: Optional[datetime], audit: str) -> bool:
        """Set when invites reopen (None = now). Direct messages stay as they are."""
        try:
            dms = guild.dms_paused_until
            await guild.edit(
                invites_disabled_until=until,
                dms_disabled_until=dms if dms and dms > discord.utils.utcnow() else None,
                reason=audit)
            return True
        except discord.HTTPException as exc:
            logger.info("Cannot pause invites in guild %s: %s", guild.id, exc)
            return False

    async def lift_lockdown(self, guild: discord.Guild) -> Optional[LiftReport]:
        """Reopen what the lockdown closed. None when there is no lockdown."""
        async with self._lock(guild.id):
            state = await self.lockdown(guild.id)
            if state is None:
                return None
            report = LiftReport()
            audit = "Moddy anti-raid: lockdown lifted"

            if state.get("invites_paused"):
                previous = _parse(state.get("previous_invites_until"))
                if previous and previous <= discord.utils.utcnow():
                    previous = None
                report.invites_restored = await self._pause_invites(guild, previous, audit)
                report.invites_failed = not report.invites_restored

            service = ChannelLockService(self.bot)
            for channel_id in state.get("channel_ids") or []:
                channel = guild.get_channel(int(channel_id))
                if channel is None:
                    await self.bot.db.delete_channel_lock(int(channel_id))
                    continue
                if not channel_lock_service.try_acquire(channel.id):
                    report.failed += 1
                    continue
                try:
                    await service.unlock(channel, audit_reason=audit)
                    report.reopened += 1
                except LockError:
                    pass                      # already reopened with /unlock
                except discord.HTTPException as exc:
                    # The lock row stays, so /unlock can still restore it.
                    logger.warning("Could not reopen channel %s: %s", channel.id, exc)
                    report.failed += 1
                except Exception:  # noqa: BLE001 - one channel must not stop the lift
                    logger.error("Could not reopen channel %s", channel.id, exc_info=True)
                    report.failed += 1
                finally:
                    channel_lock_service.release(channel.id)

            await self._store(guild.id, None)
            return report

    async def sweep(self) -> int:
        """Lift the lockdowns whose time is up. Returns how many."""
        lifted = 0
        for guild_id in await self.bot.db.get_guilds_in_lockdown():
            try:
                guild = self.bot.get_guild(guild_id)
                state = await self.lockdown(guild_id)
                until = _parse((state or {}).get("until"))
                if guild is None or until is None or until > datetime.now(timezone.utc):
                    continue
                report = await self.lift_lockdown(guild)
                if report is not None:
                    lifted += 1
                    await self.announce_lift(guild, report)
            except Exception:  # noqa: BLE001 - one server must not stop the sweep
                logger.error("Anti-raid sweep failed for guild %s", guild_id, exc_info=True)
        return lifted

    async def announce_lift(self, guild: discord.Guild, report: LiftReport,
                            *, by: Optional[int] = None) -> None:
        from utils.antiraid_views import build_lifted_card
        from utils.guild_language import guild_locale

        instance = await self.bot.module_manager.get_module_instance(guild.id, MODULE_ID)
        if instance is None:
            return
        await self._post(guild, instance.config, build_lifted_card(
            await guild_locale(self.bot, guild), report, by=by))

    async def announce_lockdown(self, guild: discord.Guild, report: LockdownReport,
                                *, by: Optional[int] = None) -> None:
        """A lockdown started by hand: tell the alert channel, with its button."""
        from utils.antiraid_views import build_alert_card
        from utils.guild_language import guild_locale

        instance = await self.bot.module_manager.get_module_instance(guild.id, MODULE_ID)
        if instance is None:
            return
        await self._post(guild, instance.config, build_alert_card(
            await guild_locale(self.bot, guild), report=report,
            state=await self.lockdown(guild.id), by=by))

    # -- Joins ------------------------------------------------------------------ #

    def _remember(self, member: discord.Member, window: int,
                  now: float) -> Tuple[Deque[core.Join], core.Join]:
        avatar = getattr(member, "avatar", None)
        join = core.Join(
            user_id=member.id, at=now,
            age_days=(discord.utils.utcnow() - member.created_at).total_seconds() / 86400,
            avatar=avatar.key if avatar else None, name=member.name)
        joins = self._joins.setdefault(member.guild.id, deque(maxlen=_JOINS_KEPT))
        # The same account leaving and coming back counts once.
        for previous in [j for j in joins if j.user_id == member.id]:
            joins.remove(previous)
        joins.append(join)
        while joins and now - joins[0].at > window:
            joins.popleft()
        return joins, join

    async def handle_join(self, member: discord.Member, config: Mapping[str, Any], *,
                          now: Optional[float] = None) -> Optional[RaidOutcome]:
        """A member arrived. ``config`` is the module's ``antiraid`` block."""
        guild = member.guild
        if member.bot:
            return None

        state = await self.lockdown(guild.id)
        if state is not None and config["lockdown"]["kick_new_joins"]:
            outcome = RaidOutcome()
            await self._kick(guild, [member.id], "lockdown", outcome, {member.id: member})
            outcome.removed_newest = member.id in outcome.kicked
            return outcome

        window = core.longest_window(config)
        if not window:
            return None
        now = time.monotonic() if now is None else now
        joins, join = self._remember(member, window, now)
        hits = core.evaluate(list(joins), join, config)
        if not hits:
            return None

        outcome = RaidOutcome(hits=hits)
        removed = self._removed.setdefault(guild.id, set())
        if len(removed) > _JOINS_KEPT:
            removed.clear()
        for hit in hits:
            if hit.action == core.KICK:
                targets = [uid for uid in hit.members if uid not in removed]
                await self._kick(guild, targets, hit.detection, outcome, {member.id: member})
        outcome.removed_newest = member.id in outcome.kicked

        locking = next((h for h in hits if h.action == core.LOCKDOWN), None)
        if locking is not None:
            outcome.lockdown = await self.start_lockdown(
                guild, config["lockdown"], reason=locking.detection)

        await self._alert(guild, config, outcome, now)
        return outcome

    async def _kick(self, guild: discord.Guild, user_ids: List[int], detection: str,
                    outcome: RaidOutcome, known: Mapping[int, discord.Member]) -> None:
        if not user_ids:
            return
        from services import sanction_service
        from utils.guild_language import guild_locale

        me = guild.me
        if me is None or not me.guild_permissions.kick_members:
            outcome.refused += len(user_ids)
            return
        locale = await guild_locale(self.bot, guild)
        reason = t(f"{_P}.reason.{detection}", locale=locale)
        removed = self._removed.setdefault(guild.id, set())
        for user_id in user_ids:
            removed.add(user_id)              # before the await: joins overlap
            member = known.get(user_id) or guild.get_member(user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(user_id)
                except discord.HTTPException:
                    continue                  # already gone
            if member.bot or member.id == guild.owner_id or member.top_role >= me.top_role:
                continue
            try:
                result = await sanction_service.apply_sanction(
                    self.bot, guild, me, member, "kick", reason=reason,
                    notify_dm=len(user_ids) <= _DM_UP_TO)
                if result.discord_ok:
                    outcome.kicked.append(user_id)
                else:
                    outcome.refused += 1
                    removed.discard(user_id)
            except Exception:  # noqa: BLE001 - one account must not stop the wave
                logger.error("Anti-raid could not remove %s from guild %s",
                             user_id, guild.id, exc_info=True)
                outcome.refused += 1
                removed.discard(user_id)

    # -- Alerts ------------------------------------------------------------------ #

    async def _alert(self, guild, config, outcome: RaidOutcome, now: float) -> None:
        if outcome.lockdown is None:
            last = self._alerted.get(guild.id)
            if last is not None and now - last < _ALERT_COOLDOWN:
                return
        self._alerted[guild.id] = now

        from utils.antiraid_views import build_alert_card
        from utils.guild_language import guild_locale

        instance = await self.bot.module_manager.get_module_instance(guild.id, MODULE_ID)
        if instance is None:
            return
        state = await self.lockdown(guild.id)
        card = build_alert_card(
            await guild_locale(self.bot, guild), outcome, state=state,
            ping_role_id=config.get("ping_role_id"))
        await self._post(guild, instance.config, card, ping_role_id=config.get("ping_role_id"))

    async def _post(self, guild, module_config, view, *, ping_role_id: Optional[int] = None) -> None:
        """Into the module's alert channel. Silent when Moddy cannot write there."""
        channel_id = module_config.get("alert_channel_id")
        channel = guild.get_channel(int(channel_id)) if channel_id else None
        if channel is None or guild.me is None:
            return
        perms = channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.send_messages):
            return
        role = guild.get_role(ping_role_id) if ping_role_id else None
        mentions = discord.AllowedMentions(everyone=False, users=False,
                                           roles=[role] if role else False)
        try:
            await channel.send(view=view, allowed_mentions=mentions)
        except discord.HTTPException as exc:
            logger.info("Anti-raid card not posted in guild %s: %s", guild.id, exc)

    def forget(self, guild_id: int) -> None:
        self._joins.pop(guild_id, None)
        self._removed.pop(guild_id, None)
        self._alerted.pop(guild_id, None)


async def lift_from_dashboard(bot, guild_id: int, user_id: Any) -> Dict[str, Any]:
    """``raid_lockdown_lift`` task: the same action as the button in Discord."""
    from actions import runner
    from actions.spec import ActionContext, Actor
    from utils.members import get_or_fetch_member

    guild = bot.get_guild(guild_id)
    if guild is None:
        return {"ok": False, "error": "guild_not_found"}
    member = (await get_or_fetch_member(guild, int(user_id))
              if str(user_id or "").isdigit() else None)
    if member is None:
        return {"ok": False, "error": "forbidden"}
    ctx = ActionContext(bot=bot, guild=guild, channel=None,
                        actor=Actor("dashboard", member=member))
    result = await runner.run("discord_automod.lockdown_lift", ctx, {})
    if not result.ok:
        return {"ok": False, "error": (result.reason or "unavailable").rsplit(".", 1)[-1]}
    return {"ok": True, "reopened": result.done.get("reopened", 0),
            "failed": result.done.get("failed", 0)}


def get_service(bot) -> AntiraidService:
    """One per bot: it holds the join history and the lockdown locks."""
    service = getattr(bot, "_antiraid", None)
    if service is None:
        service = bot._antiraid = AntiraidService(bot)
    return service
