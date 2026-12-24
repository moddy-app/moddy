"""Mass actions: work out who is concerned, then go through them (``bot.mass_actions``).

Two halves, never mixed:

* :func:`build_plan` only reads. It resolves the targets, sets aside whoever
  must not be touched, and the result waits in :class:`PlanStore` for the
  moderator's confirmation;
* :class:`MassActionRunner` works on the confirmed targets, stored in
  ``mass_actions``. An action can last hours: it saves its position every few
  seconds, renews a lease, continues after a restart and stops on demand.

Rate limits: one request at a time per action, all of them spaced by one shared
:class:`~core.massactions.core.Pacer`; discord.py waits for the limit of each route;
an outage or a global 429 is waited out with growing pauses, never counted as a
failed member straight away. See docs/features/MASS_ACTIONS.md.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
import uuid
from array import array
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

import aiohttp
import discord

from core.massactions.core import (
    ADD_ROLE, BAN, BULK_BAN, FAILED_SHOWN, KICK, LIST, PERMISSION, REMOVE_ROLE, ROLE_KINDS,
    UNBAN_ALL, Counts, Pacer, chunks, in_target, parse_members,
)
from utils.background import spawn

logger = logging.getLogger("moddy.mass_actions")

#: A confirmation older than this is refused: the server has changed since.
PLAN_TTL_S = 14 * 60
#: Above this size the members are read page by page instead of all at once, so
#: a huge server never sits whole in memory (docs/infra/RAILWAY.md).
STREAM_ABOVE = 20_000
#: Save + lease renewal, and how often the message follows (slower with time).
TICK_S = 5.0
#: Pauses before trying a request again when Discord is down or overloaded.
RETRY_DELAYS = (5, 10, 20, 40)
#: Targets in a row lost to an outage: the action is put down and taken up later.
OUTAGE_STREAK = 3
#: Refusals (403) in a row: Moddy lost its rights, going on would only burn the
#: 10,000 invalid requests per 10 minutes Discord allows the whole bot.
FORBIDDEN_STREAK = 5
#: Longer than this, the moderator is told when it ends.
NOTIFY_AFTER = timedelta(minutes=10)

_BAN_LIMIT = 30035
_GONE_ROLE, _GONE_GUILD = 10011, 10004


class PlanError(Exception):
    """A plan that cannot be made; ``code`` is a key of ``actions.reasons``."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Stop(Exception):
    """The whole action cannot go on. ``code``: ``commands.mass.stopped.<code>``."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Outage(Exception):
    """Discord did not answer, even after every retry."""


# --------------------------------------------------------------------------- #
# Plan
# --------------------------------------------------------------------------- #

@dataclass
class Plan:
    kind: str
    guild_id: int
    actor_id: int
    target: Optional[str] = None
    role_id: Optional[int] = None
    filter_role_id: Optional[int] = None
    reason: Optional[str] = None
    ids: array = field(default_factory=lambda: array("q"))
    counts: Counts = field(default_factory=Counts)
    token: str = ""
    created: float = field(default_factory=time.monotonic)


class PlanStore:
    """Plans waiting for a confirmation, in memory (one per moderator and server).

    Not persisted on purpose: a confirmation must be about the server as it is
    now, so a restart or a few minutes make it void ("run the command again").
    """

    def __init__(self):
        self._plans: Dict[str, Plan] = {}

    def add(self, plan: Plan) -> str:
        now = time.monotonic()
        self._plans = {token: other for token, other in self._plans.items()
                       if now - other.created < PLAN_TTL_S
                       and (other.guild_id, other.actor_id) != (plan.guild_id, plan.actor_id)}
        plan.token = secrets.token_hex(6)
        self._plans[plan.token] = plan
        return plan.token

    def get(self, token: str) -> Optional[Plan]:
        plan = self._plans.get(token)
        if plan is None or time.monotonic() - plan.created >= PLAN_TTL_S:
            return None
        return plan

    def pop(self, token: str) -> None:
        self._plans.pop(token, None)


def role_problem(guild, member, role) -> Optional[str]:
    """Why ``member`` / Moddy cannot give or take ``role`` (``actions.reasons`` key)."""
    if role is None:
        return "mass_role_unknown"
    if role.is_default() or role.managed:
        return "mass_role_managed"
    if guild.me is None or role >= guild.me.top_role:
        return "mass_role_above_bot"
    if member.id != guild.owner_id and role >= member.top_role:
        return "mass_role_above_member"
    return None


def _protected(guild, actor, member) -> bool:
    """A member this moderator / Moddy may not ban or kick."""
    if member.id in (guild.owner_id, actor.id, guild.me.id):
        return True
    if member.top_role >= guild.me.top_role:
        return True
    return actor.id != guild.owner_id and member.top_role >= actor.top_role


async def _whole_server(guild, on_progress):
    """Every member, a page at a time on a huge server."""
    from utils.members import fetch_all_members

    if guild.chunked or (guild.member_count or 0) <= STREAM_ABOVE:
        members = await fetch_all_members(guild)
        if members is None:
            raise PlanError("mass_members_unavailable")
        for member in members:
            yield member
        return
    seen = 0
    async for member in guild.fetch_members(limit=None):
        seen += 1
        if on_progress is not None and seen % 1000 == 0:
            await on_progress(seen, guild.member_count)
        yield member


async def _members_by_id(guild, ids: List[int]) -> Dict[int, Any]:
    found: Dict[int, Any] = {}
    for part in chunks(ids, 100):
        for member in await guild.query_members(user_ids=part, limit=100, cache=False):
            found[member.id] = member
    return found


async def build_plan(guild, actor, kind: str, *, target: Optional[str] = None, role=None,
                     filter_role_id: Optional[int] = None, members: Optional[str] = None,
                     member_ids: Optional[List[int]] = None, reason: Optional[str] = None,
                     on_progress: Optional[Callable[[int, int], Awaitable[None]]] = None) -> Plan:
    """Who the action would touch. Reads only. Raises :class:`PlanError`."""
    plan = Plan(kind=kind, guild_id=guild.id, actor_id=actor.id, target=target,
                role_id=getattr(role, "id", None), filter_role_id=filter_role_id, reason=reason)
    counts = plan.counts

    def consider(member) -> None:
        if kind in ROLE_KINDS:
            if any(r.id == role.id for r in member.roles) is (kind == ADD_ROLE):
                counts.unchanged += 1
            elif member.id == guild.me.id:
                counts.protected += 1   # its own roles may be what lets Moddy work
            else:
                plan.ids.append(member.id)
        elif _protected(guild, actor, member):
            counts.protected += 1
        else:
            plan.ids.append(member.id)

    try:
        if kind == UNBAN_ALL:
            async for ban in guild.bans(limit=None):
                plan.ids.append(ban.user.id)
                if on_progress is not None and len(plan.ids) % 1000 == 0:
                    await on_progress(len(plan.ids), 0)
        elif target == LIST:
            ids, counts.unreadable = parse_members(members)
            ids = list(dict.fromkeys([*(member_ids or ()), *ids]))
            if not ids:
                raise PlanError("mass_list_empty")
            found = await _members_by_id(guild, ids)
            for member_id in ids:
                if member_id in found:
                    consider(found[member_id])
                elif kind == BAN:
                    counts.outside += 1
                    plan.ids.append(member_id)
                else:
                    counts.unknown += 1
        else:
            async for member in _whole_server(guild, on_progress):
                if in_target(member, target, filter_role_id):
                    consider(member)
    except (asyncio.TimeoutError, discord.ClientException, discord.DiscordServerError) as exc:
        logger.warning("mass %s: could not read the targets of %s: %r", kind, guild.id, exc)
        raise PlanError("mass_members_unavailable") from exc
    return plan


# --------------------------------------------------------------------------- #
# Run
# --------------------------------------------------------------------------- #

@dataclass
class Job:
    """An action being worked on by this process."""

    id: int
    guild_id: int
    kind: str
    actor_id: int
    total: int
    created_at: datetime
    role_id: Optional[int] = None
    target: Optional[str] = None
    filter_role_id: Optional[int] = None
    reason: Optional[str] = None
    channel_id: Optional[int] = None
    message_id: Optional[int] = None
    status: str = "running"
    position: int = 0
    done: int = 0
    skipped: int = 0
    failed: int = 0
    failed_ids: List[int] = field(default_factory=list)
    cancelled_by: Optional[int] = None
    #: Why it stopped by itself, once it did.
    stop_code: Optional[str] = None
    finished: bool = False
    #: When and where this process took it (the speed is measured from there).
    started: float = field(default_factory=time.monotonic)
    started_at_position: int = 0
    targets: Any = field(default=(), repr=False)
    wake: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    task: Optional[asyncio.Task] = field(default=None, repr=False)

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Job":
        job = cls(**{**row, "failed_ids": list(row.get("failed_ids") or ())})
        job.started_at_position = job.position
        return job

    @property
    def eta(self) -> Optional[datetime]:
        """When it should end at the measured speed; None before it is known."""
        worked = self.position - self.started_at_position
        elapsed = time.monotonic() - self.started
        if worked < 10 or elapsed < 10 or self.position >= self.total:
            return None
        return datetime.now(timezone.utc) + timedelta(
            seconds=(self.total - self.position) * elapsed / worked)

    async def pause(self, seconds: float) -> None:
        """Sleep, cut short by a cancellation."""
        try:
            await asyncio.wait_for(self.wake.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass


class MassActionRunner:
    """Every mass action this process is working on."""

    def __init__(self, bot):
        self.bot = bot
        self.plans = PlanStore()
        self.pacer = Pacer()
        self.jobs: Dict[int, Job] = {}
        #: Ended, but the row could not be deleted (database down).
        self._to_delete: set = set()
        #: Identifies this process in the lease.
        self.runner = uuid.uuid4().hex

    # -- lifecycle ----------------------------------------------------------- #

    async def reserve(self, plan: Plan) -> Optional[Job]:
        """Store a confirmed plan. ``None``: an action already runs on this server."""
        row = await self.bot.db.create_mass_action(
            guild_id=plan.guild_id, kind=plan.kind, role_id=plan.role_id,
            actor_id=plan.actor_id, target=plan.target, filter_role_id=plan.filter_role_id,
            reason=plan.reason, targets=plan.ids, runner=self.runner)
        if row is None:
            return None
        job = Job.from_row(row)
        job.targets = plan.ids
        return job

    async def launch(self, job: Job, message) -> None:
        """Start a reserved action, followed on ``message``."""
        await self.bot.db.start_mass_action(job.id, message.channel.id, message.id)
        job.channel_id, job.message_id = message.channel.id, message.id
        job.status = "running"
        self._start(job)

    def _start(self, job: Job) -> None:
        self.jobs[job.id] = job
        job.started = time.monotonic()
        job.task = spawn(self._run(job), name=f"mass-action-{job.id}")

    async def resume_stale(self) -> int:
        """Continue the actions a restart interrupted. Called every 30 seconds."""
        for action_id in list(self._to_delete):
            await self.bot.db.delete_mass_action(action_id, self.runner)
            self._to_delete.discard(action_id)
        rows = await self.bot.db.claim_mass_actions(self.runner, exclude=list(self.jobs))
        for row in rows:
            guild = self.bot.get_guild(row["guild_id"])
            if guild is None or guild.unavailable or guild.me is None:
                continue    # leased for a minute, then tried again
            try:
                job = Job.from_row(row)
                job.targets = array("q", await self.bot.db.get_mass_action_targets(job.id))
                logger.info("mass %s: resumed in %s at %s/%s", job.kind, job.guild_id,
                            job.position, job.total)
                self._start(job)
            except Exception:  # noqa: BLE001 - one server never blocks the others
                logger.exception("Could not resume mass action %s", row["id"])
        return len(rows)

    async def cancel(self, action_id: int, user_id: int) -> Optional[Job]:
        """Stop an action, wherever it runs. ``None`` when it is over."""
        row = await self.bot.db.cancel_mass_action(action_id, user_id)
        if row is None:
            return None
        job = self.jobs.get(action_id)
        if job is None:
            # Between two processes: whoever takes it over sees ``cancelled_by``.
            return Job.from_row(row)
        job.cancelled_by = row["cancelled_by"]
        job.wake.set()
        return job

    async def drop_guild(self, guild_id: int) -> None:
        """Moddy left the server: nothing more to do there."""
        for job in [j for j in self.jobs.values() if j.guild_id == guild_id]:
            if job.task is not None:
                job.task.cancel()
        await self.bot.db.delete_guild_mass_action(guild_id)

    async def close(self) -> None:
        """The process stops: save where we are, the next one continues."""
        jobs = list(self.jobs.values())
        for job in jobs:
            if job.task is not None:
                job.task.cancel()
        await asyncio.gather(*(j.task for j in jobs if j.task), return_exceptions=True)
        for job in jobs:
            try:
                await self.bot.db.release_mass_action(job.id, self.runner)
            except Exception as exc:  # noqa: BLE001 - taken over a minute later instead
                logger.warning("mass action %s not released: %s", job.id, exc)

    # -- one action ---------------------------------------------------------- #

    async def _run(self, job: Job) -> None:
        self._quiet_logs(job)
        worker = asyncio.ensure_future(self._work(job))
        ticker = asyncio.ensure_future(self._tick(job, worker))
        suspended = False
        try:
            await worker
        except Stop as stop:
            job.stop_code = stop.code
        except Outage:
            suspended = True
            logger.warning("mass %s in %s: Discord unavailable, continued later",
                           job.kind, job.guild_id)
        except asyncio.CancelledError:
            suspended = True
            if not worker.done():   # this task was cancelled: the process stops
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
        except Exception:  # noqa: BLE001 - never leave a card "in progress"
            logger.exception("mass %s crashed in %s", job.kind, job.guild_id)
            job.stop_code = "bug"
        finally:
            ticker.cancel()
            await asyncio.gather(ticker, return_exceptions=True)
            if suspended:
                await self._save(job)
                self.jobs.pop(job.id, None)
        if not suspended:
            await self._finish(job)

    async def _finish(self, job: Job) -> None:
        job.finished = True
        if await self._save(job) is False:
            self.jobs.pop(job.id, None)
            return      # another process has it, and will finish it
        await self.refresh(job)
        try:
            await self.bot.db.delete_mass_action(job.id, self.runner)
        except Exception as exc:  # noqa: BLE001
            logger.warning("mass action %s ended but its row stays: %s", job.id, exc)
            self._to_delete.add(job.id)
        self.jobs.pop(job.id, None)
        logger.info("mass %s: guild=%s actor=%s total=%s done=%s skipped=%s failed=%s "
                    "cancelled_by=%s stop=%s", job.kind, job.guild_id, job.actor_id, job.total,
                    job.done, job.skipped, job.failed, job.cancelled_by, job.stop_code)
        await self._log(job)
        await self._notify(job)

    async def _save(self, job: Job) -> Optional[bool]:
        """True saved, False the action is not ours any more, None unknown (DB down)."""
        try:
            state = await self.bot.db.save_mass_action(
                job.id, self.runner, position=job.position, done=job.done, skipped=job.skipped,
                failed=job.failed, failed_ids=job.failed_ids)
        except Exception as exc:  # noqa: BLE001 - the work goes on, saved at the next tick
            logger.warning("mass action %s not saved: %s", job.id, exc)
            return None
        if state is None:
            return False
        if state["cancelled_by"] and not job.cancelled_by:
            job.cancelled_by = state["cancelled_by"]
            job.wake.set()
        return True

    async def _tick(self, job: Job, worker: asyncio.Future) -> None:
        """Save, renew the lease and follow the message, whatever the worker does
        (it may be waiting several minutes for a rate limit)."""
        shown = 0.0
        while True:
            await asyncio.sleep(TICK_S)
            if await self._save(job) is False:
                logger.info("mass action %s is not ours any more", job.id)
                worker.cancel()
                return
            self._quiet_logs(job)
            now = time.monotonic()
            age = now - job.started
            every = TICK_S if age < 300 else 15 if age < 1800 else 30
            if now - shown >= every - 1:
                shown = now
                await self.refresh(job)

    # -- the work ------------------------------------------------------------ #

    async def _work(self, job: Job) -> None:
        guild = self.bot.get_guild(job.guild_id)
        if guild is None:
            raise Outage()
        audit = await self._audit_reason(job, guild)
        refused = outage = 0
        while job.position < job.total and not job.cancelled_by:
            self._check_rights(job, guild)
            bulk = job.kind == BAN and guild.me.guild_permissions.manage_guild
            batch = list(job.targets[job.position:job.position + (BULK_BAN if bulk else 1)])
            try:
                if len(batch) > 1:
                    results = await self._bulk_ban(job, guild, batch, audit)
                else:
                    results = {batch[0]: await self._one(job, guild, batch[0], audit)}
                outage = 0
            except Outage:
                if job.cancelled_by:
                    break       # given up because of the stop: not a failure
                outage += 1
                if outage >= OUTAGE_STREAK or len(batch) > 1:
                    # Discord is down, not these members: come back to them later.
                    self._rewind(job, outage - 1)
                    raise
                results = {batch[0]: "failed"}
            except discord.Forbidden:
                results = {member_id: "failed" for member_id in batch}
                refused += 1
                if refused >= FORBIDDEN_STREAK or len(batch) > 1:
                    self._count(job, results)
                    raise Stop("forbidden")
            else:
                refused = 0
            self._count(job, results)
            if job.kind == BAN:
                # Replaying a ban after a crash would record its case twice.
                await self._save(job)

    @staticmethod
    def _count(job: Job, results: Dict[int, str]) -> None:
        for member_id, outcome in results.items():
            setattr(job, outcome, getattr(job, outcome) + 1)
            if outcome == "failed" and len(job.failed_ids) < FAILED_SHOWN:
                job.failed_ids.append(member_id)
        job.position += len(results)

    @staticmethod
    def _rewind(job: Job, count: int) -> None:
        if count <= 0:
            return
        job.position -= count
        job.failed -= count
        again = set(job.targets[job.position:job.position + count])
        job.failed_ids = [i for i in job.failed_ids if i not in again]

    def _check_rights(self, job: Job, guild) -> None:
        """What the cache already knows, before spending a request on a refusal."""
        me = guild.me
        if guild.unavailable or me is None:
            raise Outage()      # Discord lost the server for now, not our rights
        if not getattr(me.guild_permissions, PERMISSION[job.kind]):
            raise Stop("forbidden")
        if job.kind in ROLE_KINDS:
            role = guild.get_role(job.role_id)
            if role is None:
                raise Stop("role_gone")
            if role >= me.top_role:
                raise Stop("forbidden")

    async def _request(self, job: Job, call: Callable[[], Awaitable[Any]]) -> Any:
        """One paced request; waits out an outage or a global rate limit."""
        for delay in (*RETRY_DELAYS, None):
            await self.pacer.wait()
            try:
                return await call()
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                error: Exception = exc
            except discord.HTTPException as exc:
                if exc.status != 429 and (exc.status < 500 or exc.code == 500000):
                    raise
                error = exc
            logger.info("mass %s in %s: %r, retry in %ss", job.kind, job.guild_id, error, delay)
            if delay is None or job.cancelled_by:
                break
            await job.pause(delay)
        raise Outage()

    async def _one(self, job: Job, guild, member_id: int, audit: str) -> str:
        http, user = self.bot.http, discord.Object(id=member_id)
        calls = {
            # By id: the members are not in the cache (no startup chunk).
            ADD_ROLE: lambda: http.add_role(guild.id, member_id, job.role_id, reason=audit),
            REMOVE_ROLE: lambda: http.remove_role(guild.id, member_id, job.role_id, reason=audit),
            UNBAN_ALL: lambda: guild.unban(user, reason=audit),
            KICK: lambda: guild.kick(user, reason=audit),
            BAN: lambda: guild.ban(user, reason=audit, delete_message_seconds=0),
        }
        if job.kind in (BAN, UNBAN_ALL):
            self._mark_initiated(job, [member_id])
        try:
            await self._request(job, calls[job.kind])
        except discord.Forbidden:
            raise
        except discord.HTTPException as exc:
            return self._refusal(job, member_id, exc)
        finally:
            if job.kind in (BAN, UNBAN_ALL):
                self._mark_initiated(job, [member_id], settle=True)
        await self._record_cases(job, [member_id])
        return "done"

    @staticmethod
    def _refusal(job: Job, member_id: int, exc: discord.HTTPException) -> str:
        """What a 4xx about one member means for the action."""
        if exc.code == _GONE_ROLE:
            raise Stop("role_gone")
        if exc.code == _GONE_GUILD:
            raise Stop("forbidden")
        if exc.code == _BAN_LIMIT:
            raise Stop("ban_limit")
        if isinstance(exc, discord.NotFound):
            return "skipped"        # left, or already unbanned, in the meantime
        logger.info("mass %s: %s refused in %s: %s", job.kind, member_id, job.guild_id, exc)
        return "failed"

    async def _bulk_ban(self, job: Job, guild, batch: List[int], audit: str) -> Dict[int, str]:
        self._mark_initiated(job, batch)
        try:
            answer = await self._request(job, lambda: guild.bulk_ban(
                [discord.Object(id=i) for i in batch], reason=audit, delete_message_seconds=0))
            banned = {user.id for user in answer.banned}
        except discord.Forbidden:
            raise
        except discord.HTTPException as exc:
            if exc.code != 500000:      # 500000: none of them could be banned
                self._refusal(job, 0, exc)
            banned = set()
        finally:
            self._mark_initiated(job, batch, settle=True)
        await self._record_cases(job, [i for i in batch if i in banned])

        results = {}
        for member_id in batch:
            if member_id in banned:
                results[member_id] = "done"
                continue
            # Discord does not say why: already banned is not a failure.
            try:
                await self._request(job, lambda i=member_id: guild.fetch_ban(
                    discord.Object(id=i)))
                results[member_id] = "skipped"
            except (discord.HTTPException, Outage):
                results[member_id] = "failed"
        return results

    # -- cases --------------------------------------------------------------- #

    def _mark_initiated(self, job: Job, ids: List[int], *, settle: bool = False) -> None:
        """Tell ``cogs/case_sync.py`` these audit entries are ours: the case is
        recorded here, in the moderator's name. Marks outlive a long wait for
        the rate limit, then the usual 10 seconds once the request is over."""
        store = getattr(self.bot, "_moddy_initiated_sanctions", None)
        if store is None:
            store = self.bot._moddy_initiated_sanctions = {}
        action = "ban" if job.kind == BAN else "unban"
        for member_id in ids:
            key = (job.guild_id, member_id, action)
            if not settle:
                store[key] = time.time() + 3600
            elif key in store:
                store[key] = time.time()
        if settle:
            now = time.time()
            for key in [k for k, at in store.items() if k[0] == job.guild_id and now - at > 60]:
                del store[key]

    async def _record_cases(self, job: Job, ids: List[int]) -> None:
        cases = getattr(self.bot, "cases", None)
        if cases is None or job.kind not in (BAN, UNBAN_ALL):
            return
        common = {"action": "ban", "scope_id": job.guild_id}
        # The same after a restart, so one mass ban stays one group of cases.
        group = uuid.uuid5(uuid.NAMESPACE_OID, f"moddy-mass-action:{job.guild_id}:{job.id}")
        for member_id in ids:
            try:
                if job.kind == BAN:
                    await cases.record_sanction(
                        "guild", subject_id=member_id, issuer_type="discord_user",
                        issuer_id=job.actor_id, reason=job.reason or await self._no_reason(job),
                        group_id=group, **common)
                else:
                    await cases.revoke_sanction(
                        "guild", subject_id=member_id, by_type="discord_user",
                        by_id=job.actor_id, **common)
            except Exception as exc:  # noqa: BLE001 - the ban itself is done
                logger.error("mass %s: case of %s not updated: %s", job.kind, member_id, exc)

    # -- texts, message, logs ------------------------------------------------ #

    async def _locale(self, guild) -> str:
        from utils.guild_language import guild_locale
        return await guild_locale(self.bot, guild)

    async def _no_reason(self, job: Job) -> str:
        from utils.i18n import t
        return t("commands.mass.no_reason",
                 locale=await self._locale(self.bot.get_guild(job.guild_id)))

    async def _audit_reason(self, job: Job, guild) -> str:
        from utils.i18n import t
        text = t(f"commands.mass.audit.{job.kind}", locale=await self._locale(guild),
                 moderator=job.actor_id)
        return (f"{text}: {job.reason}" if job.reason else text)[:512]

    async def refresh(self, job: Job) -> None:
        """Redraw the message everyone follows. Never raises."""
        from utils.mass_action_views import build_progress

        if job.message_id is None:
            return
        guild = self.bot.get_guild(job.guild_id)
        try:
            channel = self.bot.get_partial_messageable(job.channel_id, guild_id=job.guild_id)
            await channel.get_partial_message(job.message_id).edit(
                view=build_progress(job, await self._locale(guild)),
                allowed_mentions=discord.AllowedMentions.none())
        except discord.NotFound:
            job.message_id = None       # deleted: the action goes on, /mass says it runs
        except Exception as exc:  # noqa: BLE001
            logger.info("mass action %s: message not updated: %r", job.id, exc)

    async def _notify(self, job: Job) -> None:
        """An edit notifies nobody: after a long action, tell the moderator."""
        from utils.mass_action_views import build_notice

        if job.channel_id is None or datetime.now(timezone.utc) - job.created_at < NOTIFY_AFTER:
            return
        guild = self.bot.get_guild(job.guild_id)
        try:
            channel = self.bot.get_partial_messageable(job.channel_id, guild_id=job.guild_id)
            reference = (channel.get_partial_message(job.message_id).to_reference(
                fail_if_not_exists=False) if job.message_id else None)
            await channel.send(
                view=build_notice(job, await self._locale(guild)), reference=reference,
                allowed_mentions=discord.AllowedMentions(
                    users=[discord.Object(id=job.actor_id)], roles=False, everyone=False,
                    replied_user=False))
        except Exception as exc:  # noqa: BLE001 - Moddy may not be able to write there
            logger.info("mass action %s: end not announced: %r", job.id, exc)

    def _logs(self):
        return getattr(self.bot.get_cog("ServerLogs"), "service", None)

    def _quiet_logs(self, job: Job) -> None:
        """One log for the whole action instead of one per member."""
        logs = self._logs()
        if logs is not None and job.kind in (*ROLE_KINDS, UNBAN_ALL):
            logs.mute_bulk(job.guild_id, job.kind, job.role_id)

    async def _log(self, job: Job) -> None:
        logs = self._logs()
        if logs is None or job.kind not in (*ROLE_KINDS, UNBAN_ALL) or not job.done:
            return
        from core.serverlogs.listeners.members import log_mass_action

        guild = self.bot.get_guild(job.guild_id)
        try:
            actor = guild.get_member(job.actor_id) or await self.bot.fetch_user(job.actor_id)
            await log_mass_action(logs, guild, job.kind, role=guild.get_role(job.role_id or 0),
                                  actor=actor, count=job.done, reason=job.reason)
        except Exception as exc:  # noqa: BLE001
            logger.warning("mass action %s not logged: %r", job.id, exc)
