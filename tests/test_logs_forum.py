"""Server logs in a forum channel: one post per category (MDY-189 / MDY-207)."""

import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest

from modules.logs import LogsModule, config_from_raw
from core.serverlogs import registry
from core.serverlogs.dispatcher import LogDispatcher
from core.serverlogs.forum import AUTO_ARCHIVE_MINUTES, ForumPost, opening_message
from core.serverlogs.listeners import threads as threads_listener
from core.serverlogs.renderer import LogEntry
from core.serverlogs.service import LogService
from utils.bot_permissions import channel_missing, channel_validation_error

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
FORUM, TEXT, BOT = 500, 600, 99
ALL = ("view_channel", "send_messages", "send_messages_in_threads", "embed_links",
       "attach_files", "manage_webhooks")


def perms(*keys):
    value = discord.Permissions.none()
    for key in keys:
        setattr(value, key, True)
    return value


def http_error(cls, status, code):
    return cls(SimpleNamespace(status=status, reason="x"), {"code": code, "message": "x"})


class Thread(discord.Thread):
    def __init__(self, thread_id, guild, *, archived=False, locked=False, parent_id=FORUM,
                 owner_id=BOT):
        self.id, self.guild, self.parent_id, self.owner_id = thread_id, guild, parent_id, owner_id
        self.name, self._flags = "Messages", 0
        self.archived, self.locked = archived, locked
        self.edits, self.edit_error = [], None
        self.sent = []

    @property
    def parent(self):
        return self.guild.get_channel(self.parent_id)

    def permissions_for(self, _member):
        return self.guild.forum.allowed

    async def edit(self, **kwargs):
        if self.edit_error:
            raise self.edit_error
        self.edits.append(kwargs)

    async def send(self, **kwargs):
        if self.id not in self.guild.existing:
            raise http_error(discord.NotFound, 404, 10003)
        self.sent.append(kwargs)


class Hook:
    def __init__(self, guild):
        self.guild, self.sent = guild, []

    async def send(self, *, thread=None, embeds, files=(), wait=False):
        content = [f.fp.read() for f in files]
        if thread is not None and thread.id not in self.guild.existing:
            raise http_error(discord.NotFound, 404, 10003)
        self.sent.append((thread.id if thread else None, len(embeds), content))


class Forum(discord.ForumChannel):
    def __init__(self, guild, allowed=ALL, *, kind=15):
        self.id, self.guild, self._type = FORUM, guild, kind
        self.name, self._flags, self._overwrites = "logs", 0, []
        self._available_tags = {}
        self.allowed = perms(*allowed)
        self.created, self.create_error = [], None

    def permissions_for(self, _member):
        return self.allowed

    async def create_thread(self, **kwargs):
        if self.create_error:
            raise self.create_error
        await asyncio.sleep(0)
        self.created.append(kwargs)
        thread = Thread(1000 + len(self.created), self.guild)
        self.guild.existing[thread.id] = thread
        self.guild.active[thread.id] = thread
        return SimpleNamespace(thread=thread, message=None)


class Guild:
    def __init__(self, **forum):
        self.id = 1
        self.me = SimpleNamespace(id=BOT)
        self.preferred_locale = "en-US"
        self.existing, self.active, self.fetches = {}, {}, 0
        self.fetch_error = None
        self.forum = Forum(self, **forum)

    def get_channel(self, channel_id):
        return self.forum if channel_id == FORUM else None

    get_channel_or_thread = get_channel

    def get_thread(self, thread_id):
        return self.active.get(thread_id)

    async def fetch_channel(self, thread_id):
        self.fetches += 1
        if self.fetch_error:
            raise self.fetch_error
        if thread_id not in self.existing:
            raise http_error(discord.NotFound, 404, 10003)
        return self.existing[thread_id]


class Db:
    def __init__(self):
        self.rows = {}

    async def get_log_post(self, forum_id, category):
        return self.rows.get((forum_id, category))

    async def set_log_post(self, forum_id, category, *, guild_id, thread_id):
        self.rows[(forum_id, category)] = thread_id

    async def delete_log_posts(self, forum_id):
        self.rows = {k: v for k, v in self.rows.items() if k[0] != forum_id}


