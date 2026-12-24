"""Server backups (docs/features/SERVER_BACKUPS.md).

The core is tested alone; the service runs against ``FakeDiscord``, a small
in-memory Discord (roles, channels, emojis, settings, templates) that applies
the calls, so a restoration is judged on the server it leaves behind.
"""

from __future__ import annotations

import asyncio
import copy
import json
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path

import discord
import pytest

from actions import guard, runner
from actions.registry import get as get_action
from actions.spec import ActionContext, Actor
from core.serverbackup import code, elements, plan as planner, remap, snapshot, template
from core.serverbackup.elements import CHANNELS, ELEMENTS, EMOJIS, MODULES, PERMISSIONS, ROLES, SETTINGS
from services import server_backup_service as service_module
from services.server_backup_service import BackupError, BackupService
from utils import backup_views as views

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
BOT, OWNER, ADMIN = 7, 1000, 1001
VIEW, SEND, ADMINISTRATOR = 1 << 10, 1 << 11, 1 << 3


# ── a small Discord ──────────────────────────────────────────────────────────


def http_error(kind, status, error_code=0):
    return kind(types.SimpleNamespace(status=status, reason="no"), {"code": error_code, "message": "no"})


class FakeDiscord:
    """The REST calls the service makes, on servers held in memory."""

    def __init__(self):
        self.guilds, self.next_id, self.calls, self.refuse = {}, 10_000, [], {}
        self.templates = {}

    def new_id(self):
        self.next_id += 1
        return str(self.next_id)

    def add(self, guild_id, name, *, roles=(), channels=(), emojis=(), **settings):
        base = [{"id": str(guild_id), "name": "@everyone", "position": 0, "permissions": "1024"},
                {"id": str(guild_id + 1), "name": "Moddy", "position": len(roles) + 1, "managed": True,
                 "tags": {"bot_id": str(BOT)}, "permissions": "8"}]
        self.guilds[guild_id] = {
            "guild": {"id": str(guild_id), "name": name, "verification_level": 1, "icon": None,
                      "afk_channel_id": None, "system_channel_id": None, **settings},
            "roles": base + [dict(r) for r in roles], "channels": [dict(c) for c in channels],
            "emojis": [dict(e) for e in emojis], "stickers": []}

    def _log(self, name, *args):
        self.calls.append((name, *args))
        for key, error in self.refuse.items():
            if key == name or key == (name, args[-1] if args else None):
                raise error

    async def get_guild(self, guild_id, *, with_counts=True):
        return copy.deepcopy(self.guilds[guild_id]["guild"])

    async def get_roles(self, guild_id):
        return copy.deepcopy(self.guilds[guild_id]["roles"])

    async def get_all_guild_channels(self, guild_id):
        return copy.deepcopy(self.guilds[guild_id]["channels"])

    async def get_all_custom_emojis(self, guild_id):
        return copy.deepcopy(self.guilds[guild_id]["emojis"])

    async def get_all_guild_stickers(self, guild_id):
        return copy.deepcopy(self.guilds[guild_id]["stickers"])

    async def get_from_cdn(self, url):
        return b"\x89PNG" + url.encode()

    async def create_role(self, guild_id, *, reason=None, **fields):
        self._log("create_role", fields["name"])
        assert reason
        roles = self.guilds[guild_id]["roles"]
        for role in roles:
            if role["position"] >= 1:
                role["position"] += 1
        role = {"id": self.new_id(), "position": 1, "permissions": "0", **fields}
        roles.append(role)
        return role

    async def edit_role(self, guild_id, role_id, *, reason=None, **fields):
        self._log("edit_role", role_id)
        next(r for r in self.guilds[guild_id]["roles"] if r["id"] == str(role_id)).update(fields)

    async def move_role_position(self, guild_id, positions, *, reason=None):
        self._log("move_role_position")
        wanted = {p["id"]: p["position"] for p in positions}
        for role in self.guilds[guild_id]["roles"]:
            role["position"] = wanted.get(role["id"], role["position"])

    async def delete_role(self, guild_id, role_id, *, reason=None):
        self._log("delete_role", role_id)
        state = self.guilds[guild_id]
        state["roles"] = [r for r in state["roles"] if r["id"] != str(role_id)]

    def _channel(self, channel_id):
        for state in self.guilds.values():
            for channel in state["channels"]:
                if channel["id"] == str(channel_id):
                    return state, channel
        raise http_error(discord.NotFound, 404)

    async def create_channel(self, guild_id, kind, *, reason=None, **options):
        self._log("create_channel", options["name"])
        channel = {"id": self.new_id(), "type": kind, "position": 999, "permission_overwrites": [],
                   **options}
        self.guilds[guild_id]["channels"].append(channel)
        return channel

    async def edit_channel(self, channel_id, *, reason=None, **options):
        self._log("edit_channel", channel_id)
        self._channel(channel_id)[1].update(options)

    async def delete_channel(self, channel_id, *, reason=None):
        self._log("delete_channel", channel_id)
        state, channel = self._channel(channel_id)
        state["channels"].remove(channel)

    async def bulk_channel_update(self, guild_id, data, *, reason=None):
        self._log("bulk_channel_update")
        for item in data:
            self._channel(item["id"])[1]["position"] = item["position"]

    async def edit_guild(self, guild_id, *, reason=None, **fields):
        self._log("edit_guild", next(iter(fields)))
        self.guilds[guild_id]["guild"].update(fields)

    async def create_custom_emoji(self, guild_id, name, image, *, roles=None, reason=None):
        self._log("create_custom_emoji", name)
        assert image.startswith("data:image/png;base64,")
        emoji = {"id": self.new_id(), "name": name, "animated": False, "roles": roles or []}
        self.guilds[guild_id]["emojis"].append(emoji)
        return emoji

    async def delete_custom_emoji(self, guild_id, emoji_id, *, reason=None):
        self._log("delete_custom_emoji", emoji_id)
        state = self.guilds[guild_id]
        state["emojis"] = [e for e in state["emojis"] if e["id"] != str(emoji_id)]

    # templates
    async def get_template(self, template_code):
        for found in self.templates.values():
            if found["code"] == template_code:
                return copy.deepcopy(found)
        raise http_error(discord.NotFound, 404, 10057)

    async def guild_templates(self, guild_id):
        return [self.templates[guild_id]] if guild_id in self.templates else []

    async def create_template(self, guild_id, payload):
        self._log("create_template", guild_id)
        assert guild_id not in self.templates, "Discord: one template per server"
        self.templates[guild_id] = {
            "code": "35dYK48AVgeW", **payload, "updated_at": "2026-12-22T23:54:08+00:00",
            "usage_count": 0, "creator_id": "1", "is_dirty": None}
        return self.templates[guild_id]

    async def sync_template(self, guild_id, template_code):
        self._log("sync_template", guild_id)
        return self.templates[guild_id]

    async def edit_template(self, guild_id, template_code, payload):
        self.templates[guild_id].update(payload)
        return self.templates[guild_id]

    async def delete_template(self, guild_id, template_code):
        del self.templates[guild_id]


