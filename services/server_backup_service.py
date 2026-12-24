"""Server backups: the Discord side of ``core/serverbackup/`` (``bot.backups``).

* :meth:`BackupService.create` reads the structure through the API (never the
  cache alone) and stores it with its pictures.
* :meth:`BackupService.prepare` computes what a restoration would do, from a
  Moddy backup or a Discord template.
* :meth:`BackupService.start` checks everything again, writes the job row, then
  runs :class:`Restorer` in the background: safety backup first, then roles,
  channels, permissions, settings, emojis, stickers, modules, deletions last.

A step Discord refuses costs that step only and is reported. A restoration cut
by a restart is found by its stale heartbeat (:meth:`sweep`) and reported to
the owner; running it again finishes the work, what is already right is skipped.
See docs/features/SERVER_BACKUPS.md.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import discord

from core.serverbackup import code as codes
from core.serverbackup import elements as el
from core.serverbackup import plan as planner
from core.serverbackup import snapshot as snap
from core.serverbackup import template as templates
from core.serverbackup.plan import CREATE, DELETE, UPDATE, Facts, Op, Plan
from core.serverbackup.remap import graft_messages, remap

logger = logging.getLogger("moddy.backups")

#: Backups a server can keep (the automatic safety backup is not counted).
FREE_LIMIT, PREMIUM_LIMIT = 3, 15
MAX_NAME = 60
#: Pictures of one backup, all together.
MAX_ASSETS = 25 * 1024 * 1024

#: discord.py waits out rate limits by itself; past this, the restoration stops
#: and says so instead of hanging for hours (role creation: 250 a day).
CALL_TIMEOUT = 120.0
#: Once *Stop* is pressed, how long the action in progress has to finish. Longer
#: means it is waiting for a rate limit: it was not sent.
STOP_GRACE = 15.0
#: Pause between two writes, so a restoration never eats the bot's global limit.
PAUSE = 0.35
HEARTBEAT = 20.0
STALE_AFTER = 90
PROGRESS_EVERY = 4.0

_PREPARED_TTL, _PREPARED_MAX = 600.0, 40
CDN = "https://cdn.discordapp.com"


class BackupError(Exception):
    """An expected refusal. ``code``: a key under ``actions.reasons``."""

    def __init__(self, code: str, **info: Any):
        super().__init__(code)
        self.code, self.info = code, info


@dataclass
class Source:
    """What can be restored: a Moddy backup, or a Discord template."""

    ref: str                       # what buttons carry (core.serverbackup.code)
    kind: str                      # manual | auto | template
    name: str
    guild_name: str
    elements: List[str]
    counts: Dict[str, int]
    snapshot: Dict[str, Any] = field(repr=False)
    created_at: Any = None
    author_id: Optional[int] = None
    guild_id: Optional[int] = None
    code: Optional[str] = None     # never set for a template
    size_bytes: int = 0
    backup_id: Optional[str] = None


@dataclass
class Prepared:
    source: Source
    elements: List[str]
    replace: bool
    plan: Plan
    live: Dict[str, Any] = field(repr=False)
    facts: Facts = field(repr=False)


def ref_of(row: Dict[str, Any]) -> str:
    return f"b.{row['id']}"


def source_of(row: Dict[str, Any]) -> Source:
    return Source(ref=ref_of(row), kind=row["kind"], name=row["name"],
                  guild_name=row["guild_name"], elements=row["elements"], counts=row["counts"],
                  snapshot=row["snapshot"], created_at=row["created_at"],
                  author_id=row["author_id"], guild_id=row["guild_id"], code=row["code"],
                  size_bytes=row["size_bytes"], backup_id=row["id"])


def _data_uri(data: bytes) -> str:
    kind = "png"
    if data[:3] == b"GIF":
        kind = "gif"
    elif data[:2] == b"\xff\xd8":
        kind = "jpeg"
    elif data[8:12] == b"WEBP":
        kind = "webp"
    return f"data:image/{kind};base64,{base64.b64encode(data).decode()}"


def asset_urls(data: Dict[str, Any]) -> Dict[str, str]:
    """``{asset key: CDN url}`` of every picture a snapshot refers to."""
    out: Dict[str, str] = {}
    guild_id = data["guild"]["id"]
    folders = {"icon": "icons", "banner": "banners", "splash": "splashes",
               "discovery_splash": "discovery-splashes"}
    for key, value in (data["settings"].get("images") or {}).items():
        ext = "gif" if str(value).startswith("a_") else "png"
        size = 1024 if key == "icon" else 2048
        out[key] = f"{CDN}/{folders[key]}/{guild_id}/{value}.{ext}?size={size}"
    for role in data["roles"]:
        if role.get("icon"):
            out[f"role:{role['id']}"] = f"{CDN}/role-icons/{role['id']}/{role['icon']}.png?size=128"
    for emoji in data["emojis"]:
        ext = "gif" if emoji["animated"] else "png"
        out[f"emoji:{emoji['id']}"] = f"{CDN}/emojis/{emoji['id']}.{ext}"
    for sticker in data["stickers"]:
        if sticker["format_type"] == 4:
            url = f"https://media.discordapp.net/stickers/{sticker['id']}.gif"
        else:
            url = f"{CDN}/stickers/{sticker['id']}.{'json' if sticker['format_type'] == 3 else 'png'}"
        out[f"sticker:{sticker['id']}"] = url
    return out


class BackupService:
    def __init__(self, bot):
        self.bot = bot
        self._creating: set = set()
        #: job id -> what is being applied right now, by this process.
        self.running: Dict[str, "Restorer"] = {}
        self._prepared: "OrderedDict[Tuple[int, int], Tuple[float, Prepared]]" = OrderedDict()

    @property
    def db(self):
        db = getattr(self.bot, "db", None)
        if db is None or getattr(db, "pool", True) is None:
            raise BackupError("backup_unavailable")
        return db.backups

    # ------------------------------------------------------------------ #
    # Reading a server
    # ------------------------------------------------------------------ #

    async def capture(self, guild: discord.Guild, elements: List[str]) -> Tuple[Dict[str, Any], int]:
        """``(snapshot, channels Moddy cannot see)``."""
        from utils.bot_permissions import CHANNEL_OBFUSCATED_FLAG

        http = self.bot.http

        async def nothing():
            return []

        raw_guild, roles, channels, emojis, stickers = await asyncio.wait_for(asyncio.gather(
            http.get_guild(guild.id, with_counts=False), http.get_roles(guild.id),
            http.get_all_guild_channels(guild.id),
            http.get_all_custom_emojis(guild.id) if el.EMOJIS in elements else nothing(),
            http.get_all_guild_stickers(guild.id) if el.STICKERS in elements else nothing(),
        ), CALL_TIMEOUT)

        def visible(raw) -> bool:
            if int(raw.get("flags") or 0) & CHANNEL_OBFUSCATED_FLAG:
                return False
            cached = guild.get_channel(int(raw["id"]))
            return cached is None or cached.permissions_for(guild.me).view_channel

        shown = [c for c in channels if visible(c)]
        ids = {int(c["id"]) for c in shown}
        hidden = len({c.id for c in guild.channels} | {int(c["id"]) for c in channels}) - len(ids)
        modules, language = {}, None
        if el.MODULES in elements:
            modules, language = await self._modules(guild)
        return snap.build(guild=raw_guild, roles=roles, channels=shown, emojis=emojis,
                          stickers=stickers, elements=elements, bot_id=self.bot.user.id,
                          modules=modules, language=language), hidden

    async def _modules(self, guild) -> Tuple[Dict[str, Any], Optional[str]]:
        manager = self.bot.module_manager
        row = await self.bot.db.get_guild(guild.id)
        stored = manager.stored_modules(row, guild.id)
        mine = {k: v for k, v in stored.items()
                if v and k in manager.registered_modules and manager.owns(v)}
        settings = ((row or {}).get("data") or {}).get("settings") or {}
        return mine, settings.get("language")

    async def _pictures(self, data: Dict[str, Any]) -> Tuple[Dict[str, bytes], int]:
        """``(pictures, how many could not be kept)``."""
        gate, assets, total, lost = asyncio.Semaphore(6), {}, 0, 0

        async def read(key: str, url: str):
            nonlocal total, lost
            async with gate:
                try:
                    if total >= MAX_ASSETS:
                        raise ValueError("too heavy")
                    content = await asyncio.wait_for(self.bot.http.get_from_cdn(url), 20)
                    if total + len(content) > MAX_ASSETS:
                        raise ValueError("too heavy")
                except (discord.DiscordException, asyncio.TimeoutError, OSError, ValueError) as exc:
                    logger.info("Backup picture %s not kept: %s", key, exc)
                    lost += 1
                    return
                total += len(content)
                assets[key] = content

        await asyncio.gather(*(read(k, u) for k, u in asset_urls(data).items()))
        return assets, lost

    # ------------------------------------------------------------------ #
    # Backups
    # ------------------------------------------------------------------ #

    async def limit(self, guild_id: int) -> int:
        from utils.subscription import is_guild_premium
        try:
            return PREMIUM_LIMIT if await is_guild_premium(self.bot, guild_id) else FREE_LIMIT
        except Exception:  # noqa: BLE001 - never refuse everything for that
            logger.warning("Premium state of %s unknown, free limit applied", guild_id, exc_info=True)
            return FREE_LIMIT

    async def create(self, guild: discord.Guild, author_id: int, name: str, elements: List[str],
                     *, kind: str = "manual") -> Tuple[Dict[str, Any], Dict[str, int]]:
        """``(stored row, {"hidden": …, "pictures": …} left out)``."""
        elements = el.for_capture(elements)
        if not elements:
            raise BackupError("backup_no_element")
        db, limit = self.db, None
        if kind == "manual":
            limit = await self.limit(guild.id)
            if await db.count(guild.id) >= limit:
                raise BackupError("backup_limit", max=limit)
            if guild.id in self._creating:
                raise BackupError("backup_busy")
        self._creating.add(guild.id)
        try:
            data, hidden = await self.capture(guild, elements)
            pictures, lost = await self._pictures(data)
            row = await db.create(
                code=codes.new_code(), guild_id=guild.id, guild_name=guild.name,
                name=(name or "").strip()[:MAX_NAME] or guild.name[:MAX_NAME], author_id=author_id,
                kind=kind, elements=elements, version=snap.VERSION, snapshot=data,
                counts=snap.counts(data), assets=pictures, limit=limit)
        except asyncio.TimeoutError:
            raise BackupError("backup_unavailable") from None
        finally:
            self._creating.discard(guild.id)
        if row is None:
            raise BackupError("backup_limit", max=limit)
        return row, {"hidden": hidden if set(elements) & {el.CHANNELS} else 0, "pictures": lost}

    async def find(self, text: str) -> Source:
        """What a code, a Discord template link or a button reference stands for."""
        parsed = codes.parse(text)
        if parsed is None:
            raise BackupError("backup_unknown")
        if parsed.kind == codes.TEMPLATE:
            return await self._template_source(parsed.value)
        row = await (self.db.get(parsed.value) if parsed.kind == codes.BACKUP_ID
                     else self.db.by_code(parsed.value))
        if row is None:
            raise BackupError("backup_unknown")
        if row["version"] > snap.VERSION:
            raise BackupError("backup_version")
        return source_of(row)

    async def delete(self, guild_id: int, text: str) -> Dict[str, Any]:
        source = await self.find(text)
        if source.kind == "template" or source.guild_id != guild_id:
            raise BackupError("backup_unknown")
        row = await self.db.delete(source.backup_id, guild_id)
        if row is None:
            raise BackupError("backup_unknown")
        return row

    # ------------------------------------------------------------------ #
    # Discord templates
    # ------------------------------------------------------------------ #

    async def _template_source(self, code: str) -> Source:
        try:
            payload = await asyncio.wait_for(self.bot.http.get_template(code), 15)
            data = templates.to_snapshot(payload)
        except discord.NotFound:
            raise BackupError("template_unknown") from None
        except (discord.HTTPException, asyncio.TimeoutError):
            raise BackupError("backup_unavailable") from None
        except (KeyError, TypeError, ValueError):
            logger.warning("Template %s could not be read", code, exc_info=True)
            raise BackupError("template_unknown") from None
        return Source(ref=f"t.{payload['code']}", kind="template", name=payload["name"],
                      guild_name=data["guild"]["name"], elements=list(el.TEMPLATE_ELEMENTS),
                      counts=snap.counts(data), snapshot=data,
                      created_at=discord.utils.parse_time(payload.get("updated_at")),
                      author_id=int(payload["creator_id"]) if payload.get("creator_id") else None)

    async def template(self, guild: discord.Guild) -> Optional[Dict[str, Any]]:
        """The template of this server (Discord allows one), or None."""
        found = await self.bot.http.guild_templates(guild.id)
        return found[0] if found else None

    async def publish_template(self, guild: discord.Guild) -> Tuple[Dict[str, Any], bool]:
        """Create the template, or bring it up to date. ``(template, created)``."""
        current = await self.template(guild)
        if current:
            return await self.bot.http.sync_template(guild.id, current["code"]), False
        return await self.bot.http.create_template(guild.id, {"name": guild.name[:100]}), True

    async def share_template(self, guild: discord.Guild) -> Dict[str, Any]:
        """The ``discord.new`` link given with a full backup: ``{"code"}``, or
        ``{"error"}``. Never raises: the backup itself is already stored."""
        if not guild.me.guild_permissions.manage_guild:
            return {"error": "permission"}
        try:
            raw, created = await asyncio.wait_for(self.publish_template(guild), 30)
        except (discord.HTTPException, asyncio.TimeoutError) as exc:
            logger.info("Template of %s not refreshed: %s", guild.id, exc)
            return {"error": "discord"}
        return {"code": raw["code"], "created": created}

    async def edit_template(self, guild: discord.Guild, name: str, description: str
                            ) -> Dict[str, Any]:
        """The name and description Discord shows on the link. The code itself is
        drawn by Discord and cannot be chosen."""
        current = await self.template(guild)
        if current is None:
            raise BackupError("template_none")
        return await self.bot.http.edit_template(guild.id, current["code"], {
            "name": name.strip() or guild.name[:100], "description": description.strip() or None})

    async def delete_template(self, guild: discord.Guild) -> bool:
        current = await self.template(guild)
        if current is None:
            return False
        await self.bot.http.delete_template(guild.id, current["code"])
        return True

    # ------------------------------------------------------------------ #
    # Preparing a restoration
    # ------------------------------------------------------------------ #

    def _facts(self, guild: discord.Guild, hidden: int) -> Facts:
        me = guild.me
        permissions = me.guild_permissions
        protected = {getattr(guild, name, None) for name in (
            "rules_channel", "public_updates_channel", "safety_alerts_channel")}
        return Facts(
            guild_id=guild.id, bot_id=self.bot.user.id, bot_top=me.top_role.position,
            bot_permissions=permissions.value, bot_admin=permissions.administrator,
            bot_roles=frozenset(str(r.id) for r in me.roles), features=frozenset(guild.features),
            emoji_limit=guild.emoji_limit, sticker_limit=guild.sticker_limit,
            bitrate_limit=int(guild.bitrate_limit), hidden_channels=hidden,
            protected_channels=frozenset(str(c.id) for c in protected if c))

    async def prepare(self, guild: discord.Guild, source: Source, elements: List[str],
                      replace: bool) -> Prepared:
        """What restoring ``source`` here would do. Changes nothing."""
        chosen = [e for e in el.clean(elements) if e in source.elements]
        if not chosen:
            raise BackupError("backup_no_element")
        missing = [p for p in el.required_permissions(chosen)
                   if not getattr(guild.me.guild_permissions, p, False)]
        if missing:
            raise BackupError("bot_perms", permissions=missing)
        try:
            live, hidden = await self.capture(guild, list(el.ELEMENTS))
        except asyncio.TimeoutError:
            raise BackupError("backup_unavailable") from None
        facts = self._facts(guild, hidden)
        plan = planner.compute(source.snapshot, live, facts, chosen, replace=replace)
        return Prepared(source, chosen, replace, plan, live, facts)

    def remember(self, guild_id: int, user_id: int, prepared: Prepared) -> None:
        """Kept a few minutes: the final modal must open within 3 seconds."""
        self._prepared[guild_id, user_id] = (time.monotonic() + _PREPARED_TTL, prepared)
        self._prepared.move_to_end((guild_id, user_id))
        while len(self._prepared) > _PREPARED_MAX:
            self._prepared.popitem(last=False)

    def recall(self, guild_id: int, user_id: int) -> Optional[Prepared]:
        expires, prepared = self._prepared.get((guild_id, user_id), (0.0, None))
        return prepared if expires > time.monotonic() else None

    # ------------------------------------------------------------------ #
    # Restoring
    # ------------------------------------------------------------------ #

    async def start(self, guild: discord.Guild, actor, source: Source, elements: List[str],
                    replace: bool, *, confirm_name: str, digest: str, locale: str,
                    progress: Optional[Callable[["Restorer"], Awaitable[None]]] = None
                    ) -> Dict[str, Any]:
        """Check everything one last time and start in the background."""
        if actor.id != guild.owner_id:
            raise BackupError("backup_owner_only")
        if (confirm_name or "").strip() != guild.name.strip():
            raise BackupError("backup_wrong_name")
        prepared = await self.prepare(guild, source, elements, replace)
        plan = prepared.plan
        if plan.digest != digest:
            raise BackupError("backup_changed")
        if plan.blockers:
            raise BackupError(plan.blockers[0])
        if plan.empty:
            raise BackupError("backup_nothing")
        job = await self.db.start_job(guild_id=guild.id, actor_id=actor.id, source_ref=source.ref,
                                      total=len(plan.ops), locale=locale)
        if job is None:
            raise BackupError("backup_running")
        self._prepared.pop((guild.id, actor.id), None)
        restorer = self.running[job["id"]] = Restorer(
            self, guild, actor, prepared, job, locale, progress)
        self.bot.spawn(restorer.run(), name=f"backup-restore-{guild.id}")
        return job

    async def stop(self, guild: discord.Guild, actor, job_id: str, *,
                   progress: Optional[Callable[["Restorer"], Awaitable[None]]] = None) -> "Restorer":
        """Ask a running restoration to stop after the action in progress."""
        if actor.id != guild.owner_id:
            raise BackupError("backup_owner_only")
        restorer = self.running.get(job_id)
        if restorer is None or restorer.guild.id != guild.id:
            raise BackupError("backup_not_running")
        await restorer.stop(progress)
        return restorer

    async def sweep(self) -> int:
        """Report the restorations a restart cut short."""
        jobs = await self.db.claim_interrupted(STALE_AFTER)
        for job in jobs:
            try:
                await self.report(job["guild_id"], job["actor_id"], "interrupted", job["report"],
                                  job["safety_id"], job["locale"] or "en-US",
                                  source_name=(job["report"] or {}).get("source") or "-")
            except Exception:  # noqa: BLE001 - one report must not lose the others
                logger.exception("Interrupted restoration %s not reported", job["id"])
        return len(jobs)

    async def report(self, guild_id: int, actor_id: int, status: str, report: Dict[str, Any],
                     safety_id: Optional[str], locale: str, *, source_name: str) -> Any:
        """Tell the owner how it ended: DM, server log, dashboard."""
        from utils.backup_views import result_content

        guild = self.bot.get_guild(guild_id)
        safety = await self.db.get(safety_id) if safety_id else None
        await self.publish({"type": "backup_restore_finished", "guild_id": guild_id,
                            "status": status, "report": report,
                            "safety_code": codes.pretty(safety["code"]) if safety else None})
        user = self.bot.get_user(actor_id)
        if guild is not None:
            await self.log(guild, "backup_restore", user, {
                "backup": source_name, "status": status, "report": report})
        try:
            from notifications.models import NotificationSource
            user = user or await self.bot.fetch_user(actor_id)
            content, variables = result_content(
                status, report, safety["code"] if safety else None, locale,
                server=guild.name if guild else str(guild_id))
            await self.bot.notifications.send_dm(
                user, content=content, variables=variables, locale=locale,
                source=NotificationSource.service("backups"))
        except Exception:  # noqa: BLE001 - DMs closed, account gone…
            logger.info("Restoration report of %s not sent by DM", guild_id, exc_info=True)

    async def log(self, guild: discord.Guild, event: str, actor, info: Dict[str, Any]) -> None:
        """One line in the server's own logs (module Logs)."""
        try:
            from core.serverlogs.listeners.server_backups import write
            cog = self.bot.get_cog("ServerLogs")
            if cog is not None:
                await write(cog.service, guild, event, actor, info)
        except Exception:  # noqa: BLE001 - a log never costs the backup
            logger.warning("Backup event %s not logged", event, exc_info=True)

    async def publish(self, message: Dict[str, Any]) -> None:
        """Tell the dashboard, when Redis is there."""
        import json
        redis = getattr(self.bot, "redis", None)
        if not redis:
            return
        try:
            await redis.publish("moddy:dashboard", json.dumps(message, default=str))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Backup event not published: %s", exc)