@pytest.fixture(autouse=True)
def language(monkeypatch):
    async def locale(_bot, _guild):
        return "fr"
    monkeypatch.setattr("utils.guild_language.guild_locale", locale)


def world(**forum):
    guild = Guild(**forum)
    bot = SimpleNamespace(
        db=Db(), user=SimpleNamespace(id=BOT, display_avatar=None), module_manager=None,
        get_channel=lambda cid: guild.get_channel(cid) or guild.get_thread(cid),
        get_guild=lambda _id: guild)
    dispatcher = LogDispatcher(bot)
    hook = Hook(guild)
    dispatcher._webhooks[FORUM] = hook
    return SimpleNamespace(guild=guild, forum=guild.forum, bot=bot, db=bot.db,
                           dispatcher=dispatcher, hook=hook)


MESSAGES = ForumPost(FORUM, "messages")


async def send(w, post=MESSAGES, files=()):
    await w.dispatcher._send_to(post, [discord.Embed(description="x")], list(files))


# --------------------------------------------------------------------------- #
# The post: created once, reused, reopened, replaced
# --------------------------------------------------------------------------- #

async def test_the_first_log_creates_the_post_and_the_next_ones_reuse_it():
    w = world()
    await send(w)
    await send(w)
    assert len(w.forum.created) == 1
    created = w.forum.created[0]
    assert created["name"] == "Messages"
    assert created["auto_archive_duration"] == AUTO_ARCHIVE_MINUTES
    assert "applied_tags" not in created
    assert w.db.rows == {(FORUM, "messages"): 1001}
    assert [thread for thread, *_ in w.hook.sent] == [1001, 1001]


async def test_each_category_has_its_own_post_in_the_server_language():
    w = world()
    for category in registry.CATEGORIES:
        await send(w, ForumPost(FORUM, category))
    names = [c["name"] for c in w.forum.created]
    assert len(set(names)) == len(registry.CATEGORIES)
    assert "Modération" in names


async def test_logs_arriving_together_create_one_post():
    w = world()
    await asyncio.gather(*(send(w) for _ in range(5)))
    assert len(w.forum.created) == 1 and len(w.hook.sent) == 5


async def test_the_post_survives_a_restart_even_archived():
    w = world()
    w.db.rows[(FORUM, "messages")] = 42
    w.guild.existing[42] = Thread(42, w.guild, archived=True)   # not in the cache
    await send(w)
    # Writing in it is what reopens it: no edit, no new post.
    assert w.forum.created == [] and w.guild.existing[42].edits == []
    assert w.hook.sent[0][0] == 42


async def test_a_locked_archived_post_is_reopened_or_replaced():
    w = world()
    w.db.rows[(FORUM, "messages")] = 42
    post = w.guild.existing[42] = Thread(42, w.guild, archived=True, locked=True)
    await send(w)
    assert post.edits[0]["archived"] is False and w.hook.sent[0][0] == 42

    post.edit_error = http_error(discord.Forbidden, 403, 50013)
    await send(w)
    assert w.hook.sent[-1][0] == 1001 and w.db.rows[(FORUM, "messages")] == 1001


async def test_a_deleted_post_is_recreated_and_the_log_not_lost():
    w = world()
    await send(w)
    del w.guild.existing[1001]          # deleted, the gateway has not told us yet
    file = discord.File(io.BytesIO(b"transcript"), filename="a.txt")
    await send(w, files=[file])
    assert w.hook.sent[-1] == (1002, 1, [b"transcript"])
    assert w.db.rows[(FORUM, "messages")] == 1002


async def test_a_deleted_post_is_recreated_without_a_webhook_too():
    w = world()
    w.dispatcher._webhooks.clear()
    w.dispatcher._negative_until[FORUM] = float("inf")
    await send(w)
    del w.guild.existing[1001]
    await send(w)
    assert len(w.guild.existing[1002].sent) == 1


async def test_a_post_deleted_while_the_bot_was_off_is_recreated():
    w = world()
    w.db.rows[(FORUM, "messages")] = 42
    await send(w)
    assert w.hook.sent[0][0] == 1001