class FakeGuild:
    def __init__(self, bot, guild_id, *, admin=True, permissions=None, features=()):
        self.bot, self.id, self.owner_id, self.features = bot, guild_id, OWNER, list(features)
        self.emoji_limit, self.sticker_limit, self.bitrate_limit = 50, 5, 96000
        self.blind = set()
        self.rules_channel = self.public_updates_channel = self.safety_alerts_channel = None
        self.permissions = permissions or (
            discord.Permissions(administrator=True) if admin else discord.Permissions(0))
        if self.permissions.administrator:
            self.permissions = discord.Permissions.all()

    @property
    def state(self):
        return self.bot.http.guilds[self.id]

    @property
    def name(self):
        return self.state["guild"]["name"]

    @property
    def me(self):
        role = next(r for r in self.state["roles"] if r["name"] == "Moddy")
        return types.SimpleNamespace(
            id=BOT, guild_permissions=self.permissions, top_role=types.SimpleNamespace(
                position=role["position"]),
            roles=[types.SimpleNamespace(id=self.id), types.SimpleNamespace(id=int(role["id"]))])

    @property
    def channels(self):
        return [self.get_channel(int(c["id"])) for c in self.state["channels"]]

    def get_channel(self, channel_id):
        seen = channel_id not in self.blind
        return types.SimpleNamespace(id=channel_id, permissions_for=lambda me: types.SimpleNamespace(
            view_channel=seen))


class FakeBackups:
    def __init__(self):
        self.rows, self.assets, self.jobs = {}, {}, {}

    async def create(self, *, assets, limit=None, **row):
        if limit is not None and await self.count(row["guild_id"]) >= limit:
            return None
        row = json.loads(json.dumps(row))
        row.update(id=str(uuid.uuid4()), size_bytes=10, created_at=datetime.now(timezone.utc))
        self.rows[row["id"]] = row
        self.assets.update({(row["id"], k): v for k, v in assets.items()})
        return {k: v for k, v in row.items() if k != "snapshot"}

    async def count(self, guild_id):
        return sum(r["guild_id"] == guild_id and r["kind"] == "manual" for r in self.rows.values())

    async def get(self, backup_id):
        return self.rows.get(backup_id)

    async def by_code(self, value):
        return next((r for r in self.rows.values() if r["code"] == value), None)

    async def list(self, guild_id):
        return [r for r in self.rows.values() if r["guild_id"] == guild_id]

    async def delete(self, backup_id, guild_id):
        return self.rows.pop(backup_id, None)

    async def drop_old_auto(self, guild_id, keep):
        self.rows = {k: r for k, r in self.rows.items()
                     if r["guild_id"] != guild_id or r["kind"] != "auto" or k in keep}

    async def asset(self, backup_id, key):
        return self.assets.get((backup_id, key))

    async def start_job(self, **row):
        if any(j["guild_id"] == row["guild_id"] and j["status"] == "running"
               for j in self.jobs.values()):
            return None
        job = {"id": str(uuid.uuid4()), "status": "running", "report": {}, "safety_id": None, **row}
        self.jobs[job["id"]] = job
        return job

    async def beat(self, job_id, **values):
        self.jobs[job_id].update(values)

    async def finish_job(self, job_id, status, **values):
        self.jobs[job_id].update(values, status=status)

    async def claim_interrupted(self, stale):
        out = [j for j in self.jobs.values() if j["status"] == "running"]
        for job in out:
            job["status"] = "interrupted"
        return out


class FakeManager:
    def __init__(self, bot):
        self.bot, self.registered_modules = bot, {"starboard": object, "tickets": object}
        self.reloaded = []

    def stored_modules(self, row, guild_id=None):
        return (row or {}).get("data", {}).get("modules", {})

    def owns(self, config):
        return (config or {}).get("app", "moddy") == "moddy"

    def is_available(self, module_id, guild_id):
        return module_id in self.registered_modules

    async def save_module_config(self, guild_id, module_id, config, actor_id=None, locale=None):
        self.bot.db.guilds.setdefault(guild_id, {"data": {"modules": {}}})[
            "data"]["modules"][module_id] = config
        return True, None

    async def reload_module(self, guild, module_id):
        self.reloaded.append(module_id)


class FakeBot:
    def __init__(self):
        self.http, self.user = FakeDiscord(), types.SimpleNamespace(id=BOT)
        self.redis, self.sent, self.tasks, self._guilds = None, [], [], {}
        self.db = types.SimpleNamespace(pool=object(), backups=FakeBackups(), guilds={})

        async def get_guild_row(guild_id):
            return self.db.guilds.get(guild_id)

        async def send_dm(user, **kw):
            self.sent.append(kw)
        self.db.get_guild = get_guild_row
        self.notifications = types.SimpleNamespace(send_dm=send_dm)
        self.module_manager = FakeManager(self)
        self.backups = BackupService(self)

    def guild(self, guild_id, **kw):
        self._guilds[guild_id] = FakeGuild(self, guild_id, **kw)
        return self._guilds[guild_id]

    def get_guild(self, guild_id):
        return self._guilds.get(guild_id)

    def get_user(self, user_id):
        return types.SimpleNamespace(id=user_id)

    def get_cog(self, name):
        return None

    def spawn(self, coro, *, name=None):
        self.tasks.append(asyncio.get_running_loop().create_task(coro))


def allow(target, allowed=0, denied=0, kind=0):
    return {"id": str(target), "type": kind, "allow": str(allowed), "deny": str(denied)}


SOURCE, TARGET = 100, 500


def source_server(bot, **kw):
    """Two roles, a category, a private channel, an emoji, two modules."""
    bot.http.add(SOURCE, "Source", system_channel_id="303", roles=[
        {"id": "201", "name": "Member", "position": 1, "permissions": "2048", "color": 5},
        {"id": "202", "name": "Staff", "position": 2, "permissions": "8192", "hoist": True},
    ], channels=[
        {"id": "301", "type": 4, "name": "Team", "position": 0},
        {"id": "302", "type": 0, "name": "private", "position": 0, "parent_id": "301",
         "topic": "Shh", "permission_overwrites": [allow(SOURCE, denied=VIEW), allow(202, VIEW),
                                                    allow(4242, VIEW, kind=1)]},
        {"id": "303", "type": 0, "name": "general", "position": 0},
        {"id": "304", "type": 2, "name": "Voice", "position": 1, "bitrate": 384000},
    ], emojis=[{"id": "401", "name": "wow", "animated": False}])
    bot.db.guilds[SOURCE] = {"data": {"settings": {}, "modules": {
        "starboard": {"channel_id": 303, "roles": ["202", "999"], "text": "<#303> <@&202>"},
        "tickets": {"app": "altguard", "x": 1}}}}
    return bot.guild(SOURCE, **kw)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(service_module, "PAUSE", 0)

    async def free(bot, guild_id):
        return False
    monkeypatch.setattr("utils.subscription.is_guild_premium", free)