@dataclass
class Step:
    """One line of the checklist people see while a backup is applied."""

    key: str                       # safety | space | an element | cleanup
    ops: List[Op] = field(default_factory=list, repr=False)
    order: bool = False            # put the roles / channels in order at the end
    state: str = "todo"            # todo | active | done | failed
    count: int = 0
    failed: List[List[str]] = field(default_factory=list)


def steps_of(plan: Plan) -> List[Step]:
    """What will run, in order."""
    steps = [Step("safety")]
    first = [op for e in plan.delete_first for op in plan.of(e, DELETE)]
    if first:
        steps.append(Step("space", first))
    # Emojis before the channels: a forum tag may use one.
    for element in (el.ROLES, el.EMOJIS, el.CHANNELS, el.PERMISSIONS, el.SETTINGS, el.STICKERS,
                    el.MODULES):
        ops = plan.of(element, CREATE) + plan.of(element, UPDATE)
        order = (element == el.ROLES and plan.order_roles
                 or element == el.CHANNELS and plan.order_channels)
        if ops or order:
            steps.append(Step(element, ops, bool(order)))
    last = [op for e in (el.CHANNELS, el.ROLES, el.EMOJIS, el.STICKERS)
            if e not in plan.delete_first for op in plan.of(e, DELETE)]
    if last:
        steps.append(Step("cleanup", last))
    return steps


