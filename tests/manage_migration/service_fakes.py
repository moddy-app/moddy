"""Fakes for the transfer orchestration: no Discord, no database, no network."""

import copy
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

from core.managemigration import registry
from core.managemigration.base import Conversion, Converter
from db.repositories.manage_migration import RUNNING
from services.manage_client import ManageNotOpen, ManageUnknownGuild, ManageUnreachable
from services.manage_migration_appliers import apply_config, with_state
from services.manage_migration_service import ManageMigrationService
from utils.guild_language import invalidate_guild_language

GUILD, ADMIN, MEMBER = 100_000_000_000_000_001, 100_000_000_000_000_002, 100_000_000_000_000_003


class FakeRepo:
    """``bot.db.manage_migrations`` in memory, with the same rules."""

    def __init__(self):
        self.rows = []

    def _get(self, transfer_id):
        return next(r for r in self.rows if r["id"] == transfer_id)

    def _latest(self, guild_id):
        rows = [r for r in self.rows if r["guild_id"] == guild_id]
        return rows[-1] if rows else None

    def _running(self, guild_id):
        return any(r["guild_id"] == guild_id and r["state"] in RUNNING for r in self.rows)

    async def create(self, guild_id, origin, actor_id, runner):
        if self._running(guild_id):
            return None
        now = datetime.now(timezone.utc)
        self.rows.append({
            "id": str(uuid.uuid4()), "guild_id": guild_id, "state": "pending", "step": None,
            "origin": origin, "actor_id": actor_id, "modules": {}, "report": {}, "previous": {},
            "choices": {}, "export_origin": None, "error": None, "attempts": 0,
            "runner": runner, "push_stamp": 0, "synced": True, "stale": False,
            "created_at": now, "updated_at": now, "finished_at": None})
        return copy.deepcopy(self.rows[-1])

    async def reopen(self, transfer_id, origin, actor_id, runner):
        row = self._get(transfer_id)
        if self._running(row["guild_id"]) or row["state"] == "cancelled":
            return None
        row.update(state="pending", origin=origin, actor_id=actor_id or row["actor_id"],
                   runner=runner, error=None, attempts=0, finished_at=None)
        return copy.deepcopy(row)

    async def update(self, transfer_id, *, finished=False, **fields):
        row = self._get(transfer_id)
        row.update(copy.deepcopy(fields), updated_at=datetime.now(timezone.utc))
        if finished:
            row["finished_at"] = datetime.now(timezone.utc)
        return copy.deepcopy(row)

    async def heartbeat(self, transfer_id):
        pass

    async def latest(self, guild_id):
        return copy.deepcopy(self._latest(guild_id))

    async def latest_many(self, guild_ids):
        return {i: copy.deepcopy(self._latest(i)) for i in guild_ids if self._latest(i)}

    async def claim_stale(self, runner, stale_seconds=120):
        rows = [r for r in self.rows if r["state"] in RUNNING and r["stale"]]
        for row in rows:
            row.update(runner=runner, stale=False, attempts=row["attempts"] + 1)
        return copy.deepcopy(rows)

    async def stamp(self, transfer_id, now_ms):
        row = self._get(transfer_id)
        row["push_stamp"] = max(now_ms, row["push_stamp"] + 1)
        row["synced"] = False
        return row["push_stamp"]

    async def mark_synced(self, transfer_id, stamp):
        row = self._get(transfer_id)
        if row["push_stamp"] == stamp:
            row["synced"] = True

    async def unsynced(self, limit=50):
        return copy.deepcopy([r for r in self.rows if not r["synced"]])

    async def with_later(self):
        return copy.deepcopy([r for r in self.rows
                              if r["state"] == "done" and "later" in r["modules"].values()])

    async def unreachable(self, max_attempts):
        return copy.deepcopy([
            r for r in self.rows if r["state"] == "failed" and r["origin"] == "auto"
            and r["error"] == "manage_unreachable" and r["attempts"] < max_attempts])

    async def delete(self, transfer_id):
        self.rows.remove(self._get(transfer_id))


class FakeDB:
    def __init__(self):
        self.manage_migrations = FakeRepo()
        self.guilds = {}
        self.subscriptions = set()
        self.writes = 0

    async def get_guild(self, guild_id):
        return copy.deepcopy(self.guilds.get(guild_id))

    async def update_guild_data(self, guild_id, path, value):
        self.writes += 1
        node = self.guilds.setdefault(guild_id, {"data": {}})["data"]
        *parents, leaf = path.split(".")
        for key in parents:
            node = node.setdefault(key, {})
        node[leaf] = copy.deepcopy(value)

    async def list_social_subscriptions(self, guild_id):
        return [{"platform": p, "target_id": t} for p, t in self.subscriptions]

    async def remove_social_subscription(self, guild_id, platform, target_id):
        self.subscriptions.discard((platform, target_id))