OWNER_ACTOR = types.SimpleNamespace(id=OWNER, member=None)


async def restore(bot, guild, ref, chosen=ELEMENTS, replace=False, **kw):
    service = bot.backups
    source = await service.find(ref)
    prepared = await service.prepare(guild, source, list(chosen), replace)
    job = await service.start(guild, OWNER_ACTOR, source, list(chosen), replace, **{
        "confirm_name": guild.name, "digest": prepared.plan.digest, "locale": "en-US", **kw})
    await asyncio.gather(*bot.tasks)
    return bot.db.backups.jobs[job["id"]]


def tree(bot, guild_id):
    """The structure, by names only."""
    state = bot.http.guilds[guild_id]
    names = {i["id"]: i["name"] for key in ("roles", "channels") for i in state[key]}
    roles = [r["name"] for r in sorted(state["roles"], key=lambda r: r["position"])
             if not r.get("managed")]
    channels = {(c["name"], names.get(c.get("parent_id"))): sorted(
        (names[o["id"]], o["allow"], o["deny"]) for o in c.get("permission_overwrites") or ()
        if o["type"] == 0) for c in state["channels"]}
    return roles, channels


# ── codes, elements ──────────────────────────────────────────────────────────


def test_codes():
    fresh = code.new_code()
    assert len(fresh) == 16 and code.parse(code.pretty(fresh).lower()) == ("backup", fresh)
    assert code.parse("ABCD-EFGH-JKMN-OIL1").value.endswith("0111"), "letters people mix up"
    for text in ("https://discord.new/35dYK48AVgeW", "discord.com/template/35dYK48AVgeW",
                 "<https://discord.new/35dYK48AVgeW>", "35dYK48AVgeW", "t.35dYK48AVgeW"):
        assert code.parse(text) == ("template", "35dYK48AVgeW"), text
    ref = f"b.{uuid.uuid4()}"
    assert code.parse(ref) == ("id", ref[2:])
    for text in ("", None, "nope", "https://evil.test/35dYK48AVgeW", "b.123", "t.../x"):
        assert code.parse(text) is None, text


def test_modules_only_with_everything_else():
    assert elements.clean(ELEMENTS) == list(ELEMENTS)
    assert elements.clean([ROLES, MODULES]) == [ROLES]
    assert elements.for_capture([PERMISSIONS]) == [CHANNELS, PERMISSIONS]
    assert elements.from_mask(elements.to_mask([ROLES, EMOJIS])) == [ROLES, EMOJIS]


# ── the plan ─────────────────────────────────────────────────────────────────


def snap_of(guild_id=1, roles=(), channels=(), chosen=ELEMENTS, **kw):
    return snapshot.build(guild={"id": guild_id, "name": "S"}, bot_id=BOT, elements=chosen, channels=channels,
                          roles=[{"id": guild_id, "name": "@everyone", "permissions": "0"}, *roles], **kw)


def facts(guild_id=1, **kw):
    return planner.Facts(**{"guild_id": guild_id, "bot_id": BOT, "bot_top": 50, "bot_admin": True, **kw})


def role(role_id, name, position=1, **kw):
    return {"id": str(role_id), "name": name, "position": position, "permissions": "0", **kw}


def channel(channel_id, name, kind=0, position=0, **kw):
    return {"id": str(channel_id), "name": name, "type": kind, "position": position, **kw}


def test_the_same_server_has_nothing_to_change():
    data = snap_of(roles=[role(2, "A"), role(3, "B", 1)], channels=[
        channel(4, "x"), channel(5, "x", position=0), channel(6, "Forum", 15, available_tags=[
            {"id": "9", "name": "bug"}])])
    result = planner.compute(data, copy.deepcopy(data), facts(), ELEMENTS, replace=True)
    assert result.empty and not result.skipped


def test_add_never_deletes_and_replace_does():
    backup, live = snap_of(channels=[channel(4, "a")]), snap_of(2, [role(8, "Extra")], [channel(9, "b")])
    added = planner.compute(backup, live, facts(2), ELEMENTS)
    assert {op.kind for op in added.ops} == {"create"}
    replaced = planner.compute(backup, live, facts(2), ELEMENTS, replace=True)
    assert {(op.element, op.name) for op in replaced.ops if op.kind == "delete"} == {
        (ROLES, "Extra"), (CHANNELS, "b")}
    assert added.digest != replaced.digest


def test_unselected_elements_are_not_touched():
    backup, live = snap_of(roles=[role(2, "R")], channels=[channel(4, "a")]), snap_of(2)
    result = planner.compute(backup, live, facts(2), [ROLES], replace=True)
    assert {op.element for op in result.ops} == {ROLES}


def test_out_of_reach_things_are_left_alone():
    backup = snap_of(roles=[role(2, "High", 60, color=3)])
    live = snap_of(2, [role(5, "High", 60), role(6, "Higher", 70),
                       role(7, "Bot", 3, managed=True)], [channel(8, "rules")])
    result = planner.compute(backup, live, facts(2, protected_channels=frozenset({"8"})), ELEMENTS,
                             replace=True)
    assert result.ops == []
    assert {(r, n) for r, _, n in result.skipped} == {
        ("role_above", "High"), ("role_above", "Higher"), ("community_channel", "rules")}


def test_moddy_only_gives_what_it_has():
    held = VIEW | SEND | (1 << 28) | (1 << 4)
    backup = snap_of(roles=[role(2, "Boss", permissions=str(ADMINISTRATOR | SEND))], channels=[
        channel(4, "a", permission_overwrites=[allow(1, 0, VIEW | (1 << 13)), allow(2, 1 << 28)])])
    result = planner.compute(backup, snap_of(2), facts(2, bot_admin=False, bot_permissions=held),
                             ELEMENTS)
    assert result.of(ROLES)[0].data["permissions"] == str(SEND)
    assert {"role_permissions", "channel_permissions"} <= set(result.warnings)


def test_a_private_channel_stays_private_and_visible_to_moddy():
    low = facts(2, bot_admin=False, bot_permissions=VIEW | SEND, bot_roles=frozenset({"77"}))
    out = planner.overwrites([allow(1, denied=VIEW), allow(9, VIEW), allow(55, VIEW, kind=1)], [],
                             {"1": "2"}, low, same_guild=False)
    assert out.missing == 2, "a missing role and a member of the other server"
    assert {(o["type"], o["id"], o["allow"], o["deny"]) for o in out.items} == {
        (0, "2", "0", str(VIEW)), (1, str(BOT), str(VIEW), "0")}


