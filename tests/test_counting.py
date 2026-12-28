"""Counting (docs/features/COUNTING.md): rules, the game, the milestone roles,
the goal, the weekly role, the gains, the actions, the config checks, the cards
and the /config panel."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from actions import runner
from config import COLORS
from core.counting import rules as core
from modules.configs.counting_config import CountingConfigView
from modules.counting import CountingModule
from tests.actions.config_fakes import (ADMIN, BOT, GENERAL, GUILD, HIDDEN, MEMBER, ROLE_HIGH,
                                        ROLE_LOW, ctx_for, make_bot, perms)
from utils.counting_views import (CountingBoardView, board_view, count_view, member_view,
                                  week_winner_view)
from utils.emojis import FLAG, TROPHY
from utils.i18n import t

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
ALICE, BOB = 31, 32
THIS_WEEK = core.week_start()
LAST_WEEK = THIS_WEEK - timedelta(days=7)


def run(coro):
    return asyncio.run(coro)


def _ranked(scores):
    return [{"user_id": u, "count": c}
            for u, c in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))]


def _place(scores, user_id):
    ranked = [r["user_id"] for r in _ranked(scores)]
    return {"count": scores.get(user_id, 0),
            "rank": ranked.index(user_id) + 1 if user_id in ranked else None}


class Repo:
    """``counting_state``, ``counting_scores`` and ``counting_weekly``, in memory."""

    def __init__(self):
        self.states, self.all_time, self.weeks = {}, {}, {}

    async def state(self, guild_id):
        await asyncio.sleep(0)   # a real query gives the loop back
        return {"current": 0, "last_user_id": None, "week_awarded": None,
                "week_winner_id": None, **(self.states.get(guild_id) or {})}

    async def count(self, guild_id, user_id, number, week):
        self.states.setdefault(guild_id, {}).update(current=number, last_user_id=user_id)
        week_scores = self.weeks.setdefault(week, {})
        week_scores[user_id] = week_scores.get(user_id, 0) + 1
        self.all_time[user_id] = self.all_time.get(user_id, 0) + 1
        return self.all_time[user_id]

    async def set_count(self, guild_id, current):
        self.states.setdefault(guild_id, {}).update(current=current, last_user_id=None)

    async def top(self, guild_id, limit=10):
        return _ranked(self.all_time)[:limit]

    async def participants(self, guild_id):
        return len(self.all_time)

    async def member(self, guild_id, user_id):
        return _place(self.all_time, user_id)

    async def week_top(self, guild_id, week, limit=10):
        return _ranked(self.weeks.get(week, {}))[:limit]

    async def week_participants(self, guild_id, week):
        return len(self.weeks.get(week, {}))

    async def week_member(self, guild_id, user_id, week):
        return _place(self.weeks.get(week, {}), user_id)

    async def scores(self, guild_id):
        return dict(self.all_time)

    async def claim_week(self, guild_id, week, winner_id):
        state = self.states.setdefault(guild_id, {})
        if state.get("week_awarded") and state["week_awarded"] >= week:
            return False
        state.update(week_awarded=week, week_winner_id=winner_id)
        return True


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
                                       {"count": 20, "role_id": 2}],
                        "goal": None, "weekly_role_id": None}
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
    assert bot.db.counting.all_time == {ALICE: 1, BOB: 1}
    assert bot.db.counting.weeks[THIS_WEEK] == {ALICE: 1, BOB: 1}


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
    assert bot.db.counting.all_time == {ALICE: 1}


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


@pytest.mark.parametrize("number, goal, accent, icon", [
    (5, None, "primary", None), (200, None, "warning", TROPHY),
    (200, 200, "success", FLAG), (5, 200, "primary", None)])
def test_the_look_of_a_number(number, goal, accent, icon):
    view = count_view("en-US", user_id=ALICE, number=number, goal=goal)
    assert view.to_components()[0]["accent_color"] == COLORS[accent]
    assert f"`{number}`" in card_text(view)
    assert (TROPHY in card_text(view)) is (icon == TROPHY)
    assert (FLAG in card_text(view)) is (icon == FLAG)


# ------------------------------------------------------------------- gains --

def test_each_right_number_is_an_activity_for_levels_and_economy():
    bot, module = setup()
    bot.activity_rewards = SimpleNamespace(emit=AsyncMock())
    run(module.on_message(message("1", ALICE, guild=bot.guild)))
    run(module.on_message(message("9", BOB, guild=bot.guild)))   # wrong: nothing
    bot.activity_rewards.emit.assert_awaited_once()
    event = bot.activity_rewards.emit.await_args.args[0]
    assert (event.source, event.member.id, event.message) == ("counting", ALICE, None)


def test_the_counting_gain_is_off_until_a_server_sets_it():
    from core.activity.sources import SOURCES, is_on, normalize
    from modules.economy import DEFAULT_AMOUNTS as ECONOMY
    from modules.levels import DEFAULT_AMOUNTS as LEVELS

    assert SOURCES["counting"].module == "counting"
    for defaults in (ECONOMY, LEVELS):
        assert not is_on("counting", normalize({}, defaults)["counting"])


# ------------------------------------------------------------------- goal --

def test_a_goal_is_read_safely():
    assert core.normalize({"goal": 100})["goal"] == 100
    for bad in (0, -5, "x", True, core.MAX_COUNT + 1):
        assert core.normalize({"goal": bad})["goal"] is None


def test_the_number_that_reaches_the_goal_says_so():
    bot, module = setup(goal=2)
    run(module.on_message(message("1", ALICE)))
    second = message("2", BOB)
    run(module.on_message(second))
    assert FLAG in posted(second)


# -------------------------------------------------------------------- week --

def test_a_week_starts_on_monday_utc():
    assert core.week_start(datetime(2027, 1, 3, 23, 59, tzinfo=timezone.utc)) == date(2026, 12, 28)
    assert core.week_start(datetime(2027, 1, 4, 0, 0, tzinfo=timezone.utc)) == date(2027, 1, 4)


class Members:
    def __init__(self, bot, *ids):
        self.found = {i: SimpleNamespace(id=i, bot=False, add_roles=AsyncMock(),
                                         remove_roles=AsyncMock()) for i in ids}
        bot.guild.get_member = lambda i: self.found.get(i)
        bot.guild.fetch_member = AsyncMock(side_effect=discord.NotFound(
            SimpleNamespace(status=404, reason="no"), "unknown member"))


def weekly_setup(**config):
    bot, module = setup(weekly_role_id=ROLE_LOW, **config)
    bot.get_guild = lambda guild_id: bot.guild
    members = Members(bot, ALICE, BOB)
    channel = bot.guild.get_channel(GENERAL)
    channel.send = AsyncMock()
    return bot, module, members.found, channel


def test_last_weeks_best_counter_gets_the_role_once():
    bot, module, members, channel = weekly_setup()
    bot.db.counting.weeks[LAST_WEEK] = {ALICE: 3, BOB: 9}
    bot.db.counting.states[GUILD] = {"week_winner_id": ALICE}
    run(module.award_week())
    run(module.award_week())
    members[BOB].add_roles.assert_awaited_once()
    members[ALICE].remove_roles.assert_awaited_once()
    channel.send.assert_awaited_once()
    text = card_text(channel.send.await_args.kwargs["view"])
    assert f"<@{BOB}>" in text and f"<@&{ROLE_LOW}>" in text and "`9`" in text


def test_a_winner_who_left_gives_the_place_to_the_next():
    bot, module, members, channel = weekly_setup()
    bot.db.counting.weeks[LAST_WEEK] = {999: 50, ALICE: 3}
    run(module.award_week())
    members[ALICE].add_roles.assert_awaited_once()


def test_a_refused_role_is_not_announced_as_given():
    bot, module, members, channel = weekly_setup()
    bot.db.counting.weeks[LAST_WEEK] = {ALICE: 3}
    members[ALICE].add_roles.side_effect = forbidden()
    run(module.award_week())
    assert f"<@&{ROLE_LOW}>" not in card_text(channel.send.await_args.kwargs["view"])


def test_nothing_is_claimed_while_the_role_cannot_be_given():
    bot, module, members, channel = weekly_setup()
    bot.db.counting.weeks[LAST_WEEK] = {ALICE: 3}
    bot.guild.me.guild_permissions = perms("view_channel")
    run(module.award_week())
    assert bot.db.counting.states == {}
    channel.send.assert_not_awaited()


def test_a_week_without_a_number_takes_the_role_back():
    bot, module, members, channel = weekly_setup()
    bot.db.counting.states[GUILD] = {"week_winner_id": ALICE}
    run(module.award_week())
    members[ALICE].remove_roles.assert_awaited_once()
    channel.send.assert_not_awaited()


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
    ({"channel_id": GENERAL, "weekly_role_id": ROLE_LOW,
      "milestones": [{"count": 5, "role_id": ROLE_LOW}]}, "weekly_role_milestone"),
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
    run(bot.db.counting.count(GUILD, ALICE, 1, THIS_WEEK))
    result = run(runner.run("counting.show", ctx_for(bot, MEMBER), {}))
    assert result.status == "ok" and result.data["next"] == 2
    assert result.data["top"] == [{"member_id": str(ALICE), "count": 1}]
    assert result.native["participants"] == 1


def test_the_week_and_one_member_can_be_read():
    bot = action_bot()
    run(bot.db.counting.count(GUILD, ALICE, 1, LAST_WEEK))
    run(bot.db.counting.count(GUILD, BOB, 2, THIS_WEEK))
    week = run(runner.run("counting.show", ctx_for(bot, MEMBER), {"period": "week"}))
    assert week.data["top"] == [{"member_id": str(BOB), "count": 1}]
    alice = run(runner.run("counting.show", ctx_for(bot, MEMBER), {"member_id": ALICE}))
    assert (alice.data["member_count"], alice.data["member_week_count"]) == (1, 0)


def test_no_board_while_the_module_is_paused():
    bot = make_bot({"counting": {"channel_id": GENERAL, "state": "paused"}})
    bot.db.counting = Repo()
    run(bot.module_manager.load_guild_modules(GUILD))
    assert run(runner.run("counting.show", ctx_for(bot, MEMBER), {})).status == "refused"


# ------------------------------------------------------------------ cards --

def board(period="total", goal=None, top=True, current=4):
    return {"period": period, "state": {"current": current}, "week": THIS_WEEK,
            "top": [{"user_id": 1, "count": 3}] if top else [], "participants": int(top),
            "member": {"count": 3, "rank": 1} if top else {"count": 0, "rank": None},
            "goal": goal}


@pytest.mark.parametrize("locale", LOCALES)
def test_cards_are_translated_and_complete(locale):
    views = [
        count_view(locale, user_id=1, number=7),
        count_view(locale, user_id=1, number=100, goal=100),
        week_winner_view(locale, user_id=1, count=1, role_id=ROLE_LOW),
        member_view(locale, member_id=1, member={"count": 3, "rank": 1},
                    week={"count": 0, "rank": None}, milestone={"count": 9, "role_id": 2},
                    avatar_url="https://example.test/a.png"),
        board_view(locale, board(goal=100), 1, server="Moddev",
                   icon_url="https://example.test/i.png"),
        board_view(locale, board("week", goal=3, top=False), 1, server="Moddev"),
    ]
    for view in views:
        text = card_text(view)
        assert "modules.counting" not in text and "commands.counting" not in text
        assert "{" not in "".join(
            item.content for item in view.walk_children()
            if isinstance(item, discord.ui.TextDisplay))


def test_the_period_shown_is_greyed_out():
    view = board_view("en-US", board("week"), 7, server="Moddev")
    row = view.to_components()[-1]
    buttons = {b["custom_id"]: b.get("disabled", False) for b in row["components"]}
    assert buttons == {"moddy:counting:board:total:7": False,
                       "moddy:counting:board:week:7": True}
    assert CountingBoardView.__persistent__


def test_the_calendar_shows_once_uploaded_with_its_dark_twin(monkeypatch):
    from utils import counting_icons
    from utils.emojis import LIGHT_TO_DARK

    monkeypatch.setattr(counting_icons, "_found", "")
    assert counting_icons.week_icon() == ""
    made = {name: discord.PartialEmoji(name=name, id=number) for number, name in
            enumerate(("calendar_month", "calendar_month_dark"), start=901)}
    monkeypatch.setitem(LIGHT_TO_DARK, 901, None)
    counting_icons.use(made.get)
    assert LIGHT_TO_DARK[901] == ("calendar_month_dark", 902)
    assert "<:calendar_month:901>" in card_text(board_view("en-US", board("week"), 1, server="M"))
    assert "<:calendar_month:901>" not in card_text(board_view("en-US", board(), 1, server="M"))


@pytest.mark.parametrize("current, shown", [(999, "99 %"), (1000, None)])
def test_the_goal_never_reads_full_before_it_is_reached(current, shown):
    text = card_text(board_view("en-US", board(goal=1000, current=current), 1, server="M"))
    assert ("100 %" not in text) and (shown is None or shown in text)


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
    for key in ("channel", "set_goal", "weekly_role", "add_milestone", "remove_milestone",
                "set_count", "back", "save", "cancel"):
        assert f"moddy:counting:config:{key}" in ids


@pytest.mark.parametrize("locale", LOCALES)
def test_the_panel_fits_and_shows_the_count(locale):
    milestones = [{"count": 10 * i, "role_id": ROLE_LOW} for i in range(1, 11)]
    view = CountingConfigView(SimpleNamespace(), GUILD, ADMIN, locale,
                              {"channel_id": GENERAL, "milestones": milestones,
                               "goal": 5000, "weekly_role_id": ROLE_LOW},
                              {"current": 42})
    assert len(list(view.walk_children())) <= 40
    text = card_text(view)
    assert "`42`" in text and "`5000`" in text and "modules.counting" not in text
    # Ten milestones: no room for an eleventh.
    add = next(i for i in view.walk_children()
               if getattr(i, "custom_id", "") == "moddy:counting:config:add_milestone")
    assert add.disabled


def test_nothing_to_save_or_set_before_a_channel_is_chosen():
    ids = custom_ids(CountingConfigView(SimpleNamespace(), GUILD, ADMIN, "fr", None))
    assert "moddy:counting:config:set_count" not in ids
    assert "moddy:counting:config:save" not in ids
