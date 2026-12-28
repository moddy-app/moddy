"""Counting (docs/features/COUNTING.md): rules, the game, the milestone roles,
the actions, the config checks, the cards and the /config panel."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from actions import runner
from core.counting import rules as core
from modules.configs.counting_config import CountingConfigView
from modules.counting import CountingModule
from tests.actions.config_fakes import (ADMIN, BOT, GENERAL, GUILD, HIDDEN, MEMBER, ROLE_HIGH,
                                        ROLE_LOW, ctx_for, make_bot, perms)
from utils.counting_views import NO_COLOUR, board_view, count_view
from utils.emojis import TROPHY
from utils.i18n import t

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
ALICE, BOB = 31, 32


def run(coro):
    return asyncio.run(coro)


class Repo:
    """``counting_state`` + ``counting_scores``, in memory."""

    def __init__(self):
        self.states, self.scores = {}, {}

    async def state(self, guild_id):
        await asyncio.sleep(0)   # a real query gives the loop back
        return dict(self.states.get(guild_id) or {"current": 0, "last_user_id": None})

    async def count(self, guild_id, user_id, number):
        self.states[guild_id] = {"current": number, "last_user_id": user_id}
        self.scores[user_id] = self.scores.get(user_id, 0) + 1
        return self.scores[user_id]

    async def set_count(self, guild_id, current):
        self.states[guild_id] = {"current": current, "last_user_id": None}

    async def top(self, guild_id, limit=10):
        ranked = sorted(self.scores.items(), key=lambda kv: (-kv[1], kv[0]))
        return [{"user_id": u, "count": c} for u, c in ranked][:limit]

    async def participants(self, guild_id):
        return len(self.scores)

    async def member(self, guild_id, user_id):
        ranked = [r["user_id"] for r in await self.top(guild_id, limit=1000)]
        return {"count": self.scores.get(user_id, 0),
                "rank": ranked.index(user_id) + 1 if user_id in ranked else None}


class Channel:
    def __init__(self, channel_id=GENERAL):
        self.id = channel_id
        self.send = AsyncMock()


_ids = iter(range(1000, 100000))


def message(content, author=ALICE, channel=None, guild=None, bot=False):
    member = SimpleNamespace(id=author, bot=bot, guild=guild, add_roles=AsyncMock(),
                             colour=discord.Colour(0x123456))
    return SimpleNamespace(id=next(_ids), content=content, author=member, webhook_id=None,
                           channel=channel or Channel(), type=discord.MessageType.default,
                           delete=AsyncMock())


def setup(**config):
    bot = make_bot()
    bot.db.counting = Repo()
    module = CountingModule(bot, GUILD)
    run(module.load_config({"channel_id": GENERAL, **config}))
    return bot, module


def posted(msg):
    """The number Moddy posted again in the message's channel, or None."""
    call = msg.channel.send.await_args
    return card_text(call.kwargs["view"]) if call else None


def card_text(view) -> str:
    return json.dumps(view.to_components(), ensure_ascii=False)


def forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="no"), "missing permissions")


# ------------------------------------------------------------------ rules --

@pytest.mark.parametrize("text, expected", [
    ("1", 1), (" 42 ", 42), ("007", 7), ("", None), ("12!", None), ("1 000", None),
    ("-3", None), ("1.5", None), ("١٢", None), ("²", None), ("9" * 40, None),
    ("hello", None), (None, None)])
def test_only_plain_digits_count(text, expected):
    assert core.parse_number(text) == expected


def test_the_next_number_by_someone_else():
    assert core.is_next(4, BOB, ALICE, 5)
    assert not core.is_next(4, BOB, ALICE, 6)
    assert not core.is_next(4, ALICE, ALICE, 5)
    assert core.is_next(0, None, ALICE, 1)