async def test_an_outage_never_creates_a_second_post():
    w = world()
    w.db.rows[(FORUM, "messages")] = 42
    w.guild.fetch_error = http_error(discord.HTTPException, 503, 0)
    await send(w)
    assert w.forum.created == [] and w.hook.sent == []
    assert w.db.rows[(FORUM, "messages")] == 42


async def test_a_refused_creation_is_not_retried_at_every_log():
    w = world()
    calls = []

    async def refuse(**kwargs):
        calls.append(1)
        raise http_error(discord.Forbidden, 403, 50013)

    w.forum.create_thread = refuse
    await send(w)
    await send(w)
    assert calls == [1]
    w.dispatcher.posts._refused_until.clear()
    await send(w)
    assert len(calls) == 2


async def test_no_creation_is_attempted_without_the_permission():
    w = world(allowed=("view_channel",))
    await send(w)
    assert w.forum.created == []


async def test_the_database_being_down_does_not_stop_the_logs():
    w = world()

    async def down(*_a, **_k):
        raise ConnectionError("down")

    w.db.get_log_post = w.db.set_log_post = down
    await send(w)
    await send(w)
    assert len(w.forum.created) == 1 and len(w.hook.sent) == 2


async def test_a_mandatory_tag_is_filled_in():
    w = world()
    w.forum._flags = 1 << 4             # REQUIRE_TAG
    staff = discord.ForumTag(name="Staff", moderated=True)
    other = discord.ForumTag(name="Autre")
    named = discord.ForumTag(name="messages")
    w.forum._available_tags = {1: staff, 2: other, 3: named}
    await send(w)
    await send(w, ForumPost(FORUM, "voice"))
    assert [c["applied_tags"] for c in w.forum.created] == [[named], [other]]


async def test_a_deleted_forum_is_forgotten():
    w = world()
    await send(w)
    await w.dispatcher.posts.forget_forum(FORUM)
    assert w.db.rows == {} and w.dispatcher.posts._ids == {}


async def test_the_queue_delivers_to_the_right_post():
    w = world()
    for category in ("messages", "roles", "messages"):
        w.dispatcher.enqueue(ForumPost(FORUM, category), discord.Embed(description="x"))
    await asyncio.sleep(1.0)
    await w.dispatcher.close()
    assert sorted(count for _t, count, _f in w.hook.sent) == [1, 2]
    assert len(w.forum.created) == 2


# --------------------------------------------------------------------------- #
# The posts are opened as soon as the forum is chosen
# --------------------------------------------------------------------------- #

def opening_world(**forum):
    w = world(**forum)
    cog = SimpleNamespace(service=SimpleNamespace(dispatcher=w.dispatcher))
    w.bot.get_cog = lambda name: cog if name == "ServerLogs" else None
    return w


async def settle():
    for _ in range(200):
        await asyncio.sleep(0)


async def test_choosing_a_forum_for_everything_creates_every_post_once():
    w = opening_world()
    config = module(w, **{category: [FORUM] for category in registry.CATEGORIES})
    config.open_forum_posts()
    config.open_forum_posts()
    await settle()
    assert len(w.forum.created) == len(registry.CATEGORIES)
    assert set(w.db.rows) == {(FORUM, category) for category in registry.CATEGORIES}
    await send(w)
    assert len(w.forum.created) == len(registry.CATEGORIES)


async def test_only_the_categories_bound_to_the_forum_get_a_post():
    w = opening_world()
    module(w, messages=[FORUM], roles=[TEXT]).open_forum_posts()
    await settle()
    assert set(w.db.rows) == {(FORUM, "messages")}


async def test_a_paused_module_opens_its_posts_when_resumed():
    w = opening_world()
    config = module(w, messages=[FORUM])
    config.enabled = False
    config.open_forum_posts()
    await settle()
    assert w.forum.created == []
    config.enabled = True
    await config.on_state_change("paused", "active")
    await settle()
    assert len(w.forum.created) == 1


async def test_a_dashboard_change_opens_the_posts_too():
    w = opening_world()
    await module(w, messages=[FORUM], roles=[FORUM]).on_external_config_change("updated")
    await settle()
    assert len(w.forum.created) == 2


