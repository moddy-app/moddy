"""shades/privacy.py + /preferences → Shades (P1-07, PLAN §9.7)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord
import pytest

import config
from shades import conversations as conv
from shades import perception, privacy
from tests.shades.shade_fakes import ALICE, BOB, CHANNEL, GUILD, FakeRepo, perceived
from utils.errors import NotYours


@pytest.fixture(autouse=True)
def switches(monkeypatch):
    monkeypatch.setattr(config, "SHADES_ENABLED", True)
    monkeypatch.setattr(config, "SHADES_GUILD_IDS", [GUILD])
    privacy._memory.clear()
    yield
    privacy._memory.clear()


def make(redis, repo=None):
    spawned = []

    def spawn(coro, name=None):
        spawned.append(name)
        coro.close()

    bot = SimpleNamespace(redis=redis, db=SimpleNamespace(shades=repo or FakeRepo()),
                          spawn=spawn, spawned=spawned, guilds=[SimpleNamespace(id=GUILD)])
    if isinstance(getattr(redis, "values", None), dict):
        redis.values[privacy.LOADED_KEY] = "1"
    return bot


async def fill(redis):
    for i, author in enumerate((ALICE, BOB, ALICE)):
        await perception.push(redis, perceived(100 + i, f"msg {i}", author_id=author))


async def test_opt_out_here_and_everywhere(fake_redis):
    bot = make(fake_redis)
    assert not await privacy.is_opted_out(ALICE, GUILD, bot=bot)
    assert (await privacy.opt_out(bot, ALICE, GUILD)).ok
    assert await privacy.is_opted_out(ALICE, GUILD, bot=bot)
    assert not await privacy.is_opted_out(ALICE, 555, bot=bot)
    assert not await privacy.is_opted_out(BOB, GUILD, bot=bot)
    await privacy.opt_out(bot, BOB, privacy.GLOBAL)
    assert await privacy.is_opted_out(BOB, 555, bot=bot)
    assert (ALICE, GUILD) in bot.db.shades.privacy and (BOB, 0) in bot.db.shades.privacy


async def test_opt_out_removes_the_member_from_rings_and_conversations(fake_redis):
    bot = make(fake_redis)
    await fill(fake_redis)
    c, _ = await conv.start_or_resume(fake_redis, guild_id=GUILD, channel_id=CHANNEL,
                                      participants=[ALICE, BOB])
    result = await privacy.opt_out(bot, ALICE, GUILD)
    assert result.ring_removed == 2
    left = await perception.recent(fake_redis, CHANNEL)
    assert [m.author_id for m in left] == [BOB]
    again = await conv.get(fake_redis, CHANNEL, c.id)
    assert ALICE not in again.participants and BOB in again.participants


async def test_alone_in_a_conversation_it_is_deleted(fake_redis):
    c, _ = await conv.start_or_resume(fake_redis, guild_id=GUILD, channel_id=CHANNEL,
                                      participants=[ALICE])
    await perception.push(fake_redis, perceived(100, "x"))
    await privacy.opt_out(make(fake_redis), ALICE, privacy.GLOBAL)
    assert await conv.get(fake_redis, CHANNEL, c.id) is None


async def test_perception_ignores_an_opted_out_member(fake_redis, monkeypatch):
    from staff.framework import routing
    from tests.shades.test_cog_filters import make_bot as cog_bot, message
    from cogs.shades import ShadesListener
    from utils import staff_permissions as sp
    from utils.staff_permissions import StaffPermissionManager

    monkeypatch.setattr(config, "SHADES_GUILD_IDS", [111])
    monkeypatch.setattr(sp, "staff_permissions", StaffPermissionManager(None))
    routing._staff_cache.clear()
    bot = cog_bot(fake_redis)
    await fake_redis.sadd(privacy.optout_key(111), "42")
    assert await ShadesListener(bot).handle_message(message("Moddy, salut")) == "opted_out"
    assert not fake_redis.lists                                    # nothing stored


async def test_cache_rebuilt_after_a_flush_without_sql_per_message(fake_redis):
    repo = FakeRepo()
    repo.privacy.add((ALICE, 0))
    bot = make(fake_redis, repo)
    fake_redis.values.clear()                                      # Redis flushed
    calls = []
    original = repo.opted_out_scopes

    async def counted(uid):
        calls.append(uid)
        return await original(uid)

    repo.opted_out_scopes = counted
    assert await privacy.is_opted_out(ALICE, GUILD, bot=bot)       # memory + DB meanwhile
    assert await privacy.is_opted_out(ALICE, GUILD, bot=bot)
    assert calls == [ALICE]                                        # once, then memoised
    assert bot.spawned == ["shades-optout-warm"]
    assert await privacy.warm_cache(bot)
    assert "42" in fake_redis.sets[privacy.optout_key(privacy.GLOBAL)]


async def test_database_error_while_cold_protects_the_member(fake_redis):
    bot = make(fake_redis, FakeRepo(fail=True))
    fake_redis.values.clear()
    assert await privacy.is_opted_out(ALICE, GUILD, bot=bot)


async def test_redis_down_never_queries_the_database(broken_redis):
    class Exploding:
        def __getattr__(self, name):
            raise AssertionError("SQL on the hot path")

    bot = SimpleNamespace(redis=broken_redis, db=SimpleNamespace(shades=Exploding()),
                          spawn=lambda c, name=None: c.close())
    assert not await privacy.is_opted_out(ALICE, GUILD, bot=bot)


async def test_opt_in(fake_redis):
    bot = make(fake_redis)
    await privacy.opt_out(bot, ALICE, privacy.GLOBAL)
    assert (await privacy.opt_in(bot, ALICE, privacy.GLOBAL)).ok
    assert not await privacy.is_opted_out(ALICE, GUILD, bot=bot)


async def test_erasure_deletes_turns_and_keeps_security_records(fake_redis):
    repo = FakeRepo()
    now = datetime.now(timezone.utc)
    repo.turns += [dict(requester_id=ALICE, participants=[ALICE], expires_at=now),
                   dict(requester_id=BOB, participants=[BOB, ALICE], expires_at=now),
                   dict(requester_id=BOB, participants=[BOB], expires_at=now)]
    repo.attempts += [dict(user_id=ALICE, level="insistent", expires_at=now),
                      dict(user_id=ALICE, level="severe", expires_at=now)]
    await repo.add_block(user_id=ALICE, guild_id=None, source="team", author_id=9)
    bot = make(fake_redis, repo)
    await fill(fake_redis)
    result = await privacy.erase_my_data(bot, ALICE)
    assert result.ok and result.turns == 2 and result.attempts == 1
    assert [t["requester_id"] for t in repo.turns] == [BOB]
    assert [a["level"] for a in repo.attempts] == ["severe"]       # kept (security)
    assert result.kept_blocks == 1 and len(repo.blocks) == 1
    assert result.ring_removed == 2


async def test_erasure_extension_point(fake_redis):
    seen = []

    async def eraser(bot, user_id):
        seen.append(user_id)
        return {"notes": 3}

    privacy.register_eraser("memory", eraser)
    try:
        result = await privacy.erase_my_data(make(fake_redis), ALICE)
    finally:
        privacy.ERASERS.pop("memory")
    assert seen == [ALICE] and result.extra["memory"] == {"notes": 3}
    # P1-09: the telemetry queue registers its own eraser (content of queued traces).
    assert set(result.extra) <= {"memory", "telemetry", "archives"}  # P2-20 archives


async def test_without_database(fake_redis):
    bot = SimpleNamespace(redis=fake_redis, db=None)
    assert (await privacy.opt_out(bot, ALICE, GUILD)).error == "no_database"
    assert (await privacy.erase_my_data(bot, ALICE)).error == "no_database"


# --------------------------------------------------------------------------- #
# /preferences → Shades
# --------------------------------------------------------------------------- #

class Response:
    def __init__(self):
        self.done = False

    async def defer(self, **kw):
        self.done = True

    def is_done(self):
        return self.done


def interaction(bot, user_id=ALICE, guild_id=GUILD):
    edits = []

    async def edit_original_response(**kw):
        edits.append(kw)

    return SimpleNamespace(client=bot, user=SimpleNamespace(id=user_id), guild_id=guild_id,
                           locale=discord.Locale.french, response=Response(),
                           edit_original_response=edit_original_response, edits=edits)


def text_of(view):
    out = []

    def walk(item):
        for child in getattr(item, "children", []) or []:
            if isinstance(child, discord.ui.TextDisplay):
                out.append(child.content)
            walk(child)
    walk(view)
    return "\n".join(out)


def pref_bot(fake_redis):
    bot = make(fake_redis)

    async def get_user(uid):
        return {"data": {}}

    bot.db.get_user = get_user
    return bot


async def test_preferences_shades_page_and_choice(fake_redis):
    from cogs.preferences import PreferencesView
    from utils.shades_privacy_views import ShadesReadSelect

    bot = pref_bot(fake_redis)
    view = await PreferencesView.build(bot, ALICE, "fr", {}, page="shades", guild_id=GUILD)
    ids = [c.custom_id for c in view.walk_children() if getattr(c, "custom_id", None)]
    assert f"moddy:pref:shades:read:{ALICE}:{GUILD}" in ids
    assert f"moddy:shades:erase:{ALICE}:ask" in ids

    select = ShadesReadSelect(ALICE, GUILD, locale="fr")
    select.item._values = ["guild"]
    inter = interaction(bot)
    await select.callback(inter)
    assert await privacy.is_opted_out(ALICE, GUILD, bot=bot)
    select.item._values = ["read"]
    await select.callback(interaction(bot))
    assert not await privacy.is_opted_out(ALICE, GUILD, bot=bot)


async def test_only_the_owner_can_click(fake_redis, monkeypatch):
    from utils import shades_privacy_views as views

    reported = []

    async def report(inter, error, name):
        reported.append(type(error))

    import cogs.error_handler as handler
    monkeypatch.setattr(handler, "report_component_error", report)
    bot = pref_bot(fake_redis)
    await fill(fake_redis)
    confirm = views.ShadesEraseButton(ALICE, "confirm")
    await confirm.callback(interaction(bot, user_id=BOB))
    assert reported == [NotYours]
    assert len(await perception.recent(fake_redis, CHANNEL)) == 3   # nothing erased
    select = views.ShadesReadSelect(ALICE, GUILD)
    select.item._values = ["global"]
    await select.callback(interaction(bot, user_id=BOB))
    assert reported == [NotYours, NotYours] and not bot.db.shades.privacy


async def test_erase_flow_ask_confirm(fake_redis):
    from utils import shades_privacy_views as views

    bot = pref_bot(fake_redis)
    await fill(fake_redis)
    ask = interaction(bot)
    await views.ShadesEraseButton(ALICE, "ask").callback(ask)
    page = ask.edits[-1]["view"]
    ids = [c.custom_id for c in page.walk_children() if getattr(c, "custom_id", None)]
    assert f"moddy:shades:erase:{ALICE}:confirm" in ids and f"moddy:shades:erase:{ALICE}:cancel" in ids
    assert any(getattr(c, "url", None) for c in page.walk_children())   # support link
    done = interaction(bot)
    await views.ShadesEraseButton(ALICE, "confirm").callback(done)
    assert [m.author_id for m in await perception.recent(fake_redis, CHANNEL)] == [BOB]
    assert "`2`" in text_of(done.edits[-1]["view"])


async def test_dynamic_items_rebuild_from_custom_id():
    from utils import shades_privacy_views as views

    for cls, cid in ((views.ShadesReadSelect, f"moddy:pref:shades:read:{ALICE}:0"),
                     (views.ShadesEraseButton, f"moddy:shades:erase:{ALICE}:confirm")):
        match = cls.__discord_ui_compiled_template__.fullmatch(cid)
        inter = SimpleNamespace(locale=discord.Locale.french, user=SimpleNamespace(id=ALICE))
        item = await cls.from_custom_id(inter, discord.ui.Button(custom_id=cid), match)
        assert item.owner_id == ALICE


def test_home_shows_the_shades_button_only_while_shades_runs(monkeypatch):
    from cogs.preferences import PreferencesView

    def ids(view):
        return [c.custom_id for c in view.walk_children() if getattr(c, "custom_id", None)]

    assert f"moddy:pref:manage:shades:{ALICE}" in ids(PreferencesView(None, ALICE, "fr", {}))
    monkeypatch.setattr(config, "SHADES_ENABLED", False)
    assert f"moddy:pref:manage:shades:{ALICE}" not in ids(PreferencesView(None, ALICE, "fr", {}))
