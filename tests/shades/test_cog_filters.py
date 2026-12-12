"""cogs/shades.py: filter order, no SQL per message, hooks, Brocoli, wake."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import config
from cogs import shades as cog_module
from cogs.shades import ShadesListener
from modules.shades import ShadesModule
from shades import blocks, privacy
from shades.config import ShadesConfig
from staff.framework import routing
from staff.framework.routing import Route
from utils import staff_permissions as sp
from utils.staff_permissions import StaffPermissionManager

GUILD, OTHER = 111, 222
BOT_ID = 1373916203814490194


class ExplodingDB:
    """Any database call fails the test: the hot path must not query."""

    def __getattr__(self, name):
        raise AssertionError(f"database used on the hot path: {name}")


def make_bot(redis, settings=None, enabled=True):
    if isinstance(getattr(redis, "values", None), dict):
        redis.values[blocks.LOADED_KEY] = "1"  # block caches warmed (normal state)
        redis.values[privacy.LOADED_KEY] = "1"  # opt-out caches warmed too
    module = SimpleNamespace(enabled=enabled, settings=settings or ShadesConfig())
    spawned = []

    def spawn(coro, name=None):
        spawned.append(name)
        coro.close()

    bot = SimpleNamespace(
        db=ExplodingDB(), redis=redis, user=SimpleNamespace(id=BOT_ID), app_id=None,
        module_manager=SimpleNamespace(active_modules={GUILD: {"shades": module}}),
        spawn=spawn, spawned=spawned, is_developer=lambda uid: False,
        cogs={}, get_cog=lambda name: None,
    )
    return bot


def message(content="hello", channel_id=10, author_bot=False, webhook_id=None,
            guild_id=GUILD, type_name="text", parent_id=None, mentions=()):
    ch = SimpleNamespace(id=channel_id, type=SimpleNamespace(name=type_name),
                         parent=None, parent_id=parent_id)
    return SimpleNamespace(
        id=1, content=content, channel=ch, guild=SimpleNamespace(id=guild_id),
        author=SimpleNamespace(id=42, bot=author_bot, display_name="Alice", name="alice"),
        webhook_id=webhook_id, mentions=list(mentions), role_mentions=[], reference=None,
        attachments=[], flags=SimpleNamespace(voice=False), created_at=None,
    )


@pytest.fixture(autouse=True)
def switches(monkeypatch):
    monkeypatch.setattr(config, "SHADES_ENABLED", True)
    monkeypatch.setattr(config, "SHADES_GUILD_IDS", [GUILD])
    monkeypatch.setattr(sp, "staff_permissions", StaffPermissionManager(None))
    routing._staff_cache.clear()


async def run(bot, msg):
    return await ShadesListener(bot).handle_message(msg)


class TestOrder:
    async def test_unavailable_guild_and_dm(self, fake_redis):
        bot = make_bot(fake_redis)
        assert await run(bot, message(guild_id=OTHER)) == "unavailable"
        dm = message()
        dm.guild = None
        assert await run(bot, dm) == "unavailable"
        assert fake_redis.calls == []

    async def test_inactive_module(self, fake_redis):
        assert await run(make_bot(fake_redis, enabled=False), message()) == "inactive"

    async def test_cold_cache_is_warmed_in_background(self, fake_redis):
        bot = make_bot(fake_redis)
        bot.module_manager.active_modules = {}
        bot.module_manager.get_module_instance = lambda *a: _noop()
        assert await run(bot, message()) == "inactive"
        assert bot.spawned == [f"shades-warm-{GUILD}"]

    async def test_bots_and_webhooks(self, fake_redis):
        bot = make_bot(fake_redis)
        assert await run(bot, message(author_bot=True)) == "bot"
        assert await run(bot, message(webhook_id=5)) == "bot"

    async def test_staff_route_is_left_alone(self, fake_redis, monkeypatch):
        async def staff(bot, m):
            return Route.STAFF
        monkeypatch.setattr(routing, "claims_message", staff)
        assert await run(make_bot(fake_redis), message()) == "staff"
        assert fake_redis.calls == []

    async def test_excluded_channels_follow_parent(self, fake_redis):
        settings = ShadesConfig.model_validate({"channels": {"ignored": [10], "blind": [20]}})
        bot = make_bot(fake_redis, settings)
        assert await run(bot, message(channel_id=10)) == "channel_excluded"
        assert await run(bot, message(channel_id=20)) == "channel_excluded"
        assert await run(bot, message(channel_id=30, type_name="public_thread",
                                      parent_id=20)) == "channel_excluded"
        assert fake_redis.calls == []

    async def test_brocoli_channel(self, fake_redis, monkeypatch):
        from cogs import brocoli_chat
        monkeypatch.setattr(brocoli_chat, "_KNOWN_CHANNELS", {10})
        assert await run(make_bot(fake_redis), message(channel_id=10)) == "brocoli"
        assert fake_redis.calls == []

    async def test_unsupported_channel_type(self, fake_redis):
        assert await run(make_bot(fake_redis), message(type_name="category")) == "channel_type"


class TestHooks:
    async def test_opt_out_stores_nothing(self, fake_redis, monkeypatch):
        seen = []

        async def opted_out(user_id, guild_id, *, bot=None):
            seen.append((user_id, guild_id))
            return True
        monkeypatch.setattr(privacy, "is_opted_out", opted_out)
        assert await run(make_bot(fake_redis), message("moddy, salut")) == "opted_out"
        assert seen == [(42, GUILD)] and fake_redis.calls == []

    @pytest.mark.parametrize("hook", ["is_blocked", "is_guild_suspended"])
    async def test_blocked_is_stored_but_never_woken(self, fake_redis, monkeypatch, hook):
        async def yes(*args, **kwargs):
            return True
        monkeypatch.setattr(blocks, hook, yes)
        bot = make_bot(fake_redis)
        assert await run(bot, message("moddy, salut")) == "blocked"
        assert fake_redis.calls == ["lpush"] and bot.spawned == []

    async def test_default_hooks_answer_false(self):
        assert await privacy.is_opted_out(1, GUILD) is False
        assert await blocks.is_blocked(1, GUILD) is False
        assert await blocks.is_guild_suspended(GUILD) is False


class TestWake:
    async def test_plain_message_feeds_the_ring_and_the_conversations(self, fake_redis):
        bot = make_bot(fake_redis)
        assert await run(bot, message("bonjour à tous")) == "stored"
        assert fake_redis.calls == ["lpush"] and bot.spawned == ["shades-msg-1"]

    async def test_reaction_goes_to_the_conversations(self, fake_redis, monkeypatch):
        from services import shades_service
        seen = []

        async def on_reaction(bot, **kw):
            seen.append(kw)
            return True
        monkeypatch.setattr(shades_service, "on_reaction", on_reaction)
        listener = ShadesListener(make_bot(fake_redis))
        payload = SimpleNamespace(guild_id=GUILD, channel_id=10, message_id=5, user_id=42,
                                  member=SimpleNamespace(bot=False))
        await listener.on_raw_reaction_add(payload)
        await listener.on_raw_reaction_add(SimpleNamespace(guild_id=OTHER, channel_id=10,
                                                           message_id=5, user_id=42, member=None))
        await listener.on_raw_reaction_add(SimpleNamespace(guild_id=GUILD, channel_id=10,
                                                           message_id=5, user_id=BOT_ID, member=None))
        assert seen == [{"channel_id": 10, "message_id": 5, "user_id": 42}]

    async def test_name_mention_and_non_staff_staff_syntax_wake(self, fake_redis):
        bot = make_bot(fake_redis)
        assert await run(bot, message("Moddy, tu es là ?")) == "woken"
        assert await run(bot, message("yo", mentions=[SimpleNamespace(id=BOT_ID)])) == "woken"
        # a non-staff member typing @Moddy t.help talks to the shade
        bot.db = SimpleNamespace(get_user=_member)
        assert await run(bot, message(f"<@{BOT_ID}> t.help",
                                      mentions=[SimpleNamespace(id=BOT_ID)])) == "woken"
        assert len(bot.spawned) == 3

    async def test_redis_down_never_raises(self, broken_redis):
        bot = make_bot(broken_redis)
        assert await run(bot, message("moddy ?")) == "woken"
        bot.redis = None
        assert await run(bot, message("moddy ?")) == "woken"

    async def test_listener_swallows_everything(self, fake_redis, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("boom")
        monkeypatch.setattr(cog_module.perception, "perceive", boom)
        await ShadesListener(make_bot(fake_redis)).on_message(message())  # no raise


class TestEditsAndDeletes:
    async def test_edit_updates_and_delete_removes(self, fake_redis):
        bot = make_bot(fake_redis)
        listener = ShadesListener(bot)
        await listener.handle_message(message("first"))
        edited = message("second")
        await listener.on_raw_message_edit(SimpleNamespace(guild_id=GUILD, message=edited))
        from shades import perception
        assert [r.content for r in await perception.recent(fake_redis, 10)] == ["second"]
        await listener.on_raw_message_delete(SimpleNamespace(guild_id=GUILD, channel_id=10,
                                                             message_id=1))
        assert await perception.recent(fake_redis, 10) == []


def test_module_class_is_the_settings_owner():
    assert ShadesModule.MODULE_ID == "shades"


async def _noop():
    return None


async def _member(uid):
    return {"attributes": {}}