class _Stop(Exception):
    """The restoration cannot go on (rate limit, server left)."""


class Restorer:
    """Runs one plan, once."""

    def __init__(self, service: BackupService, guild: discord.Guild, actor, prepared: Prepared,
                 job: Dict[str, Any], locale: str,
                 progress: Optional[Callable[["Restorer"], Awaitable[None]]] = None):
        self.service, self.bot, self.guild, self.actor = service, service.bot, guild, actor
        self.http = service.bot.http
        self.prepared, self.plan, self.job, self.locale = prepared, prepared.plan, job, locale
        self.source = prepared.source
        self._progress = progress
        self._shown = 0.0
        self.step, self.count, self.total = "safety", 0, len(self.plan.ops)
        self.steps, self.current = steps_of(self.plan), 0
        self.safety: Optional[Dict[str, Any]] = None
        self.done: Dict[str, Dict[str, int]] = {}
        self.failed: List[List[str]] = []
        self.status = "running"
        self._stop = asyncio.Event()
        self.roles = {k: v for k, v in self.plan.roles.items() if not v.startswith(planner.NEW)}
        self.channels = {k: v for k, v in self.plan.channels.items()
                         if not v.startswith(planner.NEW)}
        self.emojis = {k: v for k, v in self.plan.emojis.items() if not v.startswith(planner.NEW)}
        self.reason = f"Moddy backup: {self.source.name}"[:200]

    @property
    def report(self) -> Dict[str, Any]:
        return {"done": self.done, "failed": self.failed[:100], "failed_total": len(self.failed),
                "source": self.source.name}

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    async def stop(self, progress: Optional[Callable[["Restorer"], Awaitable[None]]] = None) -> None:
        self._stop.set()
        if self.status != "running":
            return                         # it just ended: the result is on its way
        if progress is not None:
            self._progress = progress      # the click's token is newer than the first one
        await self._show(force=True)

    def _check_stop(self) -> None:
        if self.stopping:
            raise _Stop("stopped")

    async def run(self) -> None:
        heart = asyncio.create_task(self._heartbeat())
        try:
            self.status = await self._run()
        except asyncio.CancelledError:
            raise                          # shutdown: the sweeper reports it
        except _Stop as stop:
            if str(stop) == "stopped":     # asked for: not a failure
                step = self.steps[self.current]
                if step.state == "active":
                    step.state = "failed" if step.failed else "todo"
                self.status = "stopped"
            else:
                self._fail("", "", str(stop))
                self.status = "partial"
        except Exception:  # noqa: BLE001
            logger.exception("Restoration %s of %s crashed", self.job["id"], self.guild.id)
            self._fail("", "", "internal")
            self.status = "partial" if self.done else "failed"
        finally:
            heart.cancel()
            self.service.running.pop(self.job["id"], None)
        safety_id = self.safety["id"] if self.safety else None
        try:
            await self.service.db.finish_job(self.job["id"], self.status, done=self.count,
                                             report=self.report)
        except Exception:  # noqa: BLE001 - the sweeper will close the row
            logger.exception("Restoration %s not closed", self.job["id"])
        await self._show(force=True)
        await self.service.report(self.guild.id, self.actor.id, self.status, self.report, safety_id,
                                  self.locale, source_name=self.source.name)

    async def _run(self) -> str:
        for self.current, step in enumerate(self.steps):
            self._check_stop()
            step.state = "active"
            await self._show(force=True)
            if step.key == "safety":
                if not await self._make_safety():
                    step.state = "failed"
                    return "failed"
            else:
                if step.key == el.MODULES:
                    await asyncio.sleep(2 if PAUSE else 0)   # the gateway catches up first
                await self._work(step)
            step.state = "failed" if step.failed else "done"
        return "partial" if self.failed else "done"

    # -- progress ------------------------------------------------------- #

    async def _heartbeat(self) -> None:
        while True:
            await self._beat()
            await asyncio.sleep(HEARTBEAT)

    async def _beat(self) -> None:
        try:
            await self.service.db.beat(self.job["id"], step=self.step, done=self.count,
                                       report=self.report,
                                       safety_id=self.safety["id"] if self.safety else None)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Heartbeat of restoration %s failed: %s", self.job["id"], exc)

    async def _show(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._shown < PROGRESS_EVERY:
            return
        self._shown = now
        if self.status == "running":
            await self.service.publish({
                "type": "backup_progress", "guild_id": self.guild.id, "job_id": self.job["id"],
                "step": self.step, "done": self.count, "total": self.total})
        if self._progress is not None:
            try:
                await self._progress(self)
            except Exception as exc:  # noqa: BLE001 - token expired, channel deleted…
                logger.debug("Restoration progress no longer shown: %s", exc)
                self._progress = None

    # -- running operations --------------------------------------------- #

    async def _work(self, step: Step) -> None:
        for op in step.ops:
            self._check_stop()
            self.step = op.element
            await self._attempt(op.element, op.name, self._apply(op), kind=op.kind)
            step.count += 1
            self.count += 1
            await self._show()
        if step.order:
            self._check_stop()
            self.step = step.key
            await self._attempt(step.key, "order", getattr(self, f"_order_{step.key}")())

    def _fail(self, element: str, name: str, reason: str) -> None:
        self.failed.append([element, name, reason])
        step = self.steps[self.current]
        step.failed.append(self.failed[-1])
        if not element:                    # nothing after this will run
            step.state = "failed"

    async def _attempt(self, element: str, name: str, coro, *, kind: Optional[str] = None) -> None:
        """One step. What Discord refuses is reported, and the next one runs."""
        if self.bot.get_guild(self.guild.id) is None:
            coro.close()
            raise _Stop("left")
        reason = None
        try:
            await self._bounded(coro)
        except _Stop:
            raise
        except asyncio.TimeoutError:
            raise _Stop("rate_limited") from None
        except discord.Forbidden:
            reason = "forbidden"
        except discord.NotFound:
            reason = "not_found"
        except discord.HTTPException as exc:
            logger.info("Restoration of %s: %s %r refused: %s", self.guild.id, element, name, exc)
            reason = "limit" if 30000 <= (exc.code or 0) < 31000 else "rejected"
        except BackupError as exc:
            reason = exc.code
        except Exception:  # noqa: BLE001 - rule 13
            logger.exception("Restoration of %s: %s %r failed", self.guild.id, element, name)
            reason = "internal"
        if reason:
            self._fail(element, name, reason)
        elif kind:
            counter = self.done.setdefault(element, {})
            counter[kind] = counter.get(kind, 0) + 1
        if PAUSE:
            await asyncio.sleep(PAUSE)

    async def _bounded(self, coro) -> None:
        """Run one action; a stop does not wait for a long rate limit."""
        call, stop = asyncio.ensure_future(coro), asyncio.ensure_future(self._stop.wait())
        try:
            await asyncio.wait({call, stop}, timeout=CALL_TIMEOUT,
                               return_when=asyncio.FIRST_COMPLETED)
            if not call.done() and self.stopping:
                await asyncio.wait({call}, timeout=STOP_GRACE)
            if not call.done():
                self._check_stop()
                raise asyncio.TimeoutError
            call.result()
        finally:
            call.cancel()
            stop.cancel()

    async def _apply(self, op: Op) -> None:
        await getattr(self, f"_{op.element}")(op)

    async def _asset(self, key: str) -> Optional[bytes]:
        if self.source.backup_id is None:
            return None
        return await self.service.db.asset(self.source.backup_id, key)

    async def _make_safety(self) -> bool:
        """The server as it was, before the first change. Without it: no restoration."""
        try:
            row, _ = await self.service.create(self.guild, self.actor.id, self.guild.name,
                                               list(el.ELEMENTS), kind="auto")
        except Exception:  # noqa: BLE001
            logger.exception("No safety backup for %s: restoration refused", self.guild.id)
            self._fail("", "", "safety")
            return False
        self.safety = row
        await self._beat()
        try:
            keep = [row["id"]] + ([self.source.backup_id] if self.source.backup_id else [])
            await self.service.db.drop_old_auto(self.guild.id, keep)
        except Exception:  # noqa: BLE001
            logger.warning("Old safety backups of %s not dropped", self.guild.id, exc_info=True)
        return True

    async def _roles(self, op: Op) -> None:
        if op.kind == DELETE:
            return await self.http.delete_role(self.guild.id, op.live, reason=self.reason)
        data = dict(op.data)
        if data.get("colors"):
            data.pop("color", None)
        if "icon" in data or "unicode_emoji" in data:
            picture = await self._asset(f"role:{op.src}") if data.get("icon") else None
            data["icon"] = _data_uri(picture) if picture else None
            if data["icon"]:
                data.pop("unicode_emoji", None)
        if op.kind == CREATE:
            data = {k: v for k, v in data.items() if v is not None}
            raw = await self.http.create_role(self.guild.id, reason=self.reason, **data)
            self.roles[op.src] = str(raw["id"])
        else:
            await self.http.edit_role(self.guild.id, op.live, reason=self.reason, **data)

    async def _order_roles(self) -> None:
        raw = await self.http.get_roles(self.guild.id)
        top = max((r["position"] for r in raw if str(r["id"]) in self.prepared.facts.bot_roles),
                  default=0)
        below = snap.by_rank(r for r in raw
                             if r["position"] < top and str(r["id"]) != str(self.guild.id))
        current = [str(r["id"]) for r in below]
        everyone = self.source.snapshot["guild"]["everyone_id"]
        wanted = [self.roles[r["id"]] for r in snap.by_rank(
            r for r in self.source.snapshot["roles"] if not r["managed"] and r["id"] != everyone)
            if self.roles.get(r["id"]) in current]
        slots, queue = set(wanted), iter(wanted)
        final = [next(queue) if role_id in slots else role_id for role_id in current]
        if final != current:
            await self.http.move_role_position(
                self.guild.id, [{"id": r, "position": i} for i, r in enumerate(final, 1)],
                reason=self.reason)

    def _overwrites(self, src: str, live: Any = ()) -> List[Dict[str, Any]]:
        item = next(c for c in self.source.snapshot["channels"] if c["id"] == src)
        return planner.overwrites(
            item.get("overwrites") or (), live, self.roles, self.prepared.facts,
            same_guild=self.source.snapshot["guild"]["id"] == str(self.guild.id),
            keep=planner.managed_here(self.prepared.live)).items

    def _channel_payload(self, op: Op) -> Dict[str, Any]:
        data = dict(op.data)
        if "parent" in data:
            parent = data.pop("parent")
            data["parent_id"] = self.channels.get(parent) if parent else None
        source = next(c for c in self.source.snapshot["channels"] if c["id"] == op.src)
        known = Plan(emojis=self.emojis)
        if "available_tags" in data:      # an emoji created a moment ago has its id now
            live = next((c for c in self.prepared.live["channels"] if c["id"] == op.live), {})
            data["available_tags"] = planner.tags(known, source["available_tags"],
                                                  live.get("available_tags") or ())
        reaction = source.get("default_reaction_emoji")
        if "default_reaction_emoji" in data and reaction and reaction["emoji_id"]:
            here = self.emojis.get(reaction["emoji_id"])
            data["default_reaction_emoji"] = {"emoji_id": here, "emoji_name": None} if here else None
        return data

    async def _channels(self, op: Op) -> None:
        if op.kind == DELETE:
            return await self.http.delete_channel(op.live, reason=self.reason)
        data = self._channel_payload(op)
        if op.kind == UPDATE:
            await self.http.edit_channel(op.live, reason=self.reason, **data)
            return
        if el.PERMISSIONS in self.plan.elements:
            # With the creation itself: a private channel is never public, not even briefly.
            data["permission_overwrites"] = self._overwrites(op.src)
        kind = data.pop("type")
        raw = await self.http.create_channel(self.guild.id, kind, reason=self.reason, **{
            k: v for k, v in data.items() if v is not None})
        self.channels[op.src] = str(raw["id"])

    async def _permissions(self, op: Op) -> None:
        live = next(c for c in self.prepared.live["channels"] if c["id"] == op.live)
        await self.http.edit_channel(
            op.live, reason=self.reason,
            permission_overwrites=self._overwrites(op.src, live.get("overwrites") or ()))

    async def _order_channels(self) -> None:
        wanted = [self.channels[c["id"]] for c in snap.by_position(self.source.snapshot["channels"])
                  if c["id"] in self.channels]
        gone = {op.live for op in self.plan.of(el.CHANNELS, DELETE)}
        others = [c["id"] for c in snap.by_position(self.prepared.live["channels"])
                  if c["id"] not in gone and c["id"] not in set(wanted)]
        await self.http.bulk_channel_update(
            self.guild.id, [{"id": c, "position": i} for i, c in enumerate(wanted + others)],
            reason=self.reason)

    async def _settings(self, op: Op) -> None:
        if "image" in op.data:
            picture = await self._asset(op.data["image"])
            if picture is None:
                raise BackupError("picture")
            value: Any = _data_uri(picture)
        elif "channel" in op.data:
            target = op.data["channel"]
            value = self.channels.get(target) if target else None
            if target and value is None:
                raise BackupError("not_found")
        else:
            value = op.data["value"]
        # One field per call: a value Discord refuses does not cost the others.
        await self.http.edit_guild(self.guild.id, reason=self.reason, **{op.name: value})

    async def _emojis(self, op: Op) -> None:
        if op.kind == DELETE:
            return await self.http.delete_custom_emoji(self.guild.id, op.live, reason=self.reason)
        if op.kind == UPDATE:
            await self.http.edit_custom_emoji(self.guild.id, op.live, payload={"name": op.name},
                                              reason=self.reason)
            return
        picture = await self._asset(f"emoji:{op.src}")
        if picture is None:
            raise BackupError("picture")
        roles = [self.roles[r] for r in op.data["roles"] if r in self.roles]
        if op.data["roles"] and not roles:
            raise BackupError("emoji_roles")      # reserved to roles that are not here
        raw = await self.http.create_custom_emoji(self.guild.id, op.name, _data_uri(picture),
                                                  roles=roles, reason=self.reason)
        self.emojis[op.src] = str(raw["id"])

    async def _stickers(self, op: Op) -> None:
        if op.kind == DELETE:
            return await self.http.delete_guild_sticker(self.guild.id, op.live, self.reason)
        picture = await self._asset(f"sticker:{op.src}")
        if picture is None:
            raise BackupError("picture")
        ext = {3: "json", 4: "gif"}.get(op.data["format_type"], "png")
        await self.http.create_guild_sticker(
            self.guild.id, {"name": op.name, "description": op.data["description"],
                            "tags": op.data["tags"]},
            discord.File(io.BytesIO(picture), filename=f"sticker.{ext}"), self.reason)

    async def _modules(self, op: Op) -> None:
        if op.src is None:                         # Moddy's language on the server
            from utils.guild_language import set_language_setting
            await set_language_setting(self.bot, self.guild, op.data["value"])
            return
        manager = self.bot.module_manager
        if not manager.is_available(op.src, self.guild.id):
            raise BackupError("module")
        row = await self.bot.db.get_guild(self.guild.id)
        current = manager.stored_modules(row, self.guild.id).get(op.src)
        if current and not manager.owns(current):
            raise BackupError("module")            # run by a mini-bot here
        config = remap(self.source.snapshot["modules"][op.src],
                       {**self.emojis, **self.channels, **self.roles},
                       planner.known_ids(self.source.snapshot))
        ok, error = await manager.save_module_config(
            self.guild.id, op.src, graft_messages(config, current or {}),
            actor_id=self.actor.id, locale=self.locale)
        if not ok:
            logger.info("Restoration of %s: module %s refused: %s", self.guild.id, op.src, error)
            raise BackupError("module")
        await manager.reload_module(self.guild, op.src)