class FakeModule:
    @classmethod
    async def before_config_delete(cls, bot, guild_id):
        pass


class FakeManager:
    def __init__(self, db, available):
        self.db, self.available = db, set(available)
        self.registered_modules = {}

    def is_available(self, module_id, guild_id=None):
        return module_id in self.available

    def stored_modules(self, row, guild_id):
        return ((row or {}).get("data") or {}).get("modules") or {}

    def owns(self, config):
        return True

    async def save_module_config(self, guild_id, module_id, config):
        self.registered_modules[module_id] = FakeModule
        await self.db.update_guild_data(guild_id, f"modules.{module_id}", config)
        return True, None

    async def get_module_instance(self, guild_id, module_id):
        config = self.stored_modules(await self.db.get_guild(guild_id), guild_id).get(module_id)
        if not config:
            return None
        paused = config.get("state") == "paused"
        return SimpleNamespace(enabled=not paused, is_paused=paused)

    async def reload_module(self, guild, module_id, action=None):
        return {"ok": True}


class FakeClient:
    """Manage: what it has for a server, and what it was told."""

    def __init__(self, parts):
        self.parts = parts
        self.unknown = False
        self.closed = False
        self.down = False
        self.backup = None
        self.version = 1
        self.pushes = []
        self.exports = 0

    async def lookup(self, guild_id, **kwargs):
        if self.closed:
            raise ManageNotOpen("not_open", 404)
        if self.unknown:
            raise ManageUnknownGuild("unknown_guild")
        if self.down:
            raise ManageUnreachable("timeout")
        return {"v": 1, "modules": {k: {"configured": True, "enabled": True}
                                    for k in self.parts}}

    def _export(self, keys):
        return {"v": self.version, "modules": {
            k: {"configured": True, "enabled": True, **v}
            for k, v in self.parts.items() if k in keys}}

    async def export(self, guild_id, modules):
        if self.down:
            raise ManageUnreachable("timeout")
        self.exports += 1
        return self._export(modules)

    async def backup_export(self, guild_id):
        return None if self.backup is None else {**self.backup, "origin": "backup"}

    async def push_status(self, guild_id, payload):
        if self.down:
            raise ManageUnreachable("timeout")
        self.pushes.append(payload)

    async def close(self):
        pass


class Guild:
    def __init__(self, admin_perm=True):
        self.id, self.name = GUILD, "Test"
        self.channels, self.threads, self.roles, self.me = [], [], [], None
        self.preferred_locale = "en-US"
        self._members = {
            ADMIN: SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=admin_perm)),
            MEMBER: SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=False)),
        }

    def get_member(self, user_id):
        return self._members.get(user_id)

    async def fetch_member(self, user_id):
        return None


class Bot:
    def __init__(self, available):
        self.db = FakeDB()
        self.module_manager = FakeManager(self.db, available)
        self.guild = Guild()
        self.guilds = [self.guild]

    def get_guild(self, guild_id):
        return self.guild if guild_id == GUILD else None

    def get_cog(self, name):
        return None


def _converter(key, module_id):
    def convert(data, view, report):
        if data.get("broken"):
            raise RuntimeError("boom")
        report.count("items", 1)
        return Conversion(report=report, config={"from": key, "value": data.get("value", 1)})
    return Converter(key, module_id, convert)


#: Manage key -> Moddy module used by the fake converters.
MODULES = {"welcome": "welcome_channel", "logs": "logs", "levels": "levels",
           "voice": "temp_voice"}


async def _write(bot, guild, conversion):
    module_id = MODULES[conversion.config["from"]]
    await apply_config(bot, guild, module_id, with_state(conversion))


def build(monkeypatch, *, parts=None, available=("welcome_channel", "logs", "levels")):
    """``(service, bot, client)`` with fake converters and writers."""
    monkeypatch.setattr(registry, "_converters",
                        {k: _converter(k, m) for k, m in MODULES.items()})
    invalidate_guild_language()
    bot = Bot(available)
    client = FakeClient(parts if parts is not None else
                        {"welcome": {"data": {}}, "logs": {"data": {}}})
    service = ManageMigrationService(bot, client=client, enabled=True)
    service.push_backoff = (0.0,)
    service._applier = lambda key: _write if key in MODULES else None
    bot.manage_migration = service
    return service, bot, client


def modules_of(bot):
    return bot.db.guilds.get(GUILD, {}).get("data", {}).get("modules", {})