def test_overwrites_the_backup_does_not_know_stay():
    live = [allow(70, VIEW), allow(71, VIEW), allow(9, VIEW, kind=1)]
    out = planner.overwrites([], live, {"1": "2", "x": "71"}, facts(2), same_guild=False, keep=["70"])
    assert {o["id"] for o in out.items} == {"70", "9"}, "71 is known to the backup, which has no entry"


def test_discord_limits():
    many = [channel(1000 + i, f"c{i}") for i in range(400)]
    live = snap_of(2, channels=[channel(5000 + i, f"d{i}") for i in range(200)])
    added = planner.compute(snap_of(channels=many), live, facts(2), ELEMENTS)
    assert added.blockers == ["too_many_channels"]
    replaced = planner.compute(snap_of(channels=many), live, facts(2), ELEMENTS, replace=True)
    assert not replaced.blockers and replaced.delete_first == [CHANNELS]


def test_community_channels_elsewhere():
    backup = snap_of(channels=[channel(4, "news", 5, permission_overwrites=[allow(1, denied=VIEW)]),
                               channel(5, "stage", 13)])
    result = planner.compute(backup, snap_of(2), facts(2), [CHANNELS])
    assert [op.data["type"] for op in result.of(CHANNELS)] == [0, 2]
    assert {"community_types", "channels_public"} <= set(result.warnings)


def test_forum_tags_keep_their_ids():
    live = [{"id": "9", "name": "bug", "moderated": False, "emoji_id": None, "emoji_name": None},
            {"id": "10", "name": "extra", "moderated": False, "emoji_id": None, "emoji_name": None}]
    wanted = [{"name": "bug", "moderated": True, "emoji_id": "404", "emoji_name": None}]
    out = planner.tags(planner.Plan(), wanted, live)
    assert [(t["id"], t["moderated"], t["emoji_id"]) for t in out] == [("9", True, None),
                                                                      ("10", False, None)]


def test_remap():
    config = {"channel": 111, "roles": ["222", "333", "444"], "222": {"on": True}, "n": 5,
              "text": "<#111> <@&222> <:a:555> <@111>"}
    out = remap.remap(config, {"111": "911", "222": "922", "555": "955"}, {"111", "222", "333"})
    assert out == {"channel": 911, "roles": ["922", "444"], "922": {"on": True}, "n": 5,
                   "text": "<#911> <@&922> <:a:955> <@111>"}
    live = {"panels": [{"id": "p1", "message_id": 5}], "message_id": 6}
    assert remap.graft_messages({"panels": [{"id": "p1"}, {"id": "p2"}]}, live) == {
        "panels": [{"id": "p1", "message_id": 5}, {"id": "p2"}], "message_id": 6}


TEMPLATE = {"code": "35dYK48AVgeW", "name": "test", "creator_id": "1",
            "updated_at": "2026-12-22T23:54:08+00:00", "serialized_source_guild": {
                "name": "Moddev", "description": None, "verification_level": 2,
                "system_channel_id": 6, "afk_channel_id": None, "icon_hash": "abc", "roles": [
                    {"id": 0, "name": "@everyone", "permissions": "1024"},
                    {"id": 2, "name": "Low", "permissions": "0", "icon": "x"},
                    {"id": 5, "name": "High", "permissions": "2048"}],
                "channels": [
                    {"id": 4, "type": 4, "name": "Cat", "position": 0, "parent_id": None,
                     "permission_overwrites": []},
                    {"id": 6, "type": 0, "name": "chat", "position": 0, "parent_id": 4,
                     "permission_overwrites": [
                         {"id": 0, "type": 0, "allow": "0", "deny": "1024"},
                         {"id": 5, "type": 0, "allow": "1024", "deny": "0"}]}]}}


def test_template_as_a_snapshot():
    data = template.to_snapshot(TEMPLATE)
    assert [r["position"] for r in data["roles"]] == [0, 1, 2]
    assert data["roles"][1]["icon"] is None and data["settings"]["images"] == {}
    assert data["channels"][1]["parent_id"] == "4"
    assert snapshot.counts(data)["roles"] == 2


# ── the service ──────────────────────────────────────────────────────────────


async def test_backup_then_restore_on_another_server():
    bot = FakeBot()
    source = source_server(bot)
    bot.http.add(TARGET, "Target", roles=[{"id": "601", "name": "Old", "position": 1}],
                 channels=[{"id": "701", "type": 0, "name": "general", "position": 0}])
    target = bot.guild(TARGET)
    row, left_out = await bot.backups.create(source, ADMIN, "Mine", list(ELEMENTS))
    assert left_out == {"hidden": 0, "pictures": 0}
    saved = bot.db.backups.rows[row["id"]]["snapshot"]
    assert list(saved["modules"]) == ["starboard"], "a module another app runs is not ours to export"

    job = await restore(bot, target, code.pretty(row["code"]))
    assert job["status"] == "done", job["report"]
    roles, channels = tree(bot, TARGET)
    assert [r for r in roles if r != "Old"] == ["@everyone", "Member", "Staff"], "and in that order"
    assert roles.count("Old") == 1, "nothing deleted"
    assert channels["private", "Team"] == [("@everyone", "0", str(VIEW)), ("Staff", str(VIEW), "0")]
    state = bot.http.guilds[TARGET]
    assert sum(c["name"] == "general" for c in state["channels"]) == 1, "reused, not duplicated"
    ids = {c["name"]: c["id"] for c in state["channels"]}
    assert state["guild"]["system_channel_id"] == ids["general"] == "701"
    assert next(c for c in state["channels"] if c["name"] == "Voice")["bitrate"] == 96000
    assert [e["name"] for e in state["emojis"]] == ["wow"]
    staff = next(r["id"] for r in state["roles"] if r["name"] == "Staff")
    assert bot.db.guilds[TARGET]["data"]["modules"]["starboard"] == {
        "channel_id": 701, "roles": [staff, "999"], "text": f"<#701> <@&{staff}>"}
    assert bot.module_manager.reloaded == ["starboard"]

    # A private channel is created private: no later edit was needed.
    private = ids["private"]
    assert ("edit_channel", private) not in bot.http.calls
    # The server as it was is saved, and the owner told.
    autos = [r for r in bot.db.backups.rows.values() if r["kind"] == "auto"]
    assert len(autos) == 1 and autos[0]["guild_id"] == TARGET
    assert autos[0]["guild_name"] == "Target"
    assert code.pretty(autos[0]["code"]) in bot.sent[0]["variables"]["details"]

    # Running it again finds nothing left to do.
    again = await bot.backups.prepare(target, await bot.backups.find(row["code"]), list(ELEMENTS), False)
    assert again.plan.empty, again.plan.ops


