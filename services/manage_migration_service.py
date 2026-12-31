"""Moving a server from Manage to Moddy: the orchestration (``bot.manage_migration``).

Lock, lookup, export, then one Manage module at a time: convert
(``core/managemigration``), apply (``services/manage_migration_appliers``),
remember what was there before (to cancel), and tell Manage where each module
stands. A module that fails never blocks the others; one already set up in
Moddy is left alone until the admin chooses.

Everything is off unless ``MANAGE_MIGRATION_ENABLED=true``.
See docs/features/MANAGE_MIGRATION.md.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from core.managemigration import guard, record
from core.managemigration.base import (
    DONE, EXPORT_VERSION, FAILED, KEPT, LATER, PENDING, SKIPPED, ConversionError, GuildView,
    ModuleReport,
)
from core.managemigration.registry import NOT_TAKEN, ORDER, check_export, converters
from db.repositories.manage_migration import RUNNING
from services.manage_client import (
    ManageClient, ManageError, ManageNotOpen, ManageRefused, ManageUnknownGuild, ManageUnreachable,
)
from utils.background import spawn
from utils.bot_permissions import channel_missing

logger = logging.getLogger("moddy.manage_migration")

#: Restarts a transfer is resumed after before it is marked failed.
MAX_RESUMES = 3
#: Hourly attempts of an automatic transfer Manage did not answer to.
MAX_UNREACHABLE = 72
PUSH_BACKOFF = (0.0, 2.0, 8.0)
#: How long a lookup stored for /config stays fresh.
PRESENCE_TTL = 24 * 3600
#: Where that lookup lives in ``guilds.data``.
PRESENCE_PATH = "manage_migration"
#: A status that may still be moved by another run.
OPEN = (PENDING, FAILED, LATER, SKIPPED)
LANGUAGE_KEY = "_language"
SOCIAL = "social_notifications"
#: Report codes that mean "not now": the module stays ``later``.
TRANSIENT = ("social_service_unavailable",)


def is_enabled() -> bool:
    return (os.getenv("MANAGE_MIGRATION_ENABLED") or "").strip().lower() == "true"


class MigrationError(Exception):
    """``code`` is what the API answers and what the screen translates."""

    STATUS = {"disabled": 404, "moddy_absent": 404, "no_transfer": 404, "unknown_guild": 404,
              "forbidden": 403, "in_progress": 409, "cancel_closed": 409, "nothing_to_choose": 409,
              "manage_unreachable": 502, "export_invalid": 502, "export_version": 502,
              "unavailable": 503}

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code
        self.status = self.STATUS.get(code, 400)


def effective_modules(row: Dict[str, Any]) -> Dict[str, str]:
    """What Manage (and the API) is told: every module, a kept one the admin
    chose to leave on Moddy's setting counting as done."""
    modules, choices = row.get("modules") or {}, row.get("choices") or {}
    result = {}
    for key in ORDER:
        status = modules.get(key, PENDING)
        result[key] = DONE if status == KEPT and choices.get(key) == "moddy" else status
    return result


def _ms(value: Any) -> Optional[int]:
    return int(value.timestamp() * 1000) if isinstance(value, datetime) else None


