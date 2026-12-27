"""Surveillance (docs/features/SURVEILLANCE.md): rules, rights, lifecycle,
what is relayed, the ping, the end and the purge."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from actions import registry, runner
from actions.spec import Risk
from core.serverlogs.renderer import LogEntry
from core.surveillance import config as core
from core.surveillance import events
from modules.logs import LogsModule
from services.surveillance_service import SurveillanceError, SurveillanceService
from utils.emojis import log_emoji
from core.serverlogs import registry as log_registry
from utils.emojis import log_emoji
from tests.actions.config_fakes import (ADMIN, BOT, GUILD, MEMBER, ROLE_HIGH, ROLE_LOW,
                                        FakeMember,
                                        ctx_for, make_bot)

ROOT = Path(__file__).resolve().parent.parent
FORUM = 777777777777777777
TARGET = 30
STAFF = 40
SENIOR = 50


def run(coro):
    return asyncio.run(coro)


def now():
    return datetime.now(timezone.utc)


class Repo:
    """The ``surveillances`` table, in memory."""

    def __init__(self):
        self.rows = {}
        self.next = 1

    async def create_surveillance_draft(self, **values):
        row = {"id": self.next, "status": "draft", "mode": None, "ping": False,
               "actions": [], "thread_id": None, "forum_id": None, "ends_at": None, **values}
        self.rows[self.next] = row
        self.next += 1
        return row["id"]

    async def get_surveillance(self, sid):
        row = self.rows.get(sid)
        return dict(row) if row else None

    async def update_surveillance_draft(self, sid, **values):
        self.rows[sid].update(values)

    async def list_all_running_surveillances(self):
        return [dict(r) for r in self.rows.values() if r["status"] in ("active", "paused")]

    async def start_surveillance(self, sid, **values):
        row = self.rows.get(sid)
        if not row or row["status"] != "draft":
            return None
        row.update(values, status="active", started_at=now(),
                   ends_at=now() + timedelta(days=row["duration_days"]))
        return dict(row)

    async def set_surveillance_thread(self, sid, thread_id):
        self.rows[sid]["thread_id"] = thread_id

    async def set_surveillance_paused(self, sid, paused):
        before, after = ("active", "paused") if paused else ("paused", "active")
        row = self.rows[sid]
        if row["status"] != before:
            return None
        row["status"] = after
        return dict(row)

    async def end_surveillance(self, sid, *, ended_by, retention_days):
        row = self.rows[sid]
        if row["status"] not in ("active", "paused"):
            return None
        row.update(status="ended", ended_at=now(), ended_by=ended_by,
                   purge_after=now() + timedelta(days=retention_days))
        return dict(row)

    async def list_expired_surveillances(self):
        return [dict(r) for r in await self.list_all_running_surveillances()
                if r["ends_at"] <= now()]

    async def list_purgeable_surveillances(self):
        return [dict(r) for r in self.rows.values()
                if r["status"] == "ended" and r["purge_after"] <= now()]

    async def delete_surveillance(self, sid):
        self.rows.pop(sid, None)

    async def delete_stale_surveillance_drafts(self):
        pass


class Forum(discord.ForumChannel):
    """A ``discord.ForumChannel`` without a state."""

    def __init__(self, guild, error=None):
        self.id, self.name, self.guild = FORUM, "surveillance", guild
        self._flags, self._overwrites, self._available_tags = 0, [], {}
        self.error = error
        self.posts = []

    def permissions_for(self, member):
        return discord.Permissions.all()

    def is_media(self):
        return False

    @property
    def flags(self):
        return SimpleNamespace(require_tag=False)

    @property
    def available_tags(self):
        return []

    async def create_tag(self, **kwargs):
        raise discord.HTTPException(MagicMock(status=403), "no")

    async def create_thread(self, **kwargs):
        if self.error:
            raise self.error
        thread = SimpleNamespace(id=9000 + len(self.posts), parent=self, applied_tags=[],
                                 send=AsyncMock(), edit=AsyncMock(), delete=AsyncMock(),
                                 kwargs=kwargs)
        self.posts.append(thread)
        return SimpleNamespace(thread=thread)


def forbidden():
    return discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "Missing Permissions")


def setup(*, config=None, logs=None, forum_error=None):
    stored = {"forum_channel_id": FORUM, "ping_role_ids": [ROLE_LOW], "staff_role_ids": [ROLE_LOW]}
    stored.update(config or {})
    modules = {"surveillance": stored}
    if logs:
        modules["logs"] = logs
    bot = make_bot(modules)
    guild = bot.guild
    repo = Repo()
    for name in dir(repo):
        if "surveillance" in name:
            setattr(bot.db, name, getattr(repo, name))
    forum = Forum(guild, forum_error)
    guild.channel_map[FORUM] = forum
    guild.get_thread = lambda tid: next((p for p in forum.posts if p.id == tid), None)
    guild.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "gone"))
    for member_id, position in ((TARGET, 2), (STAFF, 6), (SENIOR, 20)):
        guild.members[member_id] = FakeMember(member_id, position=position)
    staff = guild.members[STAFF]
    staff.roles = [guild.role_map[ROLE_LOW]]
    for member in guild.members.values():
        member.guild = guild
        member.display_name = f"m{member.id}"
    bot.surveillance = SurveillanceService(bot)
    bot.module_manager.register_module(LogsModule)
    return bot, repo, forum


async def draft(bot, target=TARGET, opener=ADMIN, days=7):
    return await bot.db.create_surveillance_draft(
        guild_id=GUILD, target_id=target, opened_by=opener, reason="spam", duration_days=days)


async def open_(bot, actor=ADMIN, target=TARGET, mode="forum", ping=False, actions=None):
    await bot.module_manager.load_guild_modules(GUILD)
    sid = await draft(bot, target, actor)
    return await runner.run("surveillance.open", ctx_for(bot, actor), {
        "user_id": target, "draft_id": sid, "mode": mode, "ping": ping,
        "actions": actions or ["messages_deleted", "voice"]})


# --------------------------------------------------------------------------- #
# Pure rules
# --------------------------------------------------------------------------- #

def test_durations_are_read_in_days_and_weeks():
    assert core.parse_days("7") == 7
    assert core.parse_days("2w") == 14
    assert core.parse_days("1w3d") == 10
    with pytest.raises(ValueError):
        core.parse_days("2h")


def test_ping_mode_cannot_watch_what_the_logs_never_say():
    ping = events.actions_for_mode(core.MODE_PING)
    assert "messages_sent" not in ping and "reactions" not in ping
    assert "messages_sent" in events.actions_for_mode(core.MODE_FORUM)


def test_every_log_event_belongs_to_a_named_action():
    """No catch-all: an event added to the logs has to be given an action."""
    missing = [key for key, spec in log_registry.EVENTS.items()
               if spec.event not in events.SELF_EVENTS and events.action_of(key) is None]
    assert not missing
    assert len(events.ALL_ACTIONS) <= 25
    assert all(events.ACTIONS.values())


def test_every_action_has_a_name_in_the_five_locales():
    for locale in ("fr", "en-US", "es-ES", "pt-BR", "de"):
        data = json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
        assert set(events.ALL_ACTIONS) <= set(data["modules"]["surveillance"]["actions"])


def test_the_actions_are_human_only():
    for verb in ("open", "pause", "resume", "end"):
        spec = registry.get(f"surveillance.{verb}")
        assert spec.surfaces == {"human"} and not spec.delegable
    assert registry.get("surveillance.open").risk == Risk.HIGH


# --------------------------------------------------------------------------- #
# Rights
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("actor,status", [(ADMIN, "ok"), (STAFF, "ok"), (MEMBER, "refused")])
def test_only_managers_and_staff_roles_open(actor, status):
    async def scenario():
        bot, repo, forum = setup()
        result = await open_(bot, actor)
        assert result.status == status, result.reason
        assert len(forum.posts) == (status == "ok")
    run(scenario())


def test_nobody_watches_someone_above_them():
    async def scenario():
        bot, repo, forum = setup()
        result = await open_(bot, STAFF, SENIOR)
        assert result.status == "refused" and "hierarchy" in result.reason
        # Moddy's own role does not matter: watching only reads.
        bot.guild.me.top_role.position = 1
        assert (await open_(bot, STAFF, TARGET)).status == "ok"
    run(scenario())


@pytest.mark.parametrize("target", [BOT, ADMIN])
def test_neither_the_bot_nor_oneself(target):
    async def scenario():
        bot, repo, forum = setup()
        assert (await open_(bot, ADMIN, target)).status == "refused"
    run(scenario())


# --------------------------------------------------------------------------- #
# Lifecycle
# --------------------------------------------------------------------------- #

def test_open_pause_resume_end():
    async def scenario():
        bot, repo, forum = setup()
        assert (await open_(bot)).status == "ok"
        service = bot.surveillance
        assert service.watched(GUILD, TARGET)
        params = {"user_id": TARGET}
        assert (await runner.run("surveillance.pause", ctx_for(bot), params)).status == "ok"
        assert service.watched(GUILD, TARGET) is None and service.running(GUILD, TARGET)
        assert (await runner.run("surveillance.pause", ctx_for(bot), params)).status == "refused"
        assert (await runner.run("surveillance.resume", ctx_for(bot), params)).status == "ok"
        assert (await runner.run("surveillance.end", ctx_for(bot), params)).status == "ok"
        assert service.running(GUILD, TARGET) is None
        assert forum.posts[0].send.await_count == 3
    run(scenario())


def test_one_running_surveillance_per_member():
    async def scenario():
        bot, repo, forum = setup()
        await open_(bot)
        again = await open_(bot)
        assert again.status == "refused" and again.reason.endswith("already_watched")
    run(scenario())


def test_a_post_discord_refuses_leaves_nothing_behind():
    async def scenario():
        bot, repo, forum = setup(forum_error=forbidden())
        result = await open_(bot)
        assert result.status == "refused" and result.reason.endswith("post_failed")
        assert not bot.surveillance.running(GUILD, TARGET)
        assert not await repo.list_all_running_surveillances()
    run(scenario())


def test_ping_mode_needs_logs():
    async def scenario():
        bot, repo, forum = setup()
        result = await open_(bot, mode="ping", actions=["voice"])
        assert result.status == "refused" and result.reason.endswith("logs_needed")
    run(scenario())


def test_the_sweeper_ends_then_purges():
    async def scenario():
        bot, repo, forum = setup()
        await open_(bot)
        sid = next(r["id"] for r in repo.rows.values() if r["status"] == "active")
        bot.surveillance.running(GUILD, TARGET)["ends_at"] = now()
        repo.rows[sid]["ends_at"] = now() - timedelta(seconds=1)
        await bot.surveillance.sweep()
        assert repo.rows[sid]["status"] == "ended"
        assert repo.rows[sid]["ended_by"] is None
        repo.rows[sid]["purge_after"] = now() - timedelta(seconds=1)
        forum.posts[0].delete.side_effect = forbidden()
        await bot.surveillance.sweep()
        assert sid in repo.rows                 # tried again later
        forum.posts[0].delete.side_effect = None
        await bot.surveillance.sweep()
        assert sid not in repo.rows
    run(scenario())


def test_deleting_the_config_ends_everything():
    async def scenario():
        bot, repo, forum = setup()
        await open_(bot)
        module = await bot.module_manager.get_module_instance(GUILD, "surveillance")
        await module.on_config_deleted()
        assert not await repo.list_all_running_surveillances()
    run(scenario())


# --------------------------------------------------------------------------- #
# Delivery
# --------------------------------------------------------------------------- #

def entry_about(event, user=TARGET):
    entry = LogEntry(event, "en-US")
    entry.involves(user)
    return entry


def service_double():
    return SimpleNamespace(dispatcher=SimpleNamespace(enqueue=MagicMock()))


def test_a_forum_post_receives_the_chosen_actions_only():
    async def scenario():
        bot, repo, forum = setup()
        await open_(bot, ping=True)
        logs = service_double()
        surveillance = bot.surveillance
        assert surveillance.wants(GUILD, "message_delete")
        assert not surveillance.wants(GUILD, "user_roles_add")
        await surveillance.deliver(logs, bot.guild, entry_about("message_delete"), [])
        await surveillance.deliver(logs, bot.guild, entry_about("message_delete", MEMBER), [])
        await surveillance.deliver(logs, bot.guild, entry_about("user_roles_add"), [])
        logs.dispatcher.enqueue.assert_called_once()
        assert logs.dispatcher.enqueue.call_args.kwargs["ping"] == f"<@&{ROLE_LOW}>"
    run(scenario())


def test_ping_mode_pings_only_where_the_server_logs():
    async def scenario():
        logs_config = {"categories": {"voice": {"channel_ids": ["222222222222222222"],
                                                "disabled_events": []}}}
        bot, repo, forum = setup(logs=logs_config)
        result = await open_(bot, mode="ping", actions=["voice"])
        assert result.status == "ok", result.reason
        assert not forum.posts
        surveillance = bot.surveillance
        entry = entry_about("voice_user_join")
        ping = await surveillance.deliver(service_double(), bot.guild, entry, [object()])
        assert ping == f"<@&{ROLE_LOW}> <@{TARGET}>"
        assert await surveillance.deliver(service_double(), bot.guild, entry, []) is None
    run(scenario())


def test_a_paused_surveillance_relays_nothing():
    async def scenario():
        bot, repo, forum = setup()
        await open_(bot)
        await runner.run("surveillance.pause", ctx_for(bot), {"user_id": TARGET})
        logs = service_double()
        await bot.surveillance.deliver(logs, bot.guild, entry_about("message_delete"), [])
        logs.dispatcher.enqueue.assert_not_called()
        assert not bot.surveillance.wants(GUILD, "message_delete")
    run(scenario())


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("config,ok", [
    ({}, True),
    ({"forum_channel_id": None, "ping_role_ids": []}, False),
    ({"forum_channel_id": 222222222222222222}, False),
    ({"ping_role_ids": [1234]}, False),
])
def test_config_validation(config, ok):
    async def scenario():
        bot, repo, forum = setup()
        module = await bot.module_manager.get_module_instance(GUILD, "surveillance")
        stored = {**bot.db.modules["surveillance"], **config}
        valid, error = await module.validate_config(stored)
        assert valid is ok, error
    run(scenario())


def test_a_role_nobody_can_be_pinged_with_is_refused():
    async def scenario():
        bot, repo, forum = setup()
        bot.guild.role_map[ROLE_LOW].mentionable = False
        module = await bot.module_manager.get_module_instance(GUILD, "surveillance")
        valid, _ = await module.validate_config(bot.db.modules["surveillance"])
        assert not valid
    run(scenario())


def test_several_roles_are_pinged_at_once():
    async def scenario():
        bot, repo, forum = setup(config={"ping_role_ids": [ROLE_LOW, ROLE_HIGH]})
        await open_(bot, ping=True)
        logs = service_double()
        await bot.surveillance.deliver(logs, bot.guild, entry_about("message_delete"), [])
        assert logs.dispatcher.enqueue.call_args.kwargs["ping"] == (
            f"<@&{ROLE_LOW}> <@&{ROLE_HIGH}>")
    run(scenario())


def test_every_action_icon_is_a_log_icon():
    for action, name in events.ACTION_ICONS.items():
        assert log_emoji(name), action
    # Every action has one, except the cases: nothing means exactly that.
    assert set(events.ALL_ACTIONS) - set(events.ACTION_ICONS) == {"cases"}