async def test_replace_puts_the_same_server_back():
    bot = FakeBot()
    guild = source_server(bot)
    row, _ = await bot.backups.create(guild, OWNER, "", list(ELEMENTS))
    before = tree(bot, SOURCE)
    state = bot.http.guilds[SOURCE]
    state["channels"] = [c for c in state["channels"] if c["name"] != "private"]
    state["channels"].append({"id": "999", "type": 0, "name": "raid", "position": 5})
    state["roles"].append({"id": "998", "name": "Raider", "position": 3})
    state["roles"][1]["position"] = 4
    next(r for r in state["roles"] if r["id"] == "201")["name"] = "Renamed"
    job = await restore(bot, guild, row["code"], replace=True)
    assert job["status"] == "done", job["report"]
    assert tree(bot, SOURCE) == before


async def test_a_template_is_restored_on_an_existing_server():
    bot = FakeBot()
    bot.http.add(TARGET, "Target")
    bot.http.templates[1] = TEMPLATE
    job = await restore(bot, bot.guild(TARGET), "https://discord.new/35dYK48AVgeW",
                        elements.TEMPLATE_ELEMENTS)
    assert job["status"] == "done", job["report"]
    roles, channels = tree(bot, TARGET)
    assert roles == ["@everyone", "Low", "High"]
    assert channels["chat", "Cat"] == [("@everyone", "0", str(VIEW)), ("High", str(VIEW), "0")]
    assert bot.http.guilds[TARGET]["guild"]["name"] == "Moddev"


async def test_one_refusal_costs_one_step():
    bot = FakeBot()
    source = source_server(bot)
    bot.http.add(TARGET, "Target")
    row, _ = await bot.backups.create(source, OWNER, "", list(ELEMENTS))
    bot.http.refuse["create_role", "Staff"] = http_error(discord.Forbidden, 403)
    job = await restore(bot, bot.guild(TARGET), row["code"])
    assert job["status"] == "partial"
    assert [ROLES, "Staff", "forbidden"] in job["report"]["failed"]
    _, channels = tree(bot, TARGET)
    assert channels["private", "Team"] == [("@everyone", "0", str(VIEW))], "still private"


async def test_no_safety_backup_no_restoration(monkeypatch):
    bot = FakeBot()
    source = source_server(bot)
    bot.http.add(TARGET, "Target")
    row, _ = await bot.backups.create(source, OWNER, "", list(ELEMENTS))
    before = copy.deepcopy(bot.http.guilds[TARGET])

    async def broken(*args, **kw):
        raise RuntimeError("database down")
    monkeypatch.setattr(bot.backups, "create", broken)
    job = await restore(bot, bot.guild(TARGET), row["code"])
    assert job["status"] == "failed" and bot.http.guilds[TARGET] == before


async def test_the_gates_of_a_restoration():
    bot = FakeBot()
    source = source_server(bot)
    row, _ = await bot.backups.create(source, OWNER, "", list(ELEMENTS))
    bot.http.add(TARGET, "Target")
    target = bot.guild(TARGET)
    found = await bot.backups.find(row["code"])
    digest = (await bot.backups.prepare(target, found, list(ELEMENTS), False)).plan.digest
    admin = types.SimpleNamespace(id=ADMIN)

    async def refused(actor=OWNER_ACTOR, name="Target", digest=digest):
        with pytest.raises(BackupError) as caught:
            await bot.backups.start(target, actor, found, list(ELEMENTS), False, confirm_name=name,
                                    digest=digest, locale="en-US")
        return caught.value.code
    assert await refused(actor=admin) == "backup_owner_only"
    assert await refused(name="target") == "backup_wrong_name"
    assert await refused(digest="0" * 16) == "backup_changed"
    bot.db.backups.jobs["x"] = {"guild_id": TARGET, "status": "running"}
    assert await refused() == "backup_running"
    bot.db.backups.jobs.clear()
    bot.http.guilds[TARGET]["roles"].append({"id": "888", "name": "Staff", "position": 1})
    assert await refused() == "backup_changed", "the server moved since the summary"
    assert not [c for c in bot.http.calls if c[0] != "create_template"], "nothing was touched"


async def test_missing_bot_permissions_are_named():
    bot = FakeBot()
    source = source_server(bot)
    row, _ = await bot.backups.create(source, OWNER, "", list(ELEMENTS))
    bot.http.add(TARGET, "Target")
    target = bot.guild(TARGET, permissions=discord.Permissions(view_channel=True))
    with pytest.raises(BackupError) as caught:
        await bot.backups.prepare(target, await bot.backups.find(row["code"]), [ROLES, SETTINGS], False)
    assert caught.value.info["permissions"] == ["manage_roles", "manage_guild"]


async def test_limit_and_hidden_channels():
    bot = FakeBot()
    guild = source_server(bot)
    guild.blind.add(302)
    guild.bitrate_limit = 384000
    row, left_out = await bot.backups.create(guild, OWNER, "", list(ELEMENTS))
    assert left_out["hidden"] == 1
    assert "private" not in [c["name"] for c in bot.db.backups.rows[row["id"]]["snapshot"]["channels"]]
    for _ in range(service_module.FREE_LIMIT - 1):
        await bot.backups.create(guild, OWNER, "", [ROLES])
    with pytest.raises(BackupError) as caught:
        await bot.backups.create(guild, OWNER, "", [ROLES])
    assert (caught.value.code, caught.value.info) == ("backup_limit", {"max": 3})
    # Replacing never deletes the channel Moddy cannot see.
    prepared = await bot.backups.prepare(guild, await bot.backups.find(row["code"]), list(ELEMENTS), True)
    assert prepared.plan.empty


async def test_interrupted_restorations_are_reported_once():
    bot = FakeBot()
    source_server(bot)
    await bot.db.backups.start_job(guild_id=SOURCE, actor_id=OWNER, source_ref="b.x", total=3,
                                   locale="fr")
    assert await bot.backups.sweep() == 1 and await bot.backups.sweep() == 0
    assert bot.sent[0]["content"].template_id == "backups.interrupted"


# ── actions ──────────────────────────────────────────────────────────────────


def ctx(bot, guild, user_id, *, surface="slash", admin=True):
    member = types.SimpleNamespace(id=user_id, roles=[], guild_permissions=discord.Permissions.all()
                                   if admin else discord.Permissions(manage_guild=True))
    return ActionContext(bot=bot, guild=guild, channel=None,
                         actor=Actor(surface=surface, member=member, user_id=user_id))


ACTIONS = ("create", "show", "list", "delete", "preview", "restore", "stop", "template",
           "template_publish", "template_edit", "template_delete")