async def test_a_forum_replaced_meanwhile_gets_no_more_posts():
    w = opening_world()
    config = module(w, messages=[FORUM], roles=[FORUM], voice=[FORUM])
    create = w.forum.create_thread

    async def then_change(**kwargs):
        for category in config.categories.values():
            category.channel_ids = [TEXT]
        return await create(**kwargs)

    w.forum.create_thread = then_change
    config.open_forum_posts()
    await settle()
    assert len(w.forum.created) == 1


async def test_a_refusal_stops_there_and_choosing_again_retries():
    w = opening_world()
    calls, create = [], w.forum.create_thread

    async def refuse(**kwargs):
        calls.append(1)
        raise http_error(discord.Forbidden, 403, 50013)

    w.forum.create_thread = refuse
    config = module(w, messages=[FORUM], roles=[FORUM])
    config.open_forum_posts()
    await settle()
    assert calls == [1]
    w.forum.create_thread = create
    config.open_forum_posts()
    await settle()
    assert len(w.forum.created) == 2


@pytest.mark.parametrize("everything", [True, False])
async def test_the_panel_opens_the_posts_after_the_save(monkeypatch, everything):
    from modules.configs import logs_config

    w = opening_world()
    active = module(w)

    class Manager:
        async def get_module_config(self, *_a):
            return active.to_config()

        async def save_module_config(self, _guild, _module, config, **_k):
            assert w.forum.created == []
            await active.load_config(config)
            return True, None

        async def get_module_instance(self, *_a):
            return active

    async def nothing(*_a, **_k):
        return True

    w.bot.module_manager = Manager()
    for name in ("check_guild_perms", "ack", "_rerender_root", "_rerender_category"):
        monkeypatch.setattr(logs_config, name, nothing)
    interaction = SimpleNamespace(client=w.bot, guild_id=1, user=SimpleNamespace(id=2),
                                  data={"values": [str(FORUM)]}, locale="fr")
    if everything:
        await logs_config.LogsConfigView(w.bot, 1, 2, "fr", active).on_mass_channel(interaction)
    else:
        await logs_config.LogsCategoryChannels("messages").callback(interaction)
    await settle()
    assert len(w.forum.created) == (len(registry.CATEGORIES) if everything else 1)


# --------------------------------------------------------------------------- #
# Routing
# --------------------------------------------------------------------------- #

def module(w, **categories):
    return config_from_raw(w.bot, 1, {"categories": {
        name: {"channel_ids": ids} for name, ids in categories.items()}})


def test_a_forum_routes_to_the_post_of_each_category():
    config = module(world(), server=[FORUM], moderation=[FORUM])
    assert config.destinations_for("ban_add") == [
        ForumPost(FORUM, "server"), ForumPost(FORUM, "moderation")]
    assert config.channels_for("ban_add") == [FORUM]


def test_part_of_the_logs_in_a_forum_and_the_rest_in_channels():
    config = module(world(), messages=[FORUM, TEXT], roles=[TEXT])
    assert config.destinations_for("message_delete") == [MESSAGES, TEXT]
    assert config.destinations_for("role_create") == [TEXT]


def test_text_channels_are_routed_as_before():
    config = module(world(), server=[TEXT], moderation=[TEXT])
    assert config.destinations_for("ban_add") == [TEXT]


async def _merged(w, config):
    service = LogService(w.bot)

    async def loaded(_guild=None):
        return config

    service.module = loaded
    sent = []
    service.dispatcher.enqueue = lambda destination, embed, files=None: sent.append(destination)
    for event in ("mute_add", "user_timed_out", "mute_add"):
        entry = LogEntry(event, "en-US")
        entry.subject_id = 7
        entry.line("reason", "x")
        await service.submit(w.guild, entry)
    await service.flush(w.guild, (1, "member_mute", 7))
    await service.close()
    return sent


async def test_one_act_gives_one_log_per_post():
    w = world()
    sent = await _merged(w, module(w, moderation=[FORUM], users=[FORUM]))
    assert sorted(sent) == [ForumPost(FORUM, "moderation"), ForumPost(FORUM, "users")]