def test_a_broken_config_is_read_safely():
    settings = core.normalize({"channel_id": "x",
                               "milestones": [{"count": 0, "role_id": 1}, "no",
                                              {"count": 20, "role_id": 2},
                                              {"count": 10, "role_id": 3}]})
    assert settings == {"channel_id": None,
                        "milestones": [{"count": 10, "role_id": 3},
                                       {"count": 20, "role_id": 2}]}
    assert core.normalize(None) == core.default_config()


# ------------------------------------------------------------------- game --

def test_a_right_number_is_deleted_and_posted_again_by_moddy():
    bot, module = setup()
    first, second = message("1", ALICE), message("2", BOB)
    run(module.on_message(first))
    run(module.on_message(second))
    for msg, author, number in ((first, ALICE, 1), (second, BOB, 2)):
        msg.delete.assert_awaited_once()
        assert f"<@{author}>" in posted(msg) and f"`{number}`" in posted(msg)
        assert msg.channel.send.await_args.kwargs["allowed_mentions"].users is False
    assert bot.db.counting.states[GUILD]["current"] == 2
    assert bot.db.counting.scores == {ALICE: 1, BOB: 1}


@pytest.mark.parametrize("content, author", [
    ("7", BOB), ("2", ALICE), ("0", BOB), ("nice one", BOB), ("2!", BOB), ("", BOB)])
def test_everything_else_is_deleted_and_the_count_stays(content, author):
    bot, module = setup()
    run(module.on_message(message("1", ALICE)))
    wrong = message(content, author)
    run(module.on_message(wrong))
    wrong.delete.assert_awaited_once()
    wrong.channel.send.assert_not_awaited()
    assert bot.db.counting.states[GUILD] == {"current": 1, "last_user_id": ALICE}


def test_a_typed_command_is_left_alone():
    bot, module = setup()
    bot.text_commands = SimpleNamespace(is_command=AsyncMock(return_value=True))
    msg = message("!counting")
    run(module.on_message(msg))
    msg.delete.assert_not_awaited()


@pytest.mark.parametrize("msg", [
    message("1", channel=Channel(HIDDEN)), message("1", bot=True),
])
def test_only_members_in_the_counting_channel_count(msg):
    bot, module = setup()
    run(module.on_message(msg))
    assert bot.db.counting.states == {}
    msg.delete.assert_not_awaited()


def test_two_members_sending_the_same_number_at_once():
    bot, module = setup()
    channel = Channel()
    first, second = message("1", ALICE, channel=channel), message("1", BOB, channel=channel)

    async def both():
        await asyncio.gather(module.on_message(first), module.on_message(second))

    run(both())
    channel.send.assert_awaited_once()
    first.delete.assert_awaited_once()
    second.delete.assert_awaited_once()


def test_a_number_that_cannot_be_posted_is_left_in_place():
    bot, module = setup()
    msg = message("1")
    msg.channel.send.side_effect = forbidden()
    run(module.on_message(msg))
    msg.delete.assert_not_awaited()
    assert bot.db.counting.states[GUILD]["current"] == 1


def test_missing_permissions_never_raise():
    bot, module = setup()
    right, wrong = message("1"), message("9", BOB)
    right.delete.side_effect = forbidden()
    wrong.delete.side_effect = forbidden()
    for msg in (right, wrong):
        run(module.on_message(msg))
    assert bot.db.counting.states[GUILD]["current"] == 1


def test_the_server_logs_do_not_hear_of_the_deleted_numbers():
    bot, module = setup()
    logs = SimpleNamespace(service=SimpleNamespace(mute_deletions=lambda ids: muted.extend(ids),
                                                   unmute_deletions=lambda ids: kept.extend(ids)))
    muted, kept = [], []
    bot.get_cog = lambda name: logs if name == "ServerLogs" else None
    right, wrong = message("1"), message("9", BOB)
    wrong.delete.side_effect = forbidden()
    run(module.on_message(right))
    run(module.on_message(wrong))
    assert muted == [right.id, wrong.id]
    assert kept == [wrong.id]   # not deleted: a later deletion is logged


