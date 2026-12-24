"""Mass actions: lists, plans, rights, pace, stop, restart, messages, i18n."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from actions import guard, registry, runner
from core.massactions import core
from core.massactions.core import Pacer, in_target, parse_members
from services import mass_action_service as svc
from services.mass_actions import static_refusal
from services.mass_action_service import Job, MassActionRunner, Plan, PlanStore, build_plan
from tests.actions.fakes import (
    ALICE, BOB, BOT, GUILD, OWNER, Guild as BaseGuild, Member as BaseMember, Perms, context, make_bot,
)
from utils import mass_action_views as views

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
ROLE_ID = 777


class Role:
    def __init__(self, role_id, position=1, *, managed=False, default=False, perms=()):
        self.id, self.position, self.managed, self._default = role_id, position, managed, default
        self.permissions = Perms(*perms)

    def is_default(self):
        return self._default

    def __ge__(self, other):
        return self.position >= other.position


class Member(BaseMember):
    def __init__(self, member_id, *, bot=False, roles=(), **kwargs):
        super().__init__(member_id, **kwargs)
        self.bot, self.roles = bot, list(roles)
        self.top_role = Role(member_id, kwargs.get("position", 1))


class Guild(BaseGuild):
    def __init__(self, *members, me=None, roles=(), banned=()):
        super().__init__(*members, me=me or Member(
            BOT, bot=True, position=50, perms=("manage_roles", "ban_members", "kick_members")),
            roles=roles)
        self.chunked, self.unavailable = True, False
        self.banned = list(banned)
        self.calls = []
        self.errors = {}        # member id -> exceptions raised one by one
        self.kick = self._call("kick")
        self.ban = self._call("ban")
        self.unban = self._call("unban")

    def _call(self, name):
        async def call(user, **kwargs):
            self.hit(name, user.id)
        return call

    def hit(self, name, member_id):
        self.calls.append((name, member_id))
        errors = self.errors.get(member_id)
        if errors:
            raise errors.pop(0)

    async def query_members(self, *, user_ids, **_):
        return [self.members[i] for i in user_ids if i in self.members]

    async def _bans(self):
        for user_id in self.banned:
            yield SimpleNamespace(user=SimpleNamespace(id=user_id))

    def bans(self, limit):
        return self._bans()


def http_error(cls=discord.HTTPException, status=400, code=0):
    return cls(SimpleNamespace(status=status, reason="x"), {"code": code, "message": "x"})


class DB:
    """In-memory ``mass_actions`` table, one row per server, with the lease."""

    def __init__(self):
        self.rows, self.next_id, self.saves = {}, 1, 0
        self.down = False

    async def create_mass_action(self, *, guild_id, targets, runner, **data):
        if any(r["guild_id"] == guild_id for r in self.rows.values()):
            return None
        row = {"id": self.next_id, "guild_id": guild_id, "status": "starting", "position": 0,
               "done": 0, "skipped": 0, "failed": 0, "failed_ids": [], "cancelled_by": None,
               "channel_id": None, "message_id": None, "total": len(targets),
               "created_at": datetime.now(timezone.utc), **data}
        self.next_id += 1
        self.rows[row["id"]] = row
        self.meta = {"targets": list(targets), "runner": runner, "stale": False}
        return dict(row)

    async def start_mass_action(self, action_id, channel_id, message_id):
        self.rows[action_id].update(status="running", channel_id=channel_id, message_id=message_id)

    async def get_mass_action(self, *, action_id=None, guild_id=None):
        for row in self.rows.values():
            if action_id in (None, row["id"]) and guild_id in (None, row["guild_id"]):
                return dict(row)
        return None

    async def get_mass_action_targets(self, action_id):
        return self.meta["targets"]

    async def save_mass_action(self, action_id, runner, **progress):
        if self.down:
            raise ConnectionError("db down")
        self.saves += 1
        row = self.rows.get(action_id)
        if row is None or self.meta["runner"] != runner:
            return None
        row.update(progress, failed_ids=list(progress["failed_ids"]))
        return {"cancelled_by": row["cancelled_by"]}

    async def cancel_mass_action(self, action_id, user_id):
        row = self.rows.get(action_id)
        if row is None:
            return None
        row["cancelled_by"] = row["cancelled_by"] or user_id
        return dict(row)

    async def delete_mass_action(self, action_id, runner=None):
        return self.rows.pop(action_id, None) is not None

    async def delete_guild_mass_action(self, guild_id):
        self.rows = {k: r for k, r in self.rows.items() if r["guild_id"] != guild_id}

    async def release_mass_action(self, action_id, runner):
        self.meta["stale"] = True

    async def claim_mass_actions(self, runner, exclude=()):
        if not self.meta["stale"]:
            return []
        self.meta.update(stale=False, runner=runner)
        return [dict(r) for r in self.rows.values() if r["id"] not in exclude]


class World:
    """A bot, a server, and what was sent."""

    def __init__(self, monkeypatch, guild, *, perms=("manage_roles", "ban_members", "kick_members")):
        monkeypatch.setattr(svc, "RETRY_DELAYS", (0, 0))
        monkeypatch.setattr("utils.guild_language.guild_locale", AsyncMock(return_value="en-US"))
        self.guild = guild
        bot = self.bot = make_bot()
        self.db = bot.db.mass = DB()
        for name in dir(DB):
            if name.endswith("mass_action") or "mass_action" in name:
                setattr(bot.db, name, getattr(self.db, name))
        self.edits, self.sent = [], []

        async def edit(**kwargs):
            self.edits.append(kwargs["view"])

        async def send(**kwargs):
            self.sent.append(kwargs)
        message = SimpleNamespace(edit=edit, to_reference=lambda **_: None)
        bot.get_partial_messageable = lambda *a, **k: SimpleNamespace(
            get_partial_message=lambda _id: message, send=send)
        bot.get_guild = lambda _id: self.guild
        bot.cases = SimpleNamespace(record_sanction=AsyncMock(), revoke_sanction=AsyncMock())

        async def role_call(guild_id, member_id, role_id, reason=None):
            self.guild.hit("role", member_id)
        bot.http = SimpleNamespace(add_role=role_call, remove_role=role_call)
        self.runner = bot.mass_actions = MassActionRunner(bot)
        self.runner.pacer = SimpleNamespace(wait=AsyncMock())

    async def start(self, kind, ids, **data):
        plan = Plan(kind=kind, guild_id=GUILD, actor_id=ALICE, role_id=ROLE_ID, **data)
        plan.ids.extend(ids)
        job = await self.runner.reserve(plan)
        await self.runner.launch(job, SimpleNamespace(id=2, channel=SimpleNamespace(id=1)))
        return job

    async def run(self, kind, ids, **data):
        job = await self.start(kind, ids, **data)
        await job.task
        return job


def text_of(view):
    return json.dumps(view.to_components(), ensure_ascii=False)


@pytest.fixture
def guild():
    return Guild(Member(ALICE, position=10), Member(BOB), roles=[Role(ROLE_ID, 5)])


# -- pure rules --------------------------------------------------------------- #

def test_a_pasted_list_is_read_whatever_its_shape():
    a, b, c = 10**17, 10**17 + 1, 10**17 + 2
    ids, bad = parse_members(f"<@{a}><@!{b}>, {c}\n{a}; bob <@&{c}> 12")
    assert ids == [a, b, c]
    assert bad == ["bob", f"<@&{c}>", "12"]
    assert parse_members(None) == ([], [])


@pytest.mark.parametrize("target,expected", [
    (core.EVERYONE, {1, 2, 3}), (core.HUMANS, {1, 2}), (core.BOTS, {3}),
    (core.WITH_ROLE, {2}), (core.WITHOUT_ROLE, {1, 3}), (core.LIST, set())])
def test_targets(target, expected):
    members = [Member(1), Member(2, roles=[Role(9)]), Member(3, bot=True)]
    assert {m.id for m in members if in_target(m, target, 9)} == expected


async def test_the_pacer_spaces_every_request():
    now, slept = [0.0], []

    async def sleep(seconds):
        slept.append(round(seconds, 3))
    pacer = Pacer(10, clock=lambda: now[0], sleep=sleep)
    for _ in range(4):
        await pacer.wait()
    assert slept == [0.1, 0.2, 0.3]
    now[0] = 100.0
    await pacer.wait()
    assert len(slept) == 3


# -- plan --------------------------------------------------------------------- #

async def test_whole_server_leaves_out_who_already_has_the_role(guild, monkeypatch):
    role = guild.roles[ROLE_ID]
    guild.members[30] = Member(30, roles=[role])
    monkeypatch.setattr("utils.members.fetch_all_members",
                        AsyncMock(return_value=list(guild.members.values())))
    actor = guild.members[ALICE]
    plan = await build_plan(guild, actor, "add_role", target=core.EVERYONE, role=role)
    assert set(plan.ids) == {ALICE, BOB}
    assert plan.counts.unchanged == 1 and plan.counts.protected == 1      # Moddy itself
    plan = await build_plan(guild, actor, "remove_role", target=core.EVERYONE, role=role)
    assert list(plan.ids) == [30]


async def test_an_incomplete_member_list_is_refused(guild, monkeypatch):
    monkeypatch.setattr("utils.members.fetch_all_members", AsyncMock(return_value=None))
    with pytest.raises(svc.PlanError, match="mass_members_unavailable"):
        await build_plan(guild, guild.members[ALICE], "add_role", target=core.EVERYONE,
                         role=guild.roles[ROLE_ID])


async def test_a_huge_server_is_streamed(guild):
    guild.chunked, guild.member_count = False, svc.STREAM_ABOVE + 1

    async def pages(limit):
        for i in range(2500):
            yield Member(10_000 + i)
    guild.fetch_members = pages
    seen = AsyncMock()
    plan = await build_plan(guild, guild.members[ALICE], "add_role", target=core.EVERYONE,
                            role=guild.roles[ROLE_ID], on_progress=seen)
    assert len(plan.ids) == 2500 and seen.await_count == 2


async def test_ban_list_protects_ranks_and_reaches_outsiders():
    high, low, outside = 10**17, 10**17 + 1, 10**17 + 2
    guild = Guild(Member(ALICE, position=10), Member(high, position=10), Member(low))
    pasted = f"{high} {low} {outside} oops"
    plan = await build_plan(guild, guild.members[ALICE], "ban", target=core.LIST, members=pasted)
    assert list(plan.ids) == [low, outside]
    assert (plan.counts.protected, plan.counts.outside, plan.counts.unreadable) == (1, 1, ["oops"])
    plan = await build_plan(guild, guild.members[ALICE], "kick", target=core.LIST, members=pasted)
    assert list(plan.ids) == [low] and plan.counts.unknown == 1


def test_only_the_last_plan_of_a_moderator_counts(monkeypatch):
    store = PlanStore()
    first = store.add(Plan("ban", GUILD, ALICE))
    second = store.add(Plan("ban", GUILD, ALICE))
    assert store.get(first) is None and store.get(second)
    store.get(second).created -= svc.PLAN_TTL_S
    assert store.get(second) is None


# -- actions ------------------------------------------------------------------ #

@pytest.mark.parametrize("kind", core.KINDS)
def test_permission_matrix(kind):
    perm = core.PERMISSION[kind]
    spec = registry.get(f"mass.{kind}")

    def refusal(member_perms, bot_perms, surface="slash"):
        member = Member(ALICE, perms=member_perms)
        guild = Guild(member, me=Member(BOT, position=50, perms=bot_perms))
        return guard.check_static(spec, context(make_bot(), guild, member, surface=surface))
    assert refusal((perm,), (perm,)) is None
    assert refusal((), (perm,)).reason_code == "member_perms"
    assert refusal((perm,), ()).reason_code == "bot_perms"
    assert refusal((perm,), (perm,), "shade").reason_code == "surface"


@pytest.mark.parametrize("params,code", [
    ({"kind": "ban", "target": core.EVERYONE}, "mass_list_only"),
    ({"kind": "kick"}, "mass_list_only"),
    ({"kind": "add_role", "role_id": ROLE_ID}, "mass_list_empty"),
    ({"kind": "add_role", "role_id": ROLE_ID, "target": core.LIST}, "mass_list_empty"),
    ({"kind": "add_role", "role_id": ROLE_ID, "target": core.LIST, "members": "bob"},
     "mass_list_empty"),
    ({"kind": "add_role", "role_id": ROLE_ID, "target": core.EVERYONE, "members": "1"},
     "mass_list_unused"),
    ({"kind": "add_role", "role_id": ROLE_ID, "target": core.WITH_ROLE}, "mass_filter_needed"),
    ({"kind": "add_role", "role_id": ROLE_ID, "target": core.BOTS, "filter_role_id": 3},
     "mass_filter_unused"),
    ({"kind": "add_role", "role_id": 1, "target": core.BOTS}, "mass_role_unknown"),
    ({"kind": "add_role", "role_id": 50, "target": core.BOTS}, "mass_role_above_bot"),
    ({"kind": "add_role", "role_id": 2, "target": core.BOTS}, "mass_role_managed"),
])
async def test_a_preview_refuses_what_is_unclear(monkeypatch, params, code):
    perms = ("manage_roles", "ban_members", "kick_members")
    alice = Member(ALICE, position=10, perms=perms)
    guild = Guild(alice, roles=[Role(ROLE_ID, 5), Role(50, 50), Role(2, 1, managed=True)])
    guild.owner_id = ALICE
    world = World(monkeypatch, guild)
    result = await runner.run("mass.preview", context(world.bot, guild, alice, surface="slash"), params)
    assert (result.status, result.reason_code) == ("refused", code)


OWNER_KINDS = ("unban_all", "ban", "kick")


async def _refusals(world, ctx, kind, role_id):
    preview = await runner.run("mass.preview", ctx, {
        "kind": kind, "target": core.LIST, "members": "101", "role_id": role_id})
    token = world.runner.plans.add(Plan(kind, GUILD, ctx.actor.id, role_id=role_id))
    start = await runner.run(f"mass.{kind}", ctx, {"plan": token})
    job = await world.runner.reserve(Plan(kind, GUILD, OWNER, role_id=role_id,
                                          ids=svc.array("q", [1])))
    stop = await runner.run("mass.stop", ctx, {"mass_action": job.id})
    await world.db.delete_mass_action(job.id)
    return [result.reason_code for result in (preview, start, stop)]


async def test_what_only_the_server_owner_may_do(monkeypatch):
    """Every permission, Administrator included, is not enough."""
    perms = ("administrator", "manage_roles", "ban_members", "kick_members")
    alice = Member(ALICE, position=40, perms=perms)
    staff_role = Role(6, 6, perms=("ban_members",))
    guild = Guild(alice, Member(OWNER), roles=[Role(ROLE_ID, 5), staff_role], banned=[101])
    world = World(monkeypatch, guild)
    ctx = context(world.bot, guild, alice, surface="slash")
    for kind in OWNER_KINDS:
        assert static_refusal(kind, ctx).reason_code == "mass_owner_only"
        assert await _refusals(world, ctx, kind, None) == ["mass_owner_only"] * 3
    assert static_refusal("add_role", ctx, staff_role).reason_code == "mass_role_sensitive"
    assert await _refusals(world, ctx, "add_role", 6) == ["mass_role_sensitive"] * 3
    assert static_refusal("remove_role", ctx, staff_role) is None
    assert not guild.calls
    guild.owner_id = ALICE
    assert static_refusal("add_role", ctx, staff_role) is None
    assert all(static_refusal(kind, ctx) is None for kind in OWNER_KINDS)


@pytest.mark.parametrize("kind", core.ROLE_KINDS)
async def test_manage_roles_is_enough_for_an_ordinary_role(monkeypatch, kind):
    has = [ROLE_ID] if kind == "remove_role" else []
    role = Role(ROLE_ID, 5)
    bob = Member(BOB, roles=[role] if has else ())
    alice = Member(ALICE, position=10, perms=("manage_roles",))
    guild = Guild(alice, bob, roles=[role])
    world = World(monkeypatch, guild)
    ctx = context(world.bot, guild, alice, surface="slash")
    params = {"kind": kind, "target": core.LIST, "member_ids": [BOB], "role_id": ROLE_ID}
    result = await runner.run("mass.preview", ctx, params)
    assert result.ok and list(result.native.ids) == [BOB]
    alice.guild_permissions = Perms()
    assert (await runner.run("mass.preview", ctx, params)).reason_code == "member_perms"
    assert await _refusals(world, ctx, kind, ROLE_ID) == ["member_perms"] * 3


async def test_preview_then_start_then_busy(monkeypatch):
    alice = Member(ALICE, position=10, perms=("ban_members",))
    guild = Guild(alice, banned=[101, 102])
    guild.owner_id = ALICE
    world = World(monkeypatch, guild)
    ctx = context(world.bot, guild, alice, surface="slash")
    plan = (await runner.run("mass.preview", ctx, {"kind": "unban_all"})).native
    assert list(plan.ids) == [101, 102]

    # Another kind, or a server that changed hands since the preview: refused.
    guild.owner_id = BOB
    refused = await runner.run("mass.unban_all", ctx, {"plan": plan.token})
    assert refused.reason_code == "mass_owner_only"
    bob = Member(BOB, position=10, perms=("ban_members",))
    other = await runner.run("mass.unban_all", context(world.bot, guild, bob, surface="slash"),
                             {"plan": plan.token})
    assert other.reason_code == "mass_expired"
    guild.owner_id = ALICE
    assert (await runner.run("mass.ban", ctx, {"plan": plan.token})).reason_code == "mass_expired"

    # No message, no Stop button: nothing starts, and the server is free again.
    failed = await runner.run("mass.unban_all", ctx, {"plan": plan.token})
    assert (failed.status, failed.reason_code) == ("failed", "mass_no_message")
    assert not world.db.rows and not guild.calls

    ctx.extras["post"] = AsyncMock(return_value=SimpleNamespace(
        id=2, channel=SimpleNamespace(id=1)))
    started = await runner.run("mass.unban_all", ctx, {"plan": plan.token})
    assert started.ok and started.done["members"] == 2
    assert (await runner.run("mass.preview", ctx, {"kind": "unban_all"})).reason_code == "mass_busy"
    await started.native.task
    assert guild.calls == [("unban", 101), ("unban", 102)]
    assert not world.db.rows


async def test_the_new_owner_can_stop_a_ban(monkeypatch, guild):
    world = World(monkeypatch, guild)
    job = await world.runner.reserve(Plan("ban", GUILD, ALICE, ids=svc.array("q", [1, 2])))
    bob = Member(BOB, perms=("administrator", "ban_members"))
    ctx = context(world.bot, guild, bob, surface="button")
    params = {"mass_action": job.id}
    assert (await runner.run("mass.stop", ctx, params)).reason_code == "mass_owner_only"
    guild.owner_id = BOB        # the server changed hands: the new owner can stop it
    assert (await runner.run("mass.stop", ctx, params)).native.cancelled_by == BOB
    assert (await runner.run("mass.stop", ctx, {"mass_action": 99})).reason_code == "mass_gone"


# -- the work ----------------------------------------------------------------- #

async def test_a_failure_costs_one_member(monkeypatch, guild):
    guild.errors = {2: [http_error(code=50013, status=400)],
                    3: [http_error(discord.NotFound, 404, 10007)],
                    4: [http_error(discord.Forbidden, 403, 50013)]}
    world = World(monkeypatch, guild)
    job = await world.run("add_role", [1, 2, 3, 4, 5])
    assert (job.done, job.failed, job.skipped, job.failed_ids) == (2, 2, 1, [2, 4])
    assert not world.db.rows
    assert "Done, with failures" in text_of(world.edits[-1])


async def test_rate_limit_and_outage_are_waited_out(monkeypatch, guild):
    guild.errors = {1: [http_error(status=429), http_error(discord.DiscordServerError, 503)]}
    world = World(monkeypatch, guild)
    job = await world.run("add_role", [1, 2])
    assert (job.done, job.failed) == (2, 0)
    assert guild.calls.count(("role", 1)) == 3


async def test_a_long_outage_suspends_and_loses_nobody(monkeypatch, guild):
    down = {i: [http_error(discord.DiscordServerError, 503)] * 3 for i in (2, 3, 4)}
    guild.errors = down
    world = World(monkeypatch, guild)
    job = await world.run("add_role", [1, 2, 3, 4, 5])
    assert (job.position, job.done, job.failed, job.failed_ids) == (1, 1, 0, [])
    row = world.db.rows[job.id]
    assert row["position"] == 1 and job.id not in world.runner.jobs
    world.db.meta["stale"] = True
    await world.runner.resume_stale()
    job = world.runner.jobs[job.id]
    await job.task
    assert (job.done, job.failed) == (5, 0) and not world.db.rows


async def test_losing_the_rights_stops_everything(monkeypatch, guild):
    guild.errors = {i: [http_error(discord.Forbidden, 403)] for i in range(100)}
    world = World(monkeypatch, guild)
    job = await world.run("add_role", range(100))
    assert job.stop_code == "forbidden" and len(guild.calls) == svc.FORBIDDEN_STREAK


@pytest.mark.parametrize("change,code", [
    (lambda g: g.roles.clear(), "role_gone"),
    (lambda g: setattr(g.roles[ROLE_ID], "position", 60), "forbidden"),
    (lambda g: setattr(g.me, "guild_permissions", Perms()), "forbidden")])
async def test_what_the_cache_knows_costs_no_request(monkeypatch, guild, change, code):
    world = World(monkeypatch, guild)
    change(guild)
    job = await world.run("add_role", [1, 2])
    assert job.stop_code == code and not guild.calls


async def test_an_unavailable_server_is_not_a_loss_of_rights(monkeypatch, guild):
    world = World(monkeypatch, guild)
    guild.unavailable = True
    job = await world.run("add_role", [1])
    assert job.stop_code is None and world.db.rows


async def test_the_ban_limit_stops(monkeypatch, guild):
    guild.errors = {2: [http_error(code=30035)]}
    world = World(monkeypatch, guild)
    job = await world.run("ban", [1, 2, 3])
    assert job.stop_code == "ban_limit" and job.position == 1


async def test_stop_between_two_members(monkeypatch, guild):
    world = World(monkeypatch, guild)
    original = guild.hit

    def hit(name, member_id):
        original(name, member_id)
        if member_id == 3:
            world.runner.jobs[1].cancelled_by = BOB
    guild.hit = hit
    job = await world.run("add_role", range(1, 10))
    assert (job.position, job.done) == (3, 3)
    last = text_of(world.edits[-1])
    assert "Stopped" in last and f"<@{BOB}>" in last and "moddy:mass:stop" not in last


async def test_a_stop_during_a_wait_is_immediate_and_not_a_failure(monkeypatch, guild):
    guild.errors = {1: [http_error(status=429)]}
    world = World(monkeypatch, guild)
    monkeypatch.setattr(svc, "RETRY_DELAYS", (3600,))
    job = await world.start("add_role", [1, 2])
    while not guild.calls:
        await asyncio.sleep(0)
    await world.runner.cancel(job.id, ALICE)
    await asyncio.wait_for(job.task, 2)
    assert job.failed == 0 and job.cancelled_by == ALICE


async def test_a_restart_continues_with_the_confirmed_targets(monkeypatch, guild):
    world = World(monkeypatch, guild)
    gate, original = asyncio.Event(), world.bot.http.add_role

    async def slow(guild_id, member_id, role_id, reason=None):
        if member_id == 3:
            await gate.wait()
        await original(guild_id, member_id, role_id)
    world.bot.http.add_role = slow
    job = await world.start("add_role", [1, 2, 3, 4])
    while len(guild.calls) < 2:
        await asyncio.sleep(0)
    await world.runner.close()
    assert world.db.rows[job.id]["position"] == 2 and not world.runner.jobs

    gate.set()
    second = MassActionRunner(world.bot)
    second.pacer = world.runner.pacer
    assert await second.resume_stale() == 1
    job = next(iter(second.jobs.values()))
    await job.task
    assert [i for _, i in guild.calls] == [1, 2, 3, 4]
    assert job.done == 4 and not world.db.rows


async def test_a_lost_lease_stops_the_old_process(monkeypatch, guild):
    monkeypatch.setattr(svc, "TICK_S", 0.01)
    world = World(monkeypatch, guild)

    async def endless(*_, **__):
        await asyncio.sleep(3600)
    world.bot.http.add_role = endless
    job = await world.start("add_role", [1])
    world.db.meta["runner"] = "another process"
    await asyncio.wait_for(job.task, 2)
    assert world.db.rows and not job.finished


async def test_the_database_going_down_does_not_stop_the_work(monkeypatch, guild):
    world = World(monkeypatch, guild)
    world.db.down = True
    job = await world.run("add_role", [1, 2, 3])
    assert job.done == 3 and job.finished


async def test_bulk_ban_when_moddy_can(monkeypatch, guild):
    guild.me.guild_permissions = Perms("ban_members", "manage_guild")
    batches = []

    async def bulk_ban(users, **_):
        batches.append(len(users))
        return SimpleNamespace(banned=[u for u in users if u.id not in (5, 6)], failed=[])

    async def fetch_ban(user):
        if user.id == 6:
            raise http_error(discord.NotFound, 404, 10026)
    guild.bulk_ban, guild.fetch_ban = bulk_ban, fetch_ban
    world = World(monkeypatch, guild)
    job = await world.run("ban", range(1, 251), reason="raid")
    assert batches == [200, 50]
    assert (job.done, job.skipped, job.failed, job.failed_ids) == (248, 1, 1, [6])
    calls = world.bot.cases.record_sanction.await_args_list
    assert len(calls) == 248 and len({c.kwargs["group_id"] for c in calls}) == 1
    assert calls[0].kwargs["issuer_id"] == ALICE and calls[0].kwargs["reason"] == "raid"


async def test_unban_revokes_the_case_and_marks_the_audit_entry(monkeypatch, guild):
    from cogs.case_sync import CaseSync
    world = World(monkeypatch, guild)
    await world.run("unban_all", [101])
    revoked = world.bot.cases.revoke_sanction.await_args
    assert revoked.kwargs["subject_id"] == 101 and revoked.kwargs["by_id"] == ALICE
    cog = SimpleNamespace(bot=world.bot)
    assert CaseSync._is_moddy_initiated(cog, GUILD, 101, "unban")


async def test_a_bug_never_leaves_a_card_in_progress(monkeypatch, guild):
    world = World(monkeypatch, guild)
    world.bot.http.add_role = AsyncMock(side_effect=RuntimeError("boom"))
    job = await world.run("add_role", [1])
    assert job.stop_code == "bug" and not world.db.rows
    assert "moddy:mass:stop" not in text_of(world.edits[-1])


async def test_only_a_long_action_pings_its_author(monkeypatch, guild):
    world = World(monkeypatch, guild)
    await world.run("add_role", [1])
    assert not world.sent
    job = await world.start("add_role", [1])
    job.created_at -= timedelta(hours=1)
    await job.task
    assert [u.id for u in world.sent[0]["allowed_mentions"].users] == [ALICE]


# -- logs --------------------------------------------------------------------- #

async def test_one_log_for_everyone():
    from core.serverlogs.listeners import members as listener
    from core.serverlogs.service import LogService

    service = LogService.__new__(LogService)
    service._bulk = {}
    service.executor, service.open = AsyncMock(return_value=(None, None)), AsyncMock(return_value=None)
    guild = SimpleNamespace(id=GUILD)
    role, other = SimpleNamespace(id=1), SimpleNamespace(id=2)
    before, after = SimpleNamespace(roles=[]), SimpleNamespace(roles=[role], id=5)
    service.mute_bulk(GUILD, "add_role", 1)
    await listener._log_role_change(service, guild, before, after)
    service.open.assert_not_awaited()
    after.roles.append(other)       # another role in the same update is still logged
    await listener._log_role_change(service, guild, before, after)
    service.open.assert_awaited()

    entry = MagicMock()
    service.open, service.submit = AsyncMock(return_value=entry), AsyncMock()
    await listener.log_mass_action(service, guild, "unban_all", role=None, count=1200,
                                   actor=SimpleNamespace(id=ALICE, mention="x", name="a",
                                                         global_name="a"), reason=None)
    service.submit.assert_awaited_once()


# -- messages ----------------------------------------------------------------- #

def make_job(**data):
    base = dict(id=7, guild_id=GUILD, kind="add_role", actor_id=ALICE, total=1000, role_id=ROLE_ID,
                created_at=datetime.now(timezone.utc))
    return Job(**{**base, **data})


@pytest.mark.parametrize("total", [1, 99, 100, 101, 104, 1000, 300_001])
def test_the_steps_cover_everyone_once(total):
    parts = views._parts(total)
    assert parts[0][0] == 0 and parts[-1][1] == total and len(parts) <= views.PARTS
    assert all(a[1] == b[0] for a, b in zip(parts, parts[1:]))


@pytest.mark.parametrize("position,states", [
    (0, "atttt"), (199, "atttt"), (200, "dattt"), (450, "ddatt"), (1000, "ddddd")])
def test_exactly_one_step_is_active(monkeypatch, position, states):
    monkeypatch.setattr(views.step_icons, "step_line", lambda state, label: state)
    lines = views._checklist(make_job(position=position), "en-US").split("\n")
    assert "".join(line[0] for line in lines[1:]) == states


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("kind", core.KINDS)
def test_every_text_exists(locale, kind):
    counts = core.Counts(1, 2, 3, 4, ["a"] * 7)
    texts = [text_of(views.build_loading(locale, 1000, 5000))]
    for size in (0, 1, 500):
        plan = Plan(kind, GUILD, ALICE, target=core.WITH_ROLE, role_id=ROLE_ID, filter_role_id=3,
                    reason="r", counts=counts, token="0" * 12)
        plan.ids.extend(range(size))
        texts.append(text_of(views.build_preview(
            plan, locale, role=Role(ROLE_ID, perms=("manage_roles",)))))
    for data in ({}, {"cancelled_by": BOB}, {"finished": True, "position": 1000, "done": 1},
                 {"finished": True, "position": 1000, "failed": 12, "failed_ids": [1], "skipped": 2},
                 {"finished": True, "position": 5, "cancelled_by": BOB},
                 *({"finished": True, "stop_code": c}
                   for c in ("role_gone", "forbidden", "ban_limit", "bug"))):
        job = make_job(kind=kind, **data)
        texts += [text_of(views.build_progress(job, locale)), text_of(views.build_notice(job, locale))]
    texts.append(json.dumps(views.MembersModal(None, kind, locale).to_dict(), ensure_ascii=False))
    for text in texts:
        assert "commands.mass" not in text and not re.search(r"\{\w+\}", text), text


@pytest.mark.parametrize("locale", LOCALES)
def test_every_refusal_is_translated(locale):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    codes = set()
    for name in ("services/mass_actions.py", "services/mass_action_service.py"):
        codes |= set(re.findall(r'"(mass_[a-z_]+)"', (root / name).read_text()))
    codes -= {"mass_action", "mass_with_role", "mass_without_role"}
    reasons = json.loads((root / f"locales/{locale}.json").read_text())["actions"]["reasons"]
    assert codes and not codes - set(reasons)


def test_the_preview_is_the_same_card_for_every_action():
    def shape(kind, size, **data):
        plan = Plan(kind, GUILD, ALICE, role_id=ROLE_ID, token="0" * 12, **data)
        plan.ids.extend(range(size))
        box, row = views.build_preview(plan, "en-US", role=Role(ROLE_ID)).to_components()
        texts = [c["content"] for c in box["components"]]
        labels = [line.split("**")[1] for line in texts[1].split("\n")]
        return (box["accent_color"], texts[0], labels, texts[2:],
                [(b["label"], b["style"]) for b in row["components"]])
    shapes = [shape(kind, size, **data) for kind in core.KINDS for size in (0, 3)
              for data in ({}, {"target": core.LIST, "reason": "x"})]
    assert all(other == shapes[0] for other in shapes)


def test_nothing_to_do_cannot_be_started():
    row = views.build_preview(Plan("ban", GUILD, ALICE), "fr").to_components()[1]
    assert [b.get("disabled") for b in row["components"]] == [True, False]


def test_the_eta_waits_for_a_measure():
    job = make_job(position=5)
    assert job.eta is None
    job.position = 500
    job.started -= 100
    left = (job.eta - datetime.now(timezone.utc)).total_seconds()
    assert 95 < left < 105


async def test_the_start_button_replaces_the_preview(monkeypatch):
    alice = Member(ALICE, position=10, perms=("ban_members",))
    guild = Guild(alice, banned=[101])
    guild.owner_id = ALICE
    world = World(monkeypatch, guild)
    monkeypatch.setattr(views.step_icons, "load", AsyncMock())
    plan = Plan("unban_all", GUILD, ALICE)
    plan.ids.append(101)
    world.runner.plans.add(plan)
    channel = SimpleNamespace(id=1, send=AsyncMock(return_value=SimpleNamespace(
        id=2, channel=SimpleNamespace(id=1))))
    interaction = MagicMock(client=world.bot, guild=guild, user=alice, channel=channel,
                            guild_id=GUILD, locale=discord.Locale.french)
    interaction.response.defer = AsyncMock()
    interaction.delete_original_response = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    button = views.StartButton("unban_all", plan.token)
    await button.callback(interaction)
    channel.send.assert_awaited_once()
    interaction.delete_original_response.assert_awaited_once()
    for job in list(world.runner.jobs.values()):
        await job.task
    await button.callback(interaction)          # a second click: nothing starts
    channel.send.assert_awaited_once()
    interaction.edit_original_response.assert_awaited_once()


def test_step_icons_exist_and_loading_never_raises():
    from utils import step_icons
    from utils.app_emojis import ASSETS
    for name in step_icons.NAMES.values():
        assert list((ASSETS / "steps").glob(f"{name}.*"))
    asyncio.run(step_icons.load(SimpleNamespace(
        fetch_application_emojis=AsyncMock(side_effect=discord.DiscordException("no")))))


def test_owner_may_use_any_role_below_moddy():
    guild = Guild(Member(OWNER, position=1), roles=[Role(ROLE_ID, 40)])
    assert svc.role_problem(guild, guild.members[OWNER], guild.roles[ROLE_ID]) is None