# --------------------------------------------------------------------------- #
# The posts are not themselves logged
# --------------------------------------------------------------------------- #

async def test_the_life_of_the_log_posts_is_not_logged():
    w = world()
    config = module(w, threads=[FORUM])
    opened = []

    class Service(LogService):
        async def module(self, _guild):
            return config

        async def executor(self, *_a, **_k):
            return None, None

        async def open(self, _guild, event, **_k):
            opened.append(event)

    service = Service(w.bot)
    ours, theirs = Thread(1, w.guild), Thread(2, w.guild, owner_id=5)
    for thread in (ours, theirs):
        thread._members, thread.slowmode_delay, thread.auto_archive_duration = {}, 0, 60
        closed = Thread(thread.id, w.guild, archived=True, owner_id=thread.owner_id)
        closed.slowmode_delay, closed.auto_archive_duration = 0, 60
        await threads_listener.on_thread_create(service, thread)
        await threads_listener.on_thread_update(service, thread, closed)
        await threads_listener.on_thread_update(service, closed, thread)
        if thread is ours:
            assert opened == []
    assert opened == ["thread_create", "thread_archive", "thread_unarchive"]


# --------------------------------------------------------------------------- #
# Permissions and validation
# --------------------------------------------------------------------------- #

def test_a_forum_needs_the_right_to_create_posts_and_to_write_in_them():
    w = world(allowed=("view_channel", "embed_links"))
    keys = LogsModule.channel_requirements({"categories": {"server": {"channel_ids": [FORUM]}}})
    assert channel_missing(w.forum, w.guild.me, keys[FORUM]) == [
        "send_messages", "send_messages_in_threads"]
    text = SimpleNamespace(permissions_for=lambda _m: perms("view_channel"))
    assert channel_missing(text, w.guild.me, keys[FORUM]) == ["send_messages", "embed_links"]


def test_the_error_uses_the_words_of_a_forum():
    w = world(allowed=("view_channel", "embed_links"))
    w.forum._overwrites = []
    error = channel_validation_error(w.forum, w.guild, LogsModule.CHANNEL_PERMISSIONS, "fr")
    assert "Créer des posts" in error and "Envoyer des messages dans les fils" in error
    assert "write_in_posts" not in error


@pytest.mark.parametrize("kind, accepted", [(15, True), (16, False)])
async def test_a_forum_is_a_valid_destination_a_media_channel_is_not(kind, accepted):
    w = world(kind=kind)
    config = LogsModule(w.bot, 1)
    ok, error = await config.validate_config(
        {"categories": {"messages": {"channel_ids": [FORUM]}}})
    assert ok is accepted and bool(error) is not accepted


# --------------------------------------------------------------------------- #
# Texts and panel
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("locale", LOCALES)
def test_the_opening_message_and_the_panel_texts_exist(locale):
    for category in registry.CATEGORIES:
        text = opening_message(category, locale)
        assert text.startswith("### <:") and "[modules" not in text
    root = Path(__file__).resolve().parent.parent
    logs = json.loads((root / "locales" / f"{locale}.json").read_text("utf-8"))["modules"]["logs"]
    assert "{post}" in logs["config"]["channels"]["forum_note"]
    assert "{channel}" in logs["config"]["errors"]["media_channel"]
    assert logs["permissions"]["create_posts"]


def _walk(components):
    yield components
    for component in components:
        yield from _walk(component.get("components", []))


def test_the_panel_offers_forums_and_explains_the_post_only_for_one():
    from modules.configs.logs_config import LogsCategoryView, LogsConfigView

    w = world()
    root = LogsConfigView(w.bot, 1, 2, "fr", module(w, messages=[FORUM]))
    forum = LogsCategoryView(w.bot, 1, "messages", 0, "fr", module(w, messages=[FORUM]))
    empty = LogsCategoryView(w.bot, 1, "messages", 0, "fr", module(w))
    for view in (root, forum, empty):
        selects = [c for row in _walk(view.to_components()) for c in row if c.get("type") == 8]
        assert selects and all(15 in select["channel_types"] for select in selects)
    assert "« Messages »" in str(forum.to_components())
    assert "« Messages »" not in str(empty.to_components())