def public(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The ``transfer`` of the contract (§6)."""
    if row is None:
        return None
    return {
        "id": row["id"], "state": row["state"], "step": row.get("step"),
        "origin": row["origin"],
        "actorId": str(row["actor_id"]) if row.get("actor_id") else None,
        "error": row.get("error"),
        "modules": effective_modules(row), "createdAt": _ms(row.get("created_at")),
        "updatedAt": _ms(row.get("updated_at")), "finishedAt": _ms(row.get("finished_at")),
    }


def configured_keys(lookup: Dict[str, Any]) -> List[str]:
    return [key for key, info in (lookup.get("modules") or {}).items()
            if isinstance(info, dict) and info.get("configured")]


def _channel_type(channel: Any) -> str:
    name = str(getattr(channel, "type", "text"))
    if name.endswith("_thread"):
        return "thread"
    return {"stage_voice": "stage", "media": "forum"}.get(name, name)


def _data(part: Dict[str, Any]) -> Dict[str, Any]:
    """What a converter reads: the data, told when Manage had it switched off."""
    data = part.get("data") or {}
    return {**data, "enabled": False} if part.get("enabled") is False else data


#: What Manage gives Moddy in a channel (its ``/internal/channels`` route).
OPENABLE = frozenset({"view_channel", "send_messages", "send_messages_in_threads",
                      "read_message_history", "embed_links", "attach_files"})
GRANT_CHECKS, GRANT_PAUSE = 10, 0.5


def _plain(value: Any) -> Any:
    """A config as the database gives it back (to compare two of them)."""
    return json.loads(json.dumps(value, default=str)) if value else None


class ManageMigrationService:
    def __init__(self, bot, *, client: Optional[ManageClient] = None,
                 enabled: Optional[bool] = None):
        self.bot = bot
        self.enabled = is_enabled() if enabled is None else enabled
        self.client = client or ManageClient()
        self.runner = uuid.uuid4().hex
        self._locks: Dict[int, asyncio.Lock] = {}
        self._presence: Dict[int, Dict[str, Any]] = {}
        self.push_backoff = PUSH_BACKOFF

    @property
    def repo(self):
        db = getattr(self.bot, "db", None)
        if db is None:
            raise MigrationError("unavailable")
        return db.manage_migrations

    def _lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    def _claim_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._lock(guild_id)
        if lock.locked():
            raise MigrationError("in_progress")
        return lock

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise MigrationError("disabled")

    async def _require_manager(self, guild, actor_id: Optional[int]) -> None:
        """Manage Server, asked to Discord by Moddy itself every time."""
        from utils.members import get_or_fetch_member
        member = await get_or_fetch_member(guild, actor_id)
        perms = getattr(member, "guild_permissions", None)
        if perms is None or not perms.manage_guild:
            raise MigrationError("forbidden")

    # ------------------------------------------------------------------ #
    # Reading
    # ------------------------------------------------------------------ #

    async def get(self, guild_id: int) -> Optional[Dict[str, Any]]:
        return await self.repo.latest(guild_id)

    async def _fetch_lookup(self, guild_id: int, **kwargs) -> Dict[str, Any]:
        """Manage's lookup, else one made from the backup export.

        Raises :class:`ManageUnknownGuild`, or :class:`ManageError` when neither
        source answers."""
        try:
            return await self.client.lookup(guild_id, **kwargs)
        except ManageUnreachable:
            export = await self.client.backup_export(guild_id)
            if export is None or check_export(export):
                raise
        modules = {
            key: {"configured": bool(part.get("configured")), "enabled": bool(part.get("enabled")),
                  "exportable": True}
            for key, part in export["modules"].items() if isinstance(part, dict)
        }
        return {"v": export["v"], "guildId": str(guild_id), "present": False,
                "origin": "backup", "modules": modules}

    async def lookup(self, guild_id: int, **kwargs) -> Optional[Dict[str, Any]]:
        """What Manage has for a server (stored for /config). None: nothing known."""
        try:
            answer = await self._fetch_lookup(guild_id, **kwargs)
        except ManageNotOpen:
            return None  # not stored: it may open before the entry expires
        except ManageUnknownGuild:
            await self._remember(guild_id, [])
            return None
        except ManageError as exc:
            logger.info("Manage lookup of %s failed: %s", guild_id, exc.code)
            return None
        await self._remember(guild_id, configured_keys(answer))
        return answer

    async def _remember(self, guild_id: int, configured: List[str]) -> None:
        entry = {"configured": configured, "at": int(time.time())}
        self._presence[guild_id] = entry
        if self.bot.get_guild(guild_id) is None or getattr(self.bot, "db", None) is None:
            return  # never create a row for a server Moddy is not in
        try:
            await self.bot.db.update_guild_data(guild_id, PRESENCE_PATH, entry)
        except Exception as exc:  # noqa: BLE001 - a cache is not worth an error
            logger.warning("Manage presence of %s not stored: %s", guild_id, exc)

    async def presence(self, guild_id: int) -> Optional[Dict[str, Any]]:
        """The stored lookup (never asks Manage). None: never looked up."""
        entry = self._presence.get(guild_id)
        if entry is None:
            row = await self.bot.db.get_guild(guild_id)
            entry = ((row or {}).get("data") or {}).get(PRESENCE_PATH)
            if isinstance(entry, dict):
                self._presence[guild_id] = entry
            else:
                return None
        return entry

    async def screen_data(self, guild_id: int) -> Optional[Dict[str, Any]]:
        """What /config shows, from stored state only. None: show nothing.

        ``{"transfer": row | None, "configured": [keys]}``. A server never
        looked up is looked up in the background, for the next opening."""
        if not self.enabled:
            return None
        try:
            row = await self.repo.latest(guild_id)
            entry = await self.presence(guild_id)
        except Exception as exc:  # noqa: BLE001 - never breaks /config
            logger.warning("Manage screen data of %s unavailable: %s", guild_id, exc)
            return None
        if entry is None or time.time() - entry.get("at", 0) > PRESENCE_TTL:
            spawn(self.lookup(guild_id), name=f"manage-lookup-{guild_id}")
        configured = (entry or {}).get("configured") or []
        if row is None and not configured:
            return None
        return {"transfer": row, "configured": configured}

    # ------------------------------------------------------------------ #
    # Entry points
    # ------------------------------------------------------------------ #

    async def start(self, guild, origin: str, actor_id: Optional[int],
                    modules: Optional[Iterable[str]] = None, dry_run: bool = False,
                    wait: bool = True, staff: bool = False,
                    note: Optional[str] = None) -> Dict[str, Any]:
        """Move a server. ``auto`` is Moddy itself; any other origin needs an
        actor with Manage Server, except ``staff``: Manage's team, whose rights
        Manage checked (only its secret opens that door). ``wait=False`` returns the pending row and
        runs in the background. ``note``: a few words of the team, added to the
        message sent to whoever added Moddy."""
        self._require_enabled()
        if origin != "auto" and not staff:
            await self._require_manager(guild, actor_id)
        wanted = [key for key in ORDER if key in set(modules)] if modules else None
        if dry_run:
            return await self._dry_run(guild, origin, actor_id, wanted)
        lock = self._claim_lock(guild.id)
        await lock.acquire()
        try:
            row = await self.repo.latest(guild.id)
            if row is not None and row["state"] in RUNNING:
                raise MigrationError("in_progress")
            if row is None or row["state"] == "cancelled":
                row = await self.repo.create(guild.id, origin, actor_id, self.runner)
            else:
                row = await self.repo.reopen(row["id"], origin, actor_id, self.runner)
            if row is None:
                raise MigrationError("in_progress")
            row = await self.repo.update(row["id"],
                                         report={**row["report"], "requested": wanted,
                                                 "note": (note or "").strip()})
        except BaseException:
            lock.release()
            raise
        return await self._launch(guild, row, lock, wait)

    async def _launch(self, guild, row, lock: asyncio.Lock, wait: bool) -> Dict[str, Any]:
        """Run ``row`` under an already acquired lock."""
        async def run():
            try:
                return await self._run(guild, row)
            finally:
                lock.release()

        if wait:
            return await run()
        spawn(run(), name=f"manage-transfer-{guild.id}")
        return row

    async def finish(self, guild, actor_id: Optional[int], origin: str = "moddy",
                     wait: bool = True, staff: bool = False,
                     note: Optional[str] = None) -> Dict[str, Any]:
        """Move what was left (``later`` and ``failed``)."""
        self._require_enabled()
        row = await self.repo.latest(guild.id)
        if row is None or row["state"] == "cancelled":
            raise MigrationError("no_transfer")
        return await self.start(guild, origin, actor_id, wait=wait, staff=staff, note=note)

    async def retry(self, guild_id: int, actor_id: int) -> Dict[str, Any]:
        """The "Try again" button of a failed transfer."""
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            raise MigrationError("moddy_absent")
        return await self.start(guild, "moddy", actor_id)

    async def choose(self, guild, module: str, choice: str,
                     actor_id: int) -> Dict[str, Any]:
        """A module already set up in Moddy: take Manage's setting or keep it.

        Applies to every Manage module feeding the same Moddy module."""
        self._require_enabled()
        if choice not in ("manage", "moddy"):
            raise ValueError(choice)
        await self._require_manager(guild, actor_id)
        lock = self._claim_lock(guild.id)
        await lock.acquire()
        try:
            row = await self.repo.latest(guild.id)
            if row is None or row["state"] not in ("done", "failed"):
                raise MigrationError("no_transfer")
            table = converters()
            target = table[module].moddy_module if module in table else None
            keys = [key for key, status in row["modules"].items()
                    if status == KEPT and (key == module or (
                        target and key in table and table[key].moddy_module == target))]
            if not keys:
                raise MigrationError("nothing_to_choose")
            choices = {**row["choices"], **{key: choice for key in keys}}
            if choice == "moddy":
                row = await self.repo.update(row["id"], choices=choices)
                self._push(row)
                lock.release()
                return row
            row = await self.repo.reopen(row["id"], row["origin"], actor_id, self.runner)
            if row is None:
                raise MigrationError("in_progress")
            modules = {**row["modules"], **{key: PENDING for key in keys}}
            row = await self.repo.update(row["id"], choices=choices, modules=modules,
                                         report={**row["report"], "requested": keys})
        except BaseException:
            if lock.locked():
                lock.release()
            raise
        return await self._launch(guild, row, lock, True)

    # ------------------------------------------------------------------ #
    # The transfer itself
    # ------------------------------------------------------------------ #

    async def _set(self, row: Dict[str, Any], *, push: bool = False,
                   **fields) -> Dict[str, Any]:
        row = await self.repo.update(row["id"], **fields)
        if push:
            self._push(row)
        return row

    async def _keep_alive(self, transfer_id: str) -> None:
        while True:
            await asyncio.sleep(30)
            try:
                await self.repo.heartbeat(transfer_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Heartbeat of transfer %s failed: %s", transfer_id, exc)

    async def _run(self, guild, row: Dict[str, Any]) -> Dict[str, Any]:
        """Run a pending row to its end. The caller holds the guild lock."""
        beat = asyncio.create_task(self._keep_alive(row["id"]))
        lookup: Dict[str, Any] = {}
        trace: Dict[str, Any] = {"at": time.monotonic()}  # for the team's record
        try:
            with guard.importing(guild.id):
                trace["before"] = await self._settings(guild.id)
                row, lookup = await self._transfer(guild, row, trace)
        except asyncio.CancelledError:
            raise  # a shutdown: the row stays running and is resumed
        except ManageUnknownGuild:
            row = await self._set(row, push=False, state="failed", error="unknown_guild",
                                  finished=True)
        except (ManageError, MigrationError) as exc:
            code = "manage_unreachable" if isinstance(exc, ManageUnreachable) else exc.code
            logger.warning("Transfer of %s failed: %s", guild.id, code)
            row = await self._set(row, push=True, state="failed", error=code, finished=True)
        except Exception as exc:  # noqa: BLE001 - whatever breaks, the row must not stay running
            logger.error("Transfer of %s crashed", guild.id, exc_info=exc)
            row = await self._set(row, push=True, state="failed", error="internal",
                                  finished=True)
        finally:
            beat.cancel()
        await self._after(guild, row, lookup, trace)
        return row

    async def _transfer(self, guild, row, trace: Dict[str, Any]):
        row = await self._set(row, push=True, state="exporting", step="lookup")
        lookup = await self._fetch_lookup(guild.id)
        if lookup.get("v", EXPORT_VERSION) != EXPORT_VERSION:
            raise MigrationError("export_version")
        configured = configured_keys(lookup)
        await self._remember(guild.id, configured)

        statuses = {key: row["modules"].get(key, PENDING) for key in ORDER}
        requested = row["report"].get("requested")
        targets = [key for key in ORDER
                   if statuses[key] in OPEN and (requested is None or key in requested)]
        report = {**row["report"], "modules": dict(row["report"].get("modules") or {}),
                  "not_taken": [key for key in NOT_TAKEN if key in configured]}

        ready = []
        for key in targets:
            if key not in configured:
                statuses[key] = SKIPPED
            elif not self.can_move(guild.id, key):
                statuses[key] = LATER
            else:
                statuses[key] = PENDING
                ready.append(key)

        export: Dict[str, Any] = {}
        source = row.get("export_origin")
        if ready:
            row = await self._set(row, step="export", modules=statuses, report=report)
            export = await self._export(guild.id, ready)
            trace["export"] = export["modules"]
            source = "backup" if export.get("origin") == "backup" else "live"

        row = await self._set(row, push=True, state="importing", step="import",
                              modules=statuses, report=report, export_origin=source)
        if ready:
            row = await self._ensure_language(guild, row)
        for key in ready:
            row = await self._set(row, step=key)
            row, statuses[key], detail = await self._move(guild, row, key, export)
            report["modules"][key] = detail
            row = await self._set(row, push=True, modules=statuses, report=report)
            self._stat("manage.module", module=key, status=statuses[key])

        moved = any(status in (DONE, KEPT) for status in statuses.values())
        failed = any(statuses[key] == FAILED for key in targets)
        state = "failed" if failed and not moved else "done"
        row = await self._set(row, push=True, state=state, step=None, modules=statuses,
                              error="modules_failed" if state == "failed" else None,
                              finished=True)
        return row, lookup

    async def _export(self, guild_id: int, keys: List[str]) -> Dict[str, Any]:
        try:
            export = await self.client.export(guild_id, keys)
        except ManageUnreachable:
            export = await self.client.backup_export(guild_id)
            if export is None:
                raise
        problem = check_export(export)
        if problem:
            raise MigrationError(problem)
        return export

    def can_move(self, guild_id: int, key: str) -> bool:
        """Whether this version of Moddy can receive the Manage module here."""
        converter = converters().get(key)
        if converter is None or self._applier(key) is None:
            return False
        if converter.moddy_module is None:
            return True
        manager = getattr(self.bot, "module_manager", None)
        if manager is None or not manager.is_available(converter.moddy_module, guild_id):
            return False
        # A feature added to an existing module says itself when it is there.
        return converter.available is None or bool(converter.available(manager))

    def _applier(self, key: str):
        from services.manage_migration_appliers import applier_for
        return applier_for(key)

    async def _stored(self, guild_id: int) -> Dict[str, Any]:
        row = await self.bot.db.get_guild(guild_id)
        return self.bot.module_manager.stored_modules(row, guild_id)

    async def _ensure_language(self, guild, row):
        """Manage spoke French: kept when the server never chose a language."""
        from utils.guild_language import set_language_setting
        data = ((await self.bot.db.get_guild(guild.id)) or {}).get("data") or {}
        if (data.get("settings") or {}).get("language"):
            return row
        row = await self._set(row, previous={**row["previous"], LANGUAGE_KEY: "auto"})
        await set_language_setting(self.bot, guild, "fr")
        return row

    async def _view(self, guild, modules: Dict[str, Any], locale: str) -> GuildView:
        from utils.subscription import is_guild_premium
        try:
            premium = await is_guild_premium(self.bot, guild.id)
        except Exception:  # noqa: BLE001 - free limits are the safe side
            premium = False
        channels = {c.id: _channel_type(c)
                    for c in [*guild.channels, *getattr(guild, "threads", [])]}
        me = guild.me
        return GuildView(
            guild_id=guild.id, name=guild.name, channels=channels,
            roles=frozenset(role.id for role in guild.roles),
            assignable_roles=frozenset(
                role.id for role in guild.roles
                if me is not None and role.id != guild.id and not role.managed
                and role < me.top_role),
            premium=bool(premium), locale=locale, now=datetime.now(timezone.utc),
            modules=modules,
        )

    @staticmethod
    def _is_admin_config(previous: Dict[str, Any], module_id: str, stored: Any) -> bool:
        """A stored config this migration did not write itself."""
        if not stored:
            return False
        entry = previous.get(module_id)
        if entry is None:
            return True
        if "written" not in entry:  # interrupted while applying: ours
            return False
        return _plain(stored) != entry["written"]

    async def _move(self, guild, row, key: str, export: Dict[str, Any]):
        """One Manage module: ``(row, status, report)``. Never raises for it."""
        report = ModuleReport()
        converter = converters()[key]
        module_id = converter.moddy_module
        try:
            part = export["modules"].get(key)
            if not isinstance(part, dict):
                return row, SKIPPED, report.to_dict()
            if part.get("error"):
                report.miss("export_unreadable")
                return row, FAILED, report.to_dict()
            if not part.get("configured"):
                return row, SKIPPED, report.to_dict()

            stored = await self._stored(guild.id) if module_id else {}
            previous = copy.deepcopy(row["previous"])
            if module_id:
                current = stored.get(module_id)
                if self._is_admin_config(previous, module_id, current):
                    if row["choices"].get(key) != "manage":
                        return row, KEPT, report.to_dict()
                    # Replaced on purpose: not merged with what is there.
                    stored = {**stored, module_id: None}
                    previous.pop(module_id, None)

            from utils.guild_language import guild_locale
            view = await self._view(guild, stored, await guild_locale(self.bot, guild))
            conversion = converter.convert(_data(part), view, report)
            report = conversion.report
            if part.get("enabled") is False:
                conversion.paused = True
            if conversion.config is None and not any(conversion.rows.values()):
                return row, SKIPPED, report.to_dict()

            if module_id and module_id not in previous:
                previous[module_id] = {"before": _plain((await self._stored(guild.id))
                                                        .get(module_id))}
            if module_id:
                previous[module_id].pop("written", None)
                row = await self._set(row, previous=previous)
            await self._open_channels(guild, module_id, conversion)
            social = module_id == SOCIAL
            subscribed = await self._subscriptions(guild.id) if social else set()
            try:
                await self._applier(key)(self.bot, guild, conversion)
            finally:
                if module_id:
                    entry = previous[module_id]
                    entry["written"] = _plain((await self._stored(guild.id)).get(module_id))
                    if social:  # what a cancel has to unsubscribe
                        added = await self._subscriptions(guild.id) - subscribed
                        entry["subscriptions"] = sorted(
                            {*map(tuple, entry.get("subscriptions", [])), *added})
                    row = await self._set(row, previous=previous)
            if module_id and conversion.config is not None:
                if not (await self._stored(guild.id)).get(module_id) or (
                        not conversion.paused and not await self._runs(guild.id, module_id)):
                    report.miss("not_running")
                    return row, FAILED, report.to_dict()
            elif conversion.config is None and not report.moved and report.missing:
                return row, FAILED, report.to_dict()  # the writer could move nothing
            return row, DONE, report.to_dict()
        except ConversionError as exc:
            report.miss(exc.code, **exc.params)
            if exc.code in TRANSIENT:  # the hourly pass tries again
                return row, LATER, report.to_dict()
        except Exception as exc:  # noqa: BLE001 - one module never stops the others
            logger.error("Module %s of %s not moved", key, guild.id, exc_info=exc)
            report.miss("module_failed")
        return row, FAILED, report.to_dict()

    async def _open_channels(self, guild, module_id: Optional[str], conversion) -> None:
        """Ask Manage to let Moddy write where it takes over (private log
        channels, read-only welcome channels). Best effort: what is still
        missing afterwards is reported by the writer as before."""
        me = guild.me
        if me is None:
            return
        needs: Dict[int, List[str]] = {}
        try:
            module = self.bot.module_manager.registered_modules.get(module_id)
            if module is not None and conversion.config is not None:
                needs.update(module.channel_requirements(conversion.config))
            for sub in [*(conversion.rows.get("subscriptions") or []),
                        *(conversion.rows.get("spare_subscriptions") or [])]:
                if sub.get("channel_id"):
                    needs.setdefault(int(sub["channel_id"]),
                                     ["view_channel", "send_messages", "embed_links"])

            def closed() -> List[int]:
                return [channel_id for channel_id, keys in needs.items()
                        if (channel := guild.get_channel(channel_id)) is not None
                        and set(channel_missing(channel, me, keys)) & OPENABLE]

            wanted = closed()
            if not wanted:
                return
            answer = await self.client.grant_channels(guild.id, me.id, wanted)
            granted = {int(c) for c in answer.get("granted") or []}
            logger.info("Manage opened %s of %s channels to Moddy in %s",
                        len(granted), len(wanted), guild.id)
            # The new permissions reach us through the gateway.
            for _ in range(GRANT_CHECKS):
                if not granted.intersection(closed()):
                    break
                await asyncio.sleep(GRANT_PAUSE)
        except Exception as exc:  # noqa: BLE001 - a help, never a condition
            logger.warning("Channels of %s not opened by Manage: %s", guild.id, exc)

    async def _subscriptions(self, guild_id: int) -> set:
        rows = await self.bot.db.list_social_subscriptions(guild_id)
        return {(row["platform"], row["target_id"]) for row in rows}

    async def _unsubscribe(self, guild_id: int, subscriptions: List[Any]) -> None:
        cog = self.bot.get_cog("SocialNotifications")
        for platform, target_id in subscriptions:
            if cog is not None:  # also tells the feeds service
                await cog.remove_subscription(guild_id, platform, target_id)
            else:
                await self.bot.db.remove_social_subscription(guild_id, platform, target_id)

    async def _runs(self, guild_id: int, module_id: str) -> bool:
        instance = await self.bot.module_manager.get_module_instance(guild_id, module_id)
        return instance is not None and (instance.enabled or instance.is_paused)

    # ------------------------------------------------------------------ #
    # After a run
    # ------------------------------------------------------------------ #

    async def _after(self, guild, row, lookup, trace: Optional[Dict[str, Any]] = None) -> None:
        self._stat("manage.transfer", origin=row["origin"], state=row["state"])
        await self._tech_log(guild, row, trace)
        # One arrival message per outcome: nothing more once a success was announced.
        if row.get("error") == "unknown_guild" \
                or row["report"].get("announced") in ("done", row["state"]):
            return
        onboarding = getattr(self.bot, "manage_onboarding", None)
        if onboarding is None:
            return
        row = await self._set(row, report={**row["report"], "announced": row["state"]})
        transfer = {**row, "modules": effective_modules(row)}
        try:
            await onboarding.on_transfer_finished(guild, transfer, lookup)
        except Exception as exc:  # noqa: BLE001 - a message never fails a transfer
            logger.error("Arrival message of %s failed", guild.id, exc_info=exc)

    def _stat(self, metric: str, **dims: str) -> None:
        stats = getattr(self.bot, "stats", None)
        if stats is not None:
            stats.incr(metric, dims=dims)

    async def _settings(self, guild_id: int) -> Dict[str, Any]:
        """Everything Moddy stores for this server that a transfer can change.
        ``{}`` when it cannot be read: a record never stops a transfer."""
        try:
            stored = _plain(await self._stored(guild_id)) or {}  # None on a new server
            data = ((await self.bot.db.get_guild(guild_id)) or {}).get("data") or {}
            stored["(server settings)"] = _plain(data.get("settings") or {})
            rows = await self.bot.db.list_social_subscriptions(guild_id)
            stored["(social subscriptions)"] = _plain([dict(row) for row in rows])
            return {key: value for key, value in stored.items() if value}
        except Exception as exc:  # noqa: BLE001
            logger.warning("Settings of %s not read for the record: %s", guild_id, exc)
            return {}

    @staticmethod
    def _result_lines(row) -> Dict[str, List[str]]:
        """What moved and what did not, in words, per Manage module."""
        from utils.i18n import t

        def text(key: str, **params) -> str:
            value = t(f"manage_migration.report.{key}", locale="en-US", **params)
            return f"{key.rsplit('.', 1)[-1]} {params or ''}".strip() if value.startswith("[") \
                else value

        lines: Dict[str, List[str]] = {}
        details = row["report"].get("modules") or {}
        for key, status in effective_modules(row).items():
            if status in (PENDING, SKIPPED):
                continue
            detail = details.get(key) or {}
            lines[f"{t(f'manage_migration.modules.{key}', locale='en-US')} [{status}]"] = [
                *(text(f"moved.{name}", count=count)
                  for name, count in (detail.get("moved") or {}).items()),
                *(text(f"codes.{entry['code']}", **(entry.get("params") or {}))
                  for entry in detail.get("missing") or [])]
        return lines

    async def _tech_log(self, guild, row, trace: Optional[Dict[str, Any]] = None) -> None:
        """The team's card, with every setting before and after in a text file."""
        tech = getattr(self.bot, "tech_logger", None)
        if tech is None:
            return
        try:
            groups: Dict[str, List[str]] = {}
            for key, status in effective_modules(row).items():
                if status not in (PENDING, SKIPPED):
                    groups.setdefault(status, []).append(key)
            details = row["report"].get("modules") or {}
            notes = sum(len((details.get(key) or {}).get("missing") or [])
                        for keys in groups.values() for key in keys)
            lines = [f"**Guild** `{guild.name}` `{guild.id}` • "
                     f"**Members** `{getattr(guild, 'member_count', None) or 0}`",
                     f"**Owner** `{getattr(guild, 'owner_id', None) or 'unknown'}`",
                     f"**State** `{row['state']}` • **Origin** `{row['origin']}` • "
                     f"**By** `{row.get('actor_id') or 'moddy'}`"]
            if row.get("export_origin"):
                lines.append(f"**Read from** `{row['export_origin']}`")
            if trace:
                lines.append(f"**Took** `{time.monotonic() - trace['at']:.1f}s`")
            lines += [f"**{status}** `{', '.join(keys)}`" for status, keys in groups.items()]
            if notes:
                lines.append(f"**Not moved as is** `{notes}` (see the file)")
            if row["report"].get("not_taken"):
                lines.append(f"**Not taken over** `{', '.join(row['report']['not_taken'])}`")
            for entry in row["report"].get("cancel") or []:
                lines.append(f"**Not put back** `{(entry.get('params') or {}).get('module')}` "
                             f"`{entry['code']}`")
            if row.get("error"):
                lines.append(f"**Error** `{row['error']}`")
            # Nothing was read nor written for a server Manage does not know.
            content = None
            if trace and row.get("error") != "unknown_guild":
                content = record.build(
                    header=[line.replace("**", "").replace("`", "") for line in lines]
                    + [f"Transfer {row['id']}", f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC"],
                    results=self._result_lines(row), export=trace.get("export"),
                    before=trace.get("before") or {}, after=await self._settings(guild.id),
                    name_of=lambda value: self._name_of(guild, value))
        except Exception as exc:  # noqa: BLE001 - a log never fails a transfer
            logger.error("Record of the transfer of %s not written", guild.id, exc_info=exc)
            lines, content = [f"**Guild** `{guild.id}` • **State** `{row['state']}`"], None
        await tech.log_manage_migration(
            row["state"], lines, content=content, filename=f"transfer-{guild.id}.txt")

    @staticmethod
    def _name_of(guild, value: int) -> Optional[str]:
        get_channel = getattr(guild, "get_channel", None)
        channel = get_channel(value) if get_channel else None
        if channel is not None:
            # Discord hides the name of a channel Moddy cannot see.
            seen = guild.me is None or channel.permissions_for(guild.me).view_channel
            return f"#{channel.name}" if seen else "(channel Moddy cannot see)"
        role = guild.get_role(value) if hasattr(guild, "get_role") else None
        return f"@{role.name}" if role is not None else None

    # ------------------------------------------------------------------ #
    # Telling Manage
    # ------------------------------------------------------------------ #

    def _push(self, row: Dict[str, Any], present: bool = True) -> None:
        spawn(self.push_status(row, present=present), name=f"manage-push-{row['guild_id']}")

    async def push_status(self, row: Dict[str, Any], *, present: bool = True) -> bool:
        """Send the latest state of a transfer, with a short retry; what fails
        is sent again by the loop (``synced`` stays false)."""
        stamp = await self.repo.stamp(row["id"], int(time.time() * 1000))
        for delay in self.push_backoff:
            if delay:
                await asyncio.sleep(delay)
            current = await self.repo.latest(row["guild_id"])
            if current is None or current["id"] != row["id"] or current["push_stamp"] != stamp:
                return False  # a newer push takes over
            payload = {"v": EXPORT_VERSION, "transferId": current["id"],
                       "state": current["state"], "present": present,
                       "modules": effective_modules(current), "updatedAt": stamp}
            try:
                await self.client.push_status(current["guild_id"], payload)
            except ManageUnknownGuild:
                pass  # nothing left to tell
            except ManageError as exc:
                logger.info("State of %s not sent to Manage: %s", current["guild_id"], exc.code)
                if isinstance(exc, ManageRefused):
                    return False
                continue
            await self.repo.mark_synced(current["id"], stamp)
            return True
        return False

    async def guild_removed(self, guild_id: int) -> None:
        """Moddy left: Manage may run its modules again."""
        row = await self.repo.latest(guild_id)
        if row is not None:
            await self.push_status(row, present=False)

    # ------------------------------------------------------------------ #
    # Cancelling
    # ------------------------------------------------------------------ #

    async def cancel(self, guild, actor_id: int, *, staff: bool = False) -> Dict[str, Any]:
        """Put Moddy back as it was and tell Manage, until 15 January included.

        Tickets already taken over stay, with the configuration they need."""
        self._require_enabled()
        if not guard.cancel_open():
            raise MigrationError("cancel_closed")
        if not staff:
            await self._require_manager(guild, actor_id)
        async with self._claim_lock(guild.id):
            row = await self.repo.latest(guild.id)
            if row is None or row["state"] == "cancelled":
                raise MigrationError("no_transfer")
            if row["state"] in RUNNING:
                raise MigrationError("in_progress")
            trace = {"at": time.monotonic(), "before": await self._settings(guild.id)}
            report = {**row["report"], "cancel": []}
            with guard.importing(guild.id):
                for module_id, entry in row["previous"].items():
                    if module_id == LANGUAGE_KEY:
                        continue
                    try:
                        code = await self._restore(guild, row, module_id, entry)
                    except Exception as exc:  # noqa: BLE001 - the others still go back
                        logger.error("Module %s of %s not restored", module_id, guild.id,
                                     exc_info=exc)
                        code = "cancel_failed"
                    if code:
                        report["cancel"].append({"code": code, "params": {"module": module_id}})
                if LANGUAGE_KEY in row["previous"]:
                    await self._restore_language(guild)
            row = await self.repo.update(row["id"], state="cancelled", step=None, actor_id=actor_id,
                                         report=report, previous={}, finished=True)
            self._push(row)
        self._stat("manage.transfer", origin=row["origin"], state="cancelled")
        await self._tech_log(guild, row, trace)
        return row

    def _tickets_taken(self, row) -> bool:
        detail = (row["report"].get("modules") or {}).get("tickets") or {}
        modmail = (row["report"].get("modules") or {}).get("modmail") or {}
        return bool((detail.get("moved") or {}).get("tickets_open")
                    or (modmail.get("moved") or {}).get("modmail_open"))

    async def _restore(self, guild, row, module_id: str, entry) -> Optional[str]:
        manager = self.bot.module_manager
        if entry.get("subscriptions"):
            await self._unsubscribe(guild.id, entry["subscriptions"])
        current = (await self._stored(guild.id)).get(module_id)
        if not manager.owns(current):
            return None  # moved to a mini-bot since: not ours to undo
        if module_id == "tickets" and self._tickets_taken(row):
            return "cancel_tickets_kept"
        before = entry.get("before")
        if before:
            await manager.get_module_instance(guild.id, module_id)
            await self.bot.db.update_guild_data(guild.id, f"modules.{module_id}", before)
            result = await manager.reload_module(guild, module_id)
            return None if result.get("ok") else "cancel_failed"
        if not current:
            return None
        module_class = manager.registered_modules.get(module_id)
        if module_class is None:
            return None
        await module_class.before_config_delete(self.bot, guild.id)
        await manager.get_module_instance(guild.id, module_id)
        await self.bot.db.update_guild_data(guild.id, f"modules.{module_id}", {})
        from modules.module_manager import EXTERNAL_DELETED
        result = await manager.reload_module(guild, module_id, action=EXTERNAL_DELETED)
        return None if result.get("ok") else "cancel_failed"

    async def _restore_language(self, guild) -> None:
        from utils.guild_language import get_language_setting, set_language_setting
        if await get_language_setting(self.bot, guild) == "fr":
            await set_language_setting(self.bot, guild, "auto")

    # ------------------------------------------------------------------ #
    # Dry run
    # ------------------------------------------------------------------ #

    async def _dry_run(self, guild, origin: str, actor_id: Optional[int],
                       wanted: Optional[List[str]]) -> Dict[str, Any]:
        """What a transfer would do. Writes nothing, tells nobody."""
        try:
            lookup = await self._fetch_lookup(guild.id)
            configured = configured_keys(lookup)
            keys = wanted or list(ORDER)
            ready = [k for k in keys if k in configured and self.can_move(guild.id, k)]
            export = await self._export(guild.id, ready) if ready else {}
        except ManageUnknownGuild:
            raise MigrationError("unknown_guild")
        except ManageUnreachable:
            raise MigrationError("manage_unreachable")
        except ManageError:
            raise MigrationError("unavailable")
        stored = dict(await self._stored(guild.id))
        previous = ((await self.repo.latest(guild.id)) or {}).get("previous") or {}
        admin = {m for m, config in stored.items() if self._is_admin_config(previous, m, config)}
        from utils.guild_language import guild_locale
        data = ((await self.bot.db.get_guild(guild.id)) or {}).get("data") or {}
        chosen = (data.get("settings") or {}).get("language")
        locale = await guild_locale(self.bot, guild) if chosen else "fr"
        statuses = {key: PENDING for key in ORDER}
        details: Dict[str, Any] = {}
        for key in keys:
            if key not in configured:
                statuses[key] = SKIPPED
                continue
            if key not in ready:
                statuses[key] = LATER
                continue
            converter, report = converters()[key], ModuleReport()
            part = export["modules"].get(key) or {}
            if part.get("error"):
                report.miss("export_unreadable")
                statuses[key] = FAILED
            elif not part.get("configured"):
                statuses[key] = SKIPPED
            elif converter.moddy_module in admin:
                statuses[key] = KEPT
            else:
                try:
                    result = converter.convert(
                        _data(part), await self._view(guild, stored, locale), report)
                    result.paused = result.paused or part.get("enabled") is False
                    report = result.report
                    empty = result.config is None and not any(result.rows.values())
                    statuses[key] = SKIPPED if empty else DONE
                    if result.config is not None and converter.moddy_module:
                        stored[converter.moddy_module] = result.config
                except ConversionError as exc:
                    report.miss(exc.code, **exc.params)
                    statuses[key] = FAILED
                except Exception as exc:  # noqa: BLE001
                    logger.error("Dry run of %s in %s", key, guild.id, exc_info=exc)
                    report.miss("module_failed")
                    statuses[key] = FAILED
            details[key] = report.to_dict()
        return {
            "id": None, "guild_id": guild.id, "state": "done", "step": None, "origin": origin,
            "actor_id": actor_id, "modules": statuses, "choices": {},
            "report": {"modules": details,
                       "not_taken": [k for k in NOT_TAKEN if k in configured]},
        }

    # ------------------------------------------------------------------ #
    # Joining, restarting, looping
    # ------------------------------------------------------------------ #

    async def on_guild_join(self, guild) -> bool:
        """Start the automatic transfer when Manage knows this server.

        True: the arrival message of the transfer replaces the usual welcome.
        Manage unknown or not answering, or a server already welcomed once
        (Moddy removed, then added again): the usual welcome, and what is left
        is still moved."""
        if not self.enabled:
            return False
        try:
            row = await self.repo.latest(guild.id)
            first = row is None or row["state"] == "cancelled"
            announced = not first and bool(row["report"].get("announced"))
            # Asked before the transfer starts: it records its own message.
            replaces = not announced and await self._takes_welcome(guild)
            try:
                await self._fetch_lookup(guild.id, timeout=8.0)
            except ManageUnknownGuild:
                return False
            except ManageError:
                # A transfer that exists is never hidden behind an empty one.
                if first:
                    row = await self.repo.create(guild.id, "auto", None, self.runner)
                    if row is not None:  # the hourly loop tries again
                        await self.repo.update(row["id"], state="failed",
                                               error="manage_unreachable", finished=True)
                return False
            else:
                from utils.install_welcome import resolve_installer
                installer = await resolve_installer(self.bot, guild)
                await self.start(guild, "auto", getattr(installer, "id", None), wait=False)
        except MigrationError as exc:
            logger.info("Automatic transfer of %s not started: %s", guild.id, exc.code)
            return False
        return replaces

    async def _takes_welcome(self, guild) -> bool:
        """Whether an arrival message can still be sent for this server: the
        arrival service is there and never welcomed it."""
        onboarding = getattr(self.bot, "manage_onboarding", None)
        if onboarding is None or not onboarding.enabled or onboarding.silent \
                or onboarding.db is None:
            return False
        try:
            return await onboarding.db.get_arrival(guild.id) is None
        except Exception as exc:  # noqa: BLE001 - in doubt, the usual welcome
            logger.warning("Arrival message of %s unknown: %s", guild.id, exc)
            return False

    async def _rerun(self, row, *, requested=None) -> None:
        """Run a row again in the background (loops)."""
        guild = self.bot.get_guild(row["guild_id"])
        if guild is None or self._lock(guild.id).locked():
            return
        lock = self._lock(guild.id)
        await lock.acquire()
        try:
            row = await self.repo.update(row["id"], state="pending", error=None,
                                         report={**row["report"], "requested": requested})
        except BaseException:
            lock.release()
            raise
        await self._launch(guild, row, lock, True)

    async def resume_stale(self) -> None:
        """Transfers a restart cut short: run again, or give up."""
        for row in await self.repo.claim_stale(self.runner):
            try:
                if row["attempts"] > MAX_RESUMES:
                    row = await self._set(row, push=True, state="failed", error="interrupted",
                                          finished=True)
                    guild = self.bot.get_guild(row["guild_id"])
                    if guild is not None:
                        await self._after(guild, row, {})
                else:
                    await self._rerun(row, requested=row["report"].get("requested"))
            except Exception as exc:  # noqa: BLE001 - one server never stops the loop
                logger.error("Transfer of %s not resumed", row["guild_id"], exc_info=exc)

    async def run_later(self) -> None:
        """Move what became possible since a transfer (module or converter added)."""
        for row in await self.repo.with_later():
            try:
                keys = [key for key, status in row["modules"].items()
                        if status == LATER and self.can_move(row["guild_id"], key)]
                guild = self.bot.get_guild(row["guild_id"])
                if not keys or guild is None:
                    continue
                if await self.repo.reopen(row["id"], row["origin"], None, self.runner):
                    await self._rerun(row, requested=keys)
            except Exception as exc:  # noqa: BLE001
                logger.error("Later modules of %s not moved", row["guild_id"], exc_info=exc)

    async def retry_unreachable(self) -> None:
        for row in await self.repo.unreachable(MAX_UNREACHABLE):
            try:
                guild = self.bot.get_guild(row["guild_id"])
                if guild is None:
                    continue
                try:
                    await self._fetch_lookup(guild.id)
                except ManageUnknownGuild:
                    await self.repo.delete(row["id"])
                    continue
                except ManageError:
                    await self.repo.update(row["id"], attempts=row["attempts"] + 1)
                    continue
                row = await self.repo.update(row["id"], attempts=row["attempts"] + 1)
                await self._rerun(row)
            except Exception as exc:  # noqa: BLE001
                logger.error("Transfer of %s not retried", row["guild_id"], exc_info=exc)

    async def push_unsynced(self) -> None:
        for row in await self.repo.unsynced():
            try:
                await self.push_status(row, present=self.bot.get_guild(row["guild_id"]) is not None)
            except Exception as exc:  # noqa: BLE001
                logger.warning("State of %s not sent: %s", row["guild_id"], exc)

    async def refresh_presence(self, *, limit: int = 500, pause: float = 0.5) -> None:
        """Keep the stored lookups of /config fresh, a few at a time."""
        done = 0
        for guild in list(self.bot.guilds):
            if done >= limit:
                return
            try:
                entry = await self.presence(guild.id)
                if entry and time.time() - entry.get("at", 0) < PRESENCE_TTL:
                    continue
                try:
                    answer = await self._fetch_lookup(guild.id)
                except ManageNotOpen:
                    done += 1
                    continue
                except ManageUnknownGuild:
                    answer = {}
                except ManageUnreachable:
                    return  # no point asking for the next one
                await self._remember(guild.id, configured_keys(answer))
                done += 1
                await asyncio.sleep(pause)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Manage presence of %s not refreshed: %s", guild.id, exc)