@pytest.mark.parametrize("name", ACTIONS)
def test_only_administrators_and_never_a_shade(name):
    bot = FakeBot()
    guild = source_server(bot)
    spec = get_action(f"backups.{name}")
    assert spec.member_perms == ("administrator",) and "shade" not in spec.surfaces
    params = types.SimpleNamespace()
    refused = guard.check(spec, ctx(bot, guild, ADMIN, admin=False), params)
    if asyncio.iscoroutine(refused):
        refused = asyncio.run(refused)
    assert refused.reason_code == "member_perms"


async def test_a_full_backup_gives_a_template_link():
    bot = FakeBot()
    guild = source_server(bot)
    first = await runner.run("backups.create", ctx(bot, guild, ADMIN), {"elements": list(ELEMENTS)})
    assert first.ok and first.native["template"] == {"code": "35dYK48AVgeW", "created": True}
    second = await runner.run("backups.create", ctx(bot, guild, ADMIN), {"elements": list(ELEMENTS)})
    assert second.native["template"]["created"] is False, "one template per server: updated"
    part = await runner.run("backups.create", ctx(bot, guild, ADMIN), {"elements": [ROLES]})
    assert part.native["template"] is None


async def test_the_link_can_be_named_but_its_code_stays():
    bot = FakeBot()
    guild = source_server(bot)
    none = await runner.run("backups.template_edit", ctx(bot, guild, ADMIN), {"name": "Mine"})
    assert none.reason_code == "template_none"
    await runner.run("backups.template_publish", ctx(bot, guild, ADMIN), {})
    done = await runner.run("backups.template_edit", ctx(bot, guild, ADMIN), {
        "name": "", "description": "A calm server"})
    assert (done.native["name"], done.native["description"]) == ("Source", "A calm server")
    assert done.native["code"] == "35dYK48AVgeW"


async def test_customising_starts_from_what_is_there():
    bot = FakeBot()
    guild = source_server(bot)
    opened, answers = [], []

    async def send_modal(modal):
        opened.append(modal)

    async def send_message(**kw):
        answers.append(kw)
    interaction = types.SimpleNamespace(
        client=bot, guild=guild, guild_id=SOURCE, user=types.SimpleNamespace(id=ADMIN),
        locale=discord.Locale.french, response=types.SimpleNamespace(
            send_modal=send_modal, send_message=send_message))
    await views.TemplateButton("edit").callback(interaction)
    assert answers and not opened, "no template yet"
    await bot.http.create_template(SOURCE, {"name": "Mine", "description": "Calm"})
    await views.TemplateButton("edit").callback(interaction)
    assert (opened[0].name.default, opened[0].description.default) == ("Mine", "Calm")


async def test_a_template_refusal_never_costs_the_backup():
    bot = FakeBot()
    guild = source_server(bot)
    bot.http.refuse["create_template"] = http_error(discord.Forbidden, 403)
    result = await runner.run("backups.create", ctx(bot, guild, ADMIN), {"elements": list(ELEMENTS)})
    assert result.ok and result.native["template"] == {"error": "discord"}
    guild.permissions = discord.Permissions(view_channel=True)
    result = await runner.run("backups.create", ctx(bot, guild, ADMIN), {"elements": list(ELEMENTS)})
    assert result.ok and result.native["template"] == {"error": "permission"}


async def test_restore_is_for_the_owner_whatever_the_surface():
    bot = FakeBot()
    guild = source_server(bot)
    row, _ = await bot.backups.create(guild, OWNER, "", list(ELEMENTS))
    for surface in ("slash", "button", "dashboard"):
        result = await runner.run("backups.restore", ctx(bot, guild, ADMIN, surface=surface), {
            "code": row["code"], "elements": list(ELEMENTS), "confirm_name": "Source", "digest": "x"})
        assert result.reason_code == "backup_owner_only", surface


async def test_a_backup_is_deleted_from_its_server_only():
    bot = FakeBot()
    guild = source_server(bot)
    row, _ = await bot.backups.create(guild, OWNER, "", [ROLES])
    bot.http.add(TARGET, "Target")
    target = bot.guild(TARGET)
    result = await runner.run("backups.delete", ctx(bot, target, OWNER), {"code": row["code"]})
    assert result.reason_code == "backup_unknown" and row["id"] in bot.db.backups.rows
    assert (await runner.run("backups.delete", ctx(bot, guild, ADMIN), {"code": row["code"]})).ok


async def test_dashboard_task(monkeypatch):
    from cogs import server_backups as cog_module
    bot = FakeBot()
    source_server(bot)
    cog = object.__new__(cog_module.ServerBackups)
    cog.bot, cog.service = bot, bot.backups
    member = types.SimpleNamespace(id=ADMIN, roles=[], guild_permissions=discord.Permissions.all())

    async def fetch(guild, user_id):
        return member if user_id == ADMIN else None
    monkeypatch.setattr(cog_module, "get_or_fetch_member", fetch)
    done = await cog.handle_backend_task("backup_create", SOURCE, {
        "actor_id": str(ADMIN), "elements": ["roles"], "name": "Web", "request_id": "r"})
    assert done["ok"] and done["data"]["code"]
    assert (await cog.handle_backend_task("backup_create", SOURCE, {"actor_id": "5"}))[
        "error"] == "actor_not_found"
    assert (await cog.handle_backend_task("backup_create", 9, {}))["error"] == "guild_not_found"
    assert set(cog_module.TASKS.values()) <= {f"backups.{a}" for a in ACTIONS}


# ── what people see ──────────────────────────────────────────────────────────


def text_of(view):
    return json.dumps(view.to_components(), ensure_ascii=False)


@pytest.mark.parametrize("locale", LOCALES)
async def test_every_card_is_translated_and_fits(locale):
    bot = FakeBot()
    source_server(bot)
    big = [role(1000 + i, f"Role {i} " + "x" * 80) for i in range(200)]
    backup = snap_of(roles=big, channels=[channel(3000 + i, "c" * 90 + str(i)) for i in range(300)])
    live = snap_of(2, [role(9, "High", 60)], [channel(8, "old")])
    found = service_module.Source("b." + str(uuid.uuid4()), "manual", "n" * 60, "Server",
                                  list(ELEMENTS), snapshot.counts(backup), backup,
                                  datetime.now(timezone.utc), OWNER, 2, "A" * 16, 5_000_000)
    for replace in (False, True):
        result = planner.compute(backup, live, facts(2, bot_admin=False, bot_permissions=VIEW,
                                                     hidden_channels=1), ELEMENTS, replace=replace)
        prepared = service_module.Prepared(found, list(ELEMENTS), replace, result, live, facts(2))
        cards = [views.build_plan(prepared, locale)]
        modal = views.ConfirmModal(bot, prepared, "Server", locale)
        assert len(views.recap(result, locale)) <= 3900
        assert "[commands." not in json.dumps(modal.to_dict(), ensure_ascii=False)
        steps = service_module.steps_of(result)
        for step in steps:
            step.state = "failed"
            step.failed = [[ROLES, "x" * 100, "forbidden"]] * 9
        cards += [views._view(views._box(views.checklist(steps, locale))),
                  views.build_delete(found, locale), views.build_template(None, locale),
                  views.build_template({"code": "abc", "is_dirty": True}, locale)]
        cards.append(views.build_card(found, locale, guild_id=2, owner=False, link={"code": "abc"},
                                      created={"hidden": 2, "pictures": 1}))
        for card in cards:
            raw = text_of(card)
            assert "[commands." not in raw and "[actions." not in raw
            assert card.content_length() <= 4000, card.content_length()
    for modal in (views.CreateModal(bot, locale), views.TemplateModal(bot, locale),
                   views.CodeModal(bot, locale),
                   views.OptionsModal(bot, found.ref, list(ELEMENTS), [ROLES], True, locale)):
        assert "[commands." not in json.dumps(modal.to_dict(), ensure_ascii=False)


