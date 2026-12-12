"""P2-03 §7: "active la bienvenue dans #accueil avec ce message" in a real
shade turn configures the module as ``/config`` would, with a trace and a diff.
"""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from modules.module_manager import ModuleManager
from services import module_config_actions as mca
from tests.actions.config_fakes import BOT_PERMS, FakeDB, FakeMember, FakeRole, Text, perms
from tests.shades.shade_fakes import ALICE, BOB, GUILD, FakeLLM, call_shade, drain, perceived, response
from tests.shades.test_brain_actions import bot_with, call, tool_messages

ACCUEIL = 555555555555555555


def offered(llm):
    return {t.name for t in llm.by_role("turn")[0].tools}


def configurable_server(bot):
    """The shade's test server, with the real module manager and #accueil."""
    guild = bot.guild
    guild.owner_id = 1
    guild.me = FakeMember(999, position=50)
    guild.me.guild_permissions = BOT_PERMS
    members = {ALICE: FakeMember(ALICE, keys=("manage_guild",), position=10),
               BOB: FakeMember(BOB, position=1)}
    accueil = Text(ACCUEIL, BOT_PERMS, guild)
    channels = {ACCUEIL: accueil, bot.channel.id: bot.channel}
    guild.get_member = members.get
    guild.get_role = lambda rid: None
    guild.get_channel = channels.get
    guild.get_channel_or_thread = channels.get
    guild.channels = [accueil]
    guild.default_role = FakeRole(GUILD, 0)
    db = FakeDB()
    bot.db.get_guild, bot.db.update_guild_data = db.get_guild, db.update_guild_data
    bot.stored = db.modules
    shades_module = bot.module_manager.active_modules[GUILD]["shades"]
    manager = ModuleManager(bot)
    for item in mca.CONFIGURABLE:
        manager.register_module(getattr(importlib.import_module(item.import_path),
                                        item.class_name))
    manager._blocked_as_new_module = AsyncMock(return_value=None)
    manager.active_modules[GUILD] = {"shades": shades_module}
    bot.module_manager = manager
    bot.module_slash_commands = {}
    bot.resync_module_commands = AsyncMock()
    return manager


REQUEST = "Moddy, active la bienvenue dans #accueil avec ce message : Bienvenue {user} sur {server} !"


async def test_enable_the_welcome_in_accueil_with_this_message(fake_redis):
    llm = FakeLLM(turn=[response("", tool_calls=[call(
        "welcome_channel__configure",
        messages=[{"channel_id": ACCUEIL, "message": "Bienvenue {user} sur {server} !"}])]),
        "je te laisse confirmer, la bienvenue partira dans #accueil"])
    bot = bot_with(fake_redis, llm)
    manager = configurable_server(bot)
    bot.channel.send = AsyncMock(return_value=SimpleNamespace(id=7002))

    decision = await call_shade(bot, perceived(100, REQUEST))
    await drain(bot)

    assert "welcome_channel__configure" in offered(llm)
    result = tool_messages(llm)[0]
    # A shade's change to a module always waits for the requester's click:
    # the card names the module, so a wrong tool is caught before it runs.
    assert result["status"] == "pending", result
    assert "welcome_channel" not in bot.stored
    from actions import runner
    from actions.spec import ActionContext, Actor

    run_id = bot.db.actions.runs[-1]["id"]
    alice = bot.guild.get_member(ALICE)
    click = ActionContext(bot=bot, guild=bot.guild, channel=bot.channel,
                          actor=Actor(surface="button", member=alice, user_id=ALICE))
    resolution = await runner.resume(run_id, click, kind=runner.CONFIRMATION)
    await drain(bot)
    assert resolution.result.ok, resolution.result
    assert resolution.result.data["summary"] == "Changed welcome_channel: messages: 1 added."
    stored = bot.stored["welcome_channel"]
    entry = stored["messages"][0]
    assert entry["channel_id"] == ACCUEIL and entry["message"] == "Bienvenue {user} sur {server} !"
    assert entry["created_by"] == ALICE and entry["id"].startswith("wm_")
    module = manager.active_modules[GUILD]["welcome_channel"]
    assert module.enabled and module.messages[0]["channel_id"] == ACCUEIL   # live, like /config
    # Moderated as a shade text (P1-06), then traced.
    assert "Bienvenue {user} sur {server} !" in llm.moderated
    run = bot.db.actions.runs[-1]
    assert run["action_id"] == "welcome_channel.configure" and run["via_shade"] == "moddy"
    assert run["snapshot"]["before"] is None and run["snapshot"]["after"] == stored
    assert decision["text"] == "je te laisse confirmer, la bienvenue partira dans #accueil"


async def test_a_member_without_manage_server_only_gets_an_approval_request(fake_redis):
    llm = FakeLLM(turn=[response("", tool_calls=[call(
        "welcome_channel__configure",
        messages=[{"channel_id": ACCUEIL, "message": "Salut {user}"}])]),
        "j'ai demandé à quelqu'un qui a les droits"])
    bot = bot_with(fake_redis, llm)
    configurable_server(bot)
    bot.channel.send = AsyncMock(return_value=SimpleNamespace(id=7001))

    await call_shade(bot, perceived(100, "Moddy, active la bienvenue dans #accueil",
                                    author_id=BOB, author_name="Bob"))
    result = tool_messages(llm)[0]
    assert result["status"] == "pending" and result["data"]["pending"] == "approval", result
    assert "welcome_channel" not in bot.stored                 # nothing configured
