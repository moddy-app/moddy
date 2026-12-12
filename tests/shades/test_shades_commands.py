"""/shades block|unblock, the /config blocked-members screen, /mod shades (P1-06)."""

from __future__ import annotations

from types import SimpleNamespace

import discord
import pytest

import config
from cogs import shades_commands as cmd
from modules.configs.shades_blocks_config import ShadesBlocksView, ShadesLiftButton
from serverlogs import registry
from shades import blocks
from shades.config import ShadesConfig
from tests.shades.shade_fakes import ALICE, BOB, GUILD, FakeRepo

MOD = 7


@pytest.fixture(autouse=True)
def switches(monkeypatch):
    monkeypatch.setattr(config, "SHADES_ENABLED", True)
    monkeypatch.setattr(config, "SHADES_GUILD_IDS", [GUILD])
    blocks._memory.clear()


class Response:
    def __init__(self, sink):
        self.sink, self.done = sink, False

    async def send_message(self, **kw):
        self.done = True
        self.sink.append(kw)

    async def defer(self, **kw):
        self.done = True

    def is_done(self):
        return self.done


class Followup:
    def __init__(self, sink):
        self.sink = sink

    async def send(self, *args, **kw):
        self.sink.append(kw)


def text_of(view) -> str:
    out = []

    def walk(item):
        for child in getattr(item, "children", []) or []:
            if isinstance(child, discord.ui.TextDisplay):
                out.append(child.content)
            walk(child)
    walk(view)
    return "\n".join(out)


def make(fake_redis, *, perms=None, settings=ShadesConfig(), enabled=True):
    logs = []
    repo = FakeRepo()
    module = SimpleNamespace(enabled=enabled, settings=settings)

    async def get_module_instance(guild_id, module_id):
        return module

    class Logs:
        async def open(self, guild, event, subject=None, actor=None):
            entry = SimpleNamespace(event=event, lines=[], subject_id=None)
            entry.line = lambda k, v: entry.lines.append((k, v))
            entry.block = lambda k, v: entry.lines.append((k, v))
            entry.actor = lambda a, r=None: entry.lines.append(("reason", r)) if r else None
            return entry

        async def submit(self, guild, entry):
            logs.append(entry)

    fake_redis.values[blocks.LOADED_KEY] = "1"
    bot = SimpleNamespace(redis=fake_redis, db=SimpleNamespace(shades=repo),
                          module_manager=SimpleNamespace(get_module_instance=get_module_instance),
                          get_cog=lambda name: SimpleNamespace(service=Logs()),
                          spawn=lambda c, name=None: c.close())
    sink = []
    user = SimpleNamespace(id=MOD, mention=f"<@{MOD}>",
                           guild_permissions=perms or discord.Permissions(moderate_members=True))
    guild = SimpleNamespace(id=GUILD, name="Srv")
    interaction = SimpleNamespace(client=bot, guild=guild, guild_id=GUILD, user=user,
                                  locale=discord.Locale.french, response=Response(sink),
                                  followup=Followup(sink))
    return bot, interaction, sink, logs


def member(uid=ALICE, bot=False):
    return SimpleNamespace(id=uid, bot=bot, mention=f"<@{uid}>")


async def test_block_then_unblock_with_server_logs(fake_redis):
    bot, inter, sink, logs = make(fake_redis)
    await cmd.shades_block.callback(inter, member(), "2h", "spam")
    assert await blocks.is_blocked(ALICE, GUILD, bot=bot)
    row = bot.db.shades.blocks[0]
    assert (row["source"], row["author_id"], row["reason"]) == ("guild", MOD, "spam")
    assert "2 h" in text_of(sink[-1]["view"])
    assert logs[-1].event == "member_blocked" and ("reason", "spam") in logs[-1].lines

    inter.response = Response(sink)
    await cmd.shades_unblock.callback(inter, member())
    assert not await blocks.is_blocked(ALICE, GUILD, bot=bot)
    assert logs[-1].event == "member_unblocked"


async def test_permission_from_the_config_is_checked(fake_redis):
    settings = ShadesConfig(block_permission="manage_messages")
    bot, inter, sink, logs = make(fake_redis, settings=settings,
                                  perms=discord.Permissions(moderate_members=True))
    await cmd.shades_block.callback(inter, member(), None, None)
    assert bot.db.shades.blocks == [] and sink and logs == []
    bot, inter, sink, logs = make(fake_redis, settings=settings,
                                  perms=discord.Permissions(manage_messages=True))
    await cmd.shades_block.callback(inter, member(), None, None)
    assert len(bot.db.shades.blocks) == 1 and bot.db.shades.blocks[0]["expires_at"] is None


async def test_unavailable_outside_test_servers(fake_redis, monkeypatch):
    monkeypatch.setattr(config, "SHADES_GUILD_IDS", [])
    bot, inter, sink, logs = make(fake_redis)
    await cmd.shades_block.callback(inter, member(), None, None)
    assert bot.db.shades.blocks == [] and "Shades" in text_of(sink[0]["view"])


async def test_bad_duration_and_bots_are_refused(fake_redis):
    bot, inter, sink, _ = make(fake_redis)
    await cmd.shades_block.callback(inter, member(), "n'importe quoi", None)
    inter.response = Response(sink)
    await cmd.shades_block.callback(inter, member(BOB, bot=True), None, None)
    assert bot.db.shades.blocks == [] and len(sink) == 2