async def test_the_home_screen_opens_each_backup():
    bot = FakeBot()
    guild = source_server(bot)
    await bot.backups.create(guild, OWNER, "Mine", [ROLES])
    rows = await bot.db.backups.list(SOURCE)
    raw = text_of(views.build_home(rows, 3, "en-US"))
    assert "Mine" in raw and f"b.{rows[0]['id']}" in raw and rows[0]["code"] not in raw
    assert "[commands." not in raw + text_of(views.build_home([], 3, "en-US"))
    assert '"disabled": true' in text_of(views.build_home(rows, 1, "en-US")), "limit reached"


class Click:
    """An interaction on the one private message ``/backup`` lives in."""

    def __init__(self, bot, guild, user_id):
        self.client, self.guild, self.guild_id = bot, guild, guild.id
        self.user = types.SimpleNamespace(id=user_id, roles=[],
                                          guild_permissions=discord.Permissions.all())
        self.permissions = discord.Permissions.all()
        self.locale, self.channel, self.message = discord.Locale.american_english, None, None
        self.modal, self.shown, self.told, self.history = None, "", [], []

        async def defer(**kw):
            pass

        async def send_modal(modal):
            self.modal = modal

        async def send(view, **kw):
            self.told.append(text_of(view))
        self.response = types.SimpleNamespace(defer=defer, send_modal=send_modal,
                                              is_done=lambda: True)
        self.followup = types.SimpleNamespace(send=send)

    async def edit_original_response(self, *, view, **kw):
        self.shown = text_of(view)
        self.history.append(self.shown)

    async def press(self, action):
        """The button of the current message whose custom_id starts so, rebuilt as after a restart."""
        import re
        custom_id = re.search(rf'"(moddy:backup:{action}[^"]*)"', self.shown)
        assert custom_id, f"no {action} in {self.shown}"
        for item in (views.NavButton, views.BackupButton, views.OptionsButton, views.ApplyButton,
                     views.StopButton, views.RetryButton, views.TemplateButton):
            match = item.__discord_ui_compiled_template__.fullmatch(custom_id[1])
            if match:
                await (await item.from_custom_id(self, None, match)).callback(self)
                return
        raise AssertionError(custom_id[1])

    async def submit(self, **values):
        for name, value in values.items():
            setattr(self.modal, name, types.SimpleNamespace(value=value, values=value))
        await self.modal.on_submit(self)
        await asyncio.gather(*self.client.tasks)


async def test_the_whole_path_by_clicking(monkeypatch):
    async def no_upload(bot):
        pass
    monkeypatch.setattr(views.step_icons, "load", no_upload)
    monkeypatch.setattr(service_module, "PROGRESS_EVERY", 0)
    bot = FakeBot()
    here = Click(bot, source_server(bot), ADMIN)
    here.shown = text_of(await views.home(here, "en-US"))
    await here.press("nav:create")
    await here.submit(name="Mine", elements=list(ELEMENTS))
    row = next(iter(bot.db.backups.rows.values()))
    assert code.pretty(row["code"]) in here.shown and "discord.new/35dYK48AVgeW" in here.shown
    await here.press("use")
    assert "Only the server owner" in here.shown and "backup:apply" not in here.shown

    # The code, on another server: straight to what will change.
    bot.http.add(TARGET, "Target", channels=[{"id": "701", "type": 0, "name": "old", "position": 0}])
    there = Click(bot, bot.guild(TARGET), OWNER)
    there.shown = text_of(await views.home(there, "en-US"))
    await there.press("nav:code")
    await there.submit(code="nope")
    assert there.told and "nav:code" in there.shown, "the screen stays"
    await there.press("nav:code")
    await there.submit(code=code.pretty(row["code"]))
    assert "Nothing will be deleted" in there.shown
    await there.press("options")
    await there.submit(elements=[ROLES, CHANNELS, PERMISSIONS], rest="delete")
    assert "**Delete** 1 channel" in there.shown and "Moddy modules" not in there.shown
    await there.press("apply")
    before = copy.deepcopy(bot.http.guilds[TARGET])
    await there.submit(name="wrong")
    assert bot.http.guilds[TARGET] == before and "backup:apply" in there.shown
    await there.press("apply")
    there.history.clear()
    await there.submit(name="Target")
    assert "Backup of the current server" in there.history[0] and "accent" in there.history[-1]
    assert "Backup applied" in there.shown and "Deletion of the rest" in there.shown
    assert "old" not in [c["name"] for c in bot.http.guilds[TARGET]["channels"]]

    # And back, with what was added since removed.
    await there.press("undo")
    await there.press("apply")
    await there.submit(name="Target")
    assert [c["name"] for c in bot.http.guilds[TARGET]["channels"]] == ["old"]


async def test_trying_again_keeps_the_same_choices(monkeypatch):
    bot = FakeBot()
    source_server(bot)
    bot.http.add(TARGET, "Target")
    row, _ = await bot.backups.create(bot.guild(SOURCE), OWNER, "", list(ELEMENTS))
    bot.http.refuse["create_role", "Staff"] = http_error(discord.Forbidden, 403)
    shown = []

    async def progress(restorer):
        shown.append((text_of(views.build_progress(restorer)), [s.state for s in restorer.steps]))
    await restore(bot, bot.guild(TARGET), row["code"], [ROLES], progress=progress)
    card, states = shown[-1]
    assert states == ["done", "failed"] and "`Staff`" in card and "1/2" in card
    click = Click(bot, bot.get_guild(TARGET), OWNER)
    click.shown = card
    await click.press("retry")
    assert "**Create** 1 role" in click.shown and "channel" not in click.shown