@pytest.mark.parametrize("number, colour, accent, trophy", [
    (5, 0x123456, 0x123456, False), (5, 0, NO_COLOUR, False),
    (200, 0x123456, 0xFEE75C, True)])
def test_the_colour_of_a_number(number, colour, accent, trophy):
    view = count_view("en-US", user_id=ALICE, number=number, colour=colour)
    assert view.to_components()[0]["accent_color"] == accent
    assert (TROPHY in card_text(view)) is trophy


# -------------------------------------------------------------- milestones --

def test_the_role_of_a_milestone_is_given_when_reached():
    bot, module = setup(milestones=[{"count": 2, "role_id": ROLE_LOW}])
    first = message("1", ALICE, guild=bot.guild)
    third = message("3", ALICE, guild=bot.guild)
    for msg in (first, message("2", BOB, guild=bot.guild), third):
        run(module.on_message(msg))
    first.author.add_roles.assert_not_awaited()
    assert third.author.add_roles.await_args.args[0].id == ROLE_LOW


def test_a_role_above_moddy_is_never_tried():
    bot, module = setup(milestones=[{"count": 1, "role_id": ROLE_HIGH}])
    msg = message("1", ALICE, guild=bot.guild)
    run(module.on_message(msg))
    msg.author.add_roles.assert_not_awaited()


# ----------------------------------------------------------------- config --

def counting_bot(*channel_perms):
    """Moddy with these permissions in the channel (Manage Messages included)."""
    bot = make_bot()
    channel = bot.guild.get_channel(GENERAL)
    channel.permissions_for = lambda member: perms(*channel_perms)
    return bot


ENOUGH = ("view_channel", "send_messages", "read_message_history", "use_external_emojis",
          "manage_messages")


def validate(config, bot=None):
    bot = bot or counting_bot(*ENOUGH)
    return run(CountingModule(bot, GUILD).validate_config(config))


def test_a_complete_config_is_accepted():
    assert validate({"channel_id": GENERAL,
                     "milestones": [{"count": 100, "role_id": ROLE_LOW}]}) == (True, None)


@pytest.mark.parametrize("config, key", [
    ({}, "channel_required"),
    ({"channel_id": 12345}, "channel_type"),
    ({"channel_id": GENERAL, "milestones": [{"count": 5, "role_id": ROLE_LOW}] * 2},
     "milestone_duplicate"),
])
def test_a_config_that_cannot_work_is_refused(config, key):
    ok, error = validate(config)
    assert not ok and error == t(f"modules.counting.errors.{key}", locale="en-US")


def test_the_channel_needs_manage_messages():
    bot = counting_bot(*[p for p in ENOUGH if p != "manage_messages"])
    assert validate({"channel_id": GENERAL}, bot)[0] is False
    need = CountingModule.channel_requirements({"channel_id": GENERAL})
    assert "manage_messages" in need[GENERAL]


def test_milestone_roles_need_manage_roles_and_hierarchy():
    config = {"channel_id": GENERAL, "milestones": [{"count": 5, "role_id": ROLE_HIGH}]}
    assert validate(config)[0] is False
    bot = counting_bot(*ENOUGH)
    bot.guild.me.guild_permissions = perms("view_channel")
    ok, error = validate({"channel_id": GENERAL,
                          "milestones": [{"count": 5, "role_id": ROLE_LOW}]}, bot)
    assert not ok and error == t("modules.counting.errors.manage_roles", locale="en-US")


# ---------------------------------------------------------------- actions --

def action_bot():
    bot = make_bot({"counting": {"channel_id": GENERAL}})
    bot.db.counting = Repo()
    run(bot.module_manager.load_guild_modules(GUILD))   # as at startup
    return bot