async def test_a_server_cannot_lift_a_team_block(fake_redis):
    bot, inter, sink, logs = make(fake_redis)
    await blocks.block(bot, user_id=ALICE, guild_id=None, source="team", author_id=9)
    await cmd.shades_unblock.callback(inter, member())
    assert await blocks.is_blocked(ALICE, GUILD, bot=bot)
    assert "équipe Moddy" in text_of(sink[-1]["view"]) and logs == []


async def test_config_screen_lists_blocks_with_persistent_lift_buttons(fake_redis):
    bot, inter, sink, logs = make(fake_redis)
    await blocks.block(bot, user_id=ALICE, guild_id=GUILD, source="auto", level="serious",
                       duration_s=3600)
    await blocks.block(bot, user_id=None or BOB, guild_id=None, source="team", author_id=9)
    view = await ShadesBlocksView.build(bot, GUILD, "fr")
    ids = [c.custom_id for c in view.walk_children() if hasattr(c, "custom_id")]
    assert f"moddy:shades:block:{ALICE}:lift" in ids
    assert all(str(BOB) not in i for i in ids)                         # team blocks not listed
    assert "automatique" in text_of(view)


async def test_lift_button_rebuilds_from_its_custom_id(fake_redis):
    item = discord.ui.Button(custom_id=f"moddy:shades:block:{ALICE}:lift")
    match = ShadesLiftButton.__discord_ui_compiled_template__.fullmatch(item.custom_id)
    rebuilt = await ShadesLiftButton.from_custom_id(None, item, match)
    assert rebuilt.user_id == ALICE


def test_server_log_category_and_events():
    assert "shades" in registry.CATEGORIES
    assert {"shades.member_blocked", "shades.member_unblocked"} <= set(registry.EVENTS)
    assert registry.EVENTS["shades.member_blocked"].kind == registry.KIND_MODERATION


def test_group_is_published_only_with_the_module():
    published = {}
    bot = SimpleNamespace(register_module_commands=lambda mid, cmds: published.update({mid: cmds}),
                          add_cog=None)
    bot.register_module_commands("shades", [cmd.shades_group])
    assert published["shades"][0].name == "shades"
    assert {c.name for c in cmd.shades_group.commands} == {"block", "unblock", "memory"}
    assert cmd.shades_group.guild_only


# --------------------------------------------------------------------------- #
# /mod shades
# --------------------------------------------------------------------------- #

class Ctx:
    def __init__(self, bot, **opts):
        self.bot, self.opts, self.sent = bot, opts, []
        self.locale = "en-US"
        self.author = SimpleNamespace(id=9)

    def opt(self, name):
        return self.opts.get(name)

    async def send(self, **kw):
        self.sent.append(kw)


class Notifications:
    def __init__(self):
        self.sent = []

    async def send_dm(self, user, **kw):
        self.sent.append((user.id, kw))
        return SimpleNamespace(delivered=True)


async def test_staff_block_unblock_suspend_unsuspend(fake_redis, monkeypatch):
    from staff.commands.mod.shades.block import ShadesBlockCommand
    from staff.commands.mod.shades.suspend import ShadesSuspendCommand
    from staff.commands.mod.shades.unblock import ShadesUnblockCommand
    from staff.commands.mod.shades.unsuspend import ShadesUnsuspendCommand
    import utils.guild_language as gl

    async def locale(bot, guild):
        return "fr"
    monkeypatch.setattr(gl, "guild_locale", locale)

    repo = FakeRepo()
    fake_redis.values[blocks.LOADED_KEY] = "1"
    owner = SimpleNamespace(id=1, bot=False)
    admin = SimpleNamespace(id=2, bot=False, guild_permissions=discord.Permissions(administrator=True))
    guild = SimpleNamespace(id=GUILD, name="Srv", owner=owner, members=[owner, admin])
    notes = Notifications()
    bot = SimpleNamespace(redis=fake_redis, db=SimpleNamespace(shades=repo), notifications=notes,
                          get_guild=lambda gid: guild if gid == GUILD else None,
                          spawn=lambda c, name=None: c.close())

    await ShadesBlockCommand(bot).execute(Ctx(bot, user=str(ALICE), duration="24h"))
    assert repo.blocks[0]["guild_id"] is None and repo.blocks[0]["source"] == "team"
    assert await blocks.is_blocked(ALICE, 555, bot=bot)
    await ShadesUnblockCommand(bot).execute(Ctx(bot, user=str(ALICE)))
    assert not await blocks.is_blocked(ALICE, 555, bot=bot)

    ctx = Ctx(bot, guild=str(GUILD), reason="abuse")
    await ShadesSuspendCommand(bot).execute(ctx)
    assert await blocks.is_guild_suspended(GUILD, bot=bot)
    assert [uid for uid, _ in notes.sent] == [1, 2]
    source = notes.sent[0][1]["source"]
    assert source.is_official and source.service_id == "moddy_team"
    await ShadesUnsuspendCommand(bot).execute(Ctx(bot, guild=str(GUILD)))
    assert not await blocks.is_guild_suspended(GUILD, bot=bot)
    assert len(notes.sent) == 4


def test_staff_permission_node_exists():
    from staff.commands.mod.shades._shared import PERMISSION
    from utils.staff_role_permissions import MODERATOR_PERMISSIONS

    assert PERMISSION in MODERATOR_PERMISSIONS