async def _stoppable(monkeypatch, blocked):
    """A run held inside its second role creation, and the owner's click on its message."""
    bot = FakeBot()
    source_server(bot)
    bot.http.add(TARGET, "Target")
    row, _ = await bot.backups.create(bot.guild(SOURCE), OWNER, "", list(ELEMENTS))
    guild, service = bot.guild(TARGET), bot.backups
    create, reached, calls = bot.http.create_role, asyncio.Event(), []

    async def held(*args, **kw):
        calls.append(kw["name"])
        if len(calls) == 2:
            reached.set()
            await blocked.wait()
        return await create(*args, **kw)
    monkeypatch.setattr(bot.http, "create_role", held)
    source = await service.find(row["code"])
    prepared = await service.prepare(guild, source, list(ELEMENTS), False)
    click = Click(bot, guild, OWNER)

    async def progress(restorer):
        click.shown = text_of(views.build_progress(restorer))
    job = await service.start(guild, OWNER_ACTOR, source, list(ELEMENTS), False, confirm_name="Target",
                              digest=prepared.plan.digest, locale="en-US", progress=progress)
    await asyncio.wait_for(reached.wait(), 5)
    return bot, guild, job, click


async def test_stop_then_resume(monkeypatch):
    async def no_upload(bot):
        pass
    monkeypatch.setattr(views.step_icons, "load", no_upload)
    blocked = asyncio.Event()
    bot, guild, job, click = await _stoppable(monkeypatch, blocked)
    message = click.shown
    stranger = Click(bot, guild, ADMIN)
    stranger.shown = message
    await stranger.press("stop")
    assert "Only the server owner" in stranger.told[0] and not bot.backups.running[job["id"]].stopping

    await click.press("stop")
    assert "Stopping" in click.shown and '"disabled": true' in click.shown
    blocked.set()
    await asyncio.gather(*bot.tasks)
    done = bot.db.backups.jobs[job["id"]]
    assert done["status"] == "stopped" and not done["report"]["failed"] and not bot.backups.running
    live = bot.http.guilds[TARGET]
    assert {"Member", "Staff"} <= {r["name"] for r in live["roles"]}, "the action in progress ended"
    assert "secret" not in str(live["channels"]) and not live["channels"], "nothing after it"
    assert "What was already done stays" in click.shown and "backup:undo" in click.shown
    assert bot.sent, "the owner is told by DM too"

    late = Click(bot, guild, OWNER)
    late.shown = message
    await late.press("stop")
    assert "already over" in late.told[0]
    await click.press("retry")
    await click.press("apply")
    await click.submit(name="Target")
    assert "Backup applied" in click.shown and bot.http.guilds[TARGET]["channels"]


async def test_stop_does_not_wait_for_a_rate_limit(monkeypatch):
    monkeypatch.setattr(service_module, "STOP_GRACE", 0.01)
    bot, guild, job, click = await _stoppable(monkeypatch, asyncio.Event())
    await click.press("stop")
    await asyncio.wait_for(asyncio.gather(*bot.tasks), 5)
    assert bot.db.backups.jobs[job["id"]]["status"] == "stopped"


async def test_stop_before_any_change(monkeypatch):
    bot = FakeBot()
    source_server(bot)
    bot.http.add(TARGET, "Target")
    row, _ = await bot.backups.create(bot.guild(SOURCE), OWNER, "", list(ELEMENTS))
    before, shown = copy.deepcopy(bot.http.guilds[TARGET]), []

    async def progress(restorer):
        restorer._stop.set()
        shown.append(text_of(views.build_progress(restorer)))
    job = await restore(bot, bot.guild(TARGET), row["code"], progress=progress)
    assert job["status"] == "stopped" and bot.http.guilds[TARGET] == before
    assert "The server was not changed" in shown[-1] and "backup:undo" not in shown[-1]
    assert "The server was not changed" in bot.sent[-1]["content"].body


async def test_an_applied_backup_is_logged():
    from core.serverlogs.listeners import server_backups as listener
    lines = {}
    entry = types.SimpleNamespace(
        locale="en-US", line=lines.__setitem__, block=lines.__setitem__, actor=lambda actor: None)

    async def open_(guild, event, *, actor):
        return entry

    async def submit(guild, entry):
        lines["sent"] = True
    await listener.write(types.SimpleNamespace(open=open_, submit=submit), None, "backup_restore", None, {
        "backup": "Mine", "status": "partial", "report": {
            "done": {ROLES: {"create": 2}}, "failed": [[ROLES, "Staff", "forbidden"]]}})
    assert lines["sent"] and lines["backup_applied"] == "2 roles" and "Staff" in lines["backup_refused"]


async def test_step_icons_are_uploaded_once(monkeypatch):
    from utils import step_icons
    monkeypatch.setattr(step_icons, "_markup", dict(step_icons.FALLBACK))
    assert step_icons.step_line("done", "x").startswith(step_icons.FALLBACK["done"])
    made = []

    async def fetch():
        return []

    async def create(*, name, image):
        made.append(name)
        assert image[:3] == (b"GIF" if name == "step_loading" else b"\x89PN")
        return discord.PartialEmoji(name=name, id=len(made), animated=name == "step_loading")
    bot = types.SimpleNamespace(fetch_application_emojis=fetch, create_application_emoji=create)
    await step_icons.load(bot)
    await step_icons.load(bot)
    assert sorted(made) == sorted(step_icons.NAMES.values())
    assert step_icons.step_line("active", "x").startswith("<a:step_loading:")


def _flat(node, prefix=""):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _flat(value, f"{prefix}{key}.")
    else:
        yield prefix[:-1], node


def test_same_keys_and_placeholders_in_every_language():
    import re
    files = {loc: json.loads((ROOT / f"locales/{loc}.json").read_text(encoding="utf-8")) for loc in LOCALES}
    shapes = {loc: {k: sorted(re.findall(r"{(\w+)}", v)) for k, v in
                    _flat(d["commands"]["backup"])} for loc, d in files.items()}
    assert all(shape == shapes["fr"] for shape in shapes.values())
    texts = shapes["fr"]
    used = {f"skipped.{r}" for r in ("role_above", "community_channel", "channel_missing", "feature",
                                     "no_room")}
    used |= {f"settings.{k}" for k in (*snapshot.GUILD_FIELDS, *snapshot.GUILD_CHANNELS,
                                       *snapshot.GUILD_IMAGES)}
    used |= {f"failures.{r}" for r in ("forbidden", "not_found", "limit", "rejected", "internal",
                                       "picture", "emoji_roles", "module", "rate_limited", "left",
                                       "safety")}
    source = (ROOT / "core/serverbackup/plan.py").read_text()
    used |= {f"warnings.{w}" for w in re.findall(r'plan\.warn\("(\w+)"\)', source)}
    assert used <= set(texts), used - set(texts)
    reasons = files["en-US"]["actions"]["reasons"]
    raised = re.findall(r'BackupError\("((?:backup|template)_\w+)"',
                        (ROOT / "services/server_backup_service.py").read_text())
    assert set(raised) <= set(reasons)