def test_setting_the_count_needs_manage_server():
    bot = action_bot()
    result = run(runner.run("counting.set_count", ctx_for(bot, MEMBER), {"current": 5}))
    assert result.status == "refused" and bot.db.counting.states == {}

    result = run(runner.run("counting.set_count", ctx_for(bot, ADMIN), {"current": 500}))
    assert result.status == "ok"
    assert bot.db.counting.states[GUILD] == {"current": 500, "last_user_id": None}


def test_anyone_reads_the_board():
    bot = action_bot()
    run(bot.db.counting.count(GUILD, ALICE, 1))
    result = run(runner.run("counting.show", ctx_for(bot, MEMBER), {}))
    assert result.status == "ok" and result.data["next"] == 2
    assert result.data["top"] == [{"member_id": str(ALICE), "count": 1}]
    assert result.native["participants"] == 1


def test_no_board_while_the_module_is_paused():
    bot = make_bot({"counting": {"channel_id": GENERAL, "state": "paused"}})
    bot.db.counting = Repo()
    run(bot.module_manager.load_guild_modules(GUILD))
    assert run(runner.run("counting.show", ctx_for(bot, MEMBER), {})).status == "refused"


# ------------------------------------------------------------------ cards --

@pytest.mark.parametrize("locale", LOCALES)
def test_cards_are_translated_and_complete(locale):
    board = dict(participants=1, user_id=1, now=0, server="Moddev")
    views = [
        count_view(locale, user_id=1, number=7),
        board_view(locale, state={"current": 4}, top=[{"user_id": 1, "count": 3}],
                   member={"count": 3, "rank": 1}, icon_url="https://example.test/i.png",
                   **board),
        board_view(locale, state={"current": 0}, top=[],
                   member={"count": 0, "rank": None}, **board),
    ]
    for view in views:
        text = card_text(view)
        assert "modules.counting" not in text and "commands.counting" not in text
        assert "{" not in "".join(
            item.content for item in view.walk_children()
            if isinstance(item, discord.ui.TextDisplay))


def _flat(tree, prefix=""):
    for key, value in tree.items():
        if isinstance(value, dict):
            yield from _flat(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}", value


@pytest.mark.parametrize("locale", LOCALES)
def test_every_text_exists_with_the_same_placeholders(locale):
    import re

    def load(name):
        data = json.loads((ROOT / "locales" / f"{name}.json").read_text(encoding="utf-8"))
        found = {}
        for section in ("modules", "commands", "actions"):
            found.update(_flat(data[section]["counting"], f"{section}."))
        return {k: sorted(re.findall(r"\{(\w+)\}", v)) for k, v in found.items()}

    assert load(locale) == load("en-US")


# ------------------------------------------------------------------ panel --

def custom_ids(view):
    return {item.custom_id for item in view.walk_children()
            if getattr(item, "custom_id", None)}


def test_the_shell_knows_every_custom_id():
    ids = custom_ids(CountingConfigView())
    for key in ("channel", "add_milestone", "remove_milestone",
                "set_count", "back", "save", "cancel"):
        assert f"moddy:counting:config:{key}" in ids


@pytest.mark.parametrize("locale", LOCALES)
def test_the_panel_fits_and_shows_the_count(locale):
    milestones = [{"count": 10 * i, "role_id": ROLE_LOW} for i in range(1, 11)]
    view = CountingConfigView(SimpleNamespace(), GUILD, ADMIN, locale,
                              {"channel_id": GENERAL, "milestones": milestones},
                              {"current": 42})
    assert len(list(view.walk_children())) <= 40
    text = card_text(view)
    assert "`42`" in text and "modules.counting" not in text
    # Ten milestones: no room for an eleventh.
    add = next(i for i in view.walk_children()
               if getattr(i, "custom_id", "") == "moddy:counting:config:add_milestone")
    assert add.disabled


def test_nothing_to_save_or_set_before_a_channel_is_chosen():
    ids = custom_ids(CountingConfigView(SimpleNamespace(), GUILD, ADMIN, "fr", None))
    assert "moddy:counting:config:set_count" not in ids
    assert "moddy:counting:config:save" not in ids
