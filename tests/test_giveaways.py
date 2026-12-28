"""Giveaways (docs/features/GIVEAWAYS.md): conditions and draw, entering, the
end and reroll, the actions, the config, the cards and the /config panel."""

from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from actions import runner
from core.giveaways import rules as core
from modules.configs.giveaways_config import GiveawaysConfigView
from modules.giveaways import GiveawaysModule
from services.giveaway_service import GiveawayError, GiveawayService
from tests.actions.config_fakes import (ADMIN, GENERAL, GUILD, MEMBER, ROLE_HIGH, ROLE_LOW,
                                        ctx_for, make_bot, perms)
from utils.giveaway_views import (GiveawayCardView, condition_lines, entry_view, list_view,
                                  refused_view, winners_view)

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


def run(coro):
    return asyncio.run(coro)


def card_text(view) -> str:
    return json.dumps(view.to_components(), ensure_ascii=False)


# ------------------------------------------------------------------ rules --

@pytest.mark.parametrize("text, minutes", [
    ("30m", 30), ("90", 90), ("2h", 120), ("1d12h", 2160), ("1w", 10080), ("60d", 86400),
])
def test_durations(text, minutes):
    assert core.parse_duration(text) == timedelta(minutes=minutes)


@pytest.mark.parametrize("text", ["", None, "soon", "30s", "61d", "1h later", "permanent"])
def test_refused_durations(text):
    with pytest.raises(ValueError):
        core.parse_duration(text)


def test_only_real_conditions_are_stored():
    assert core.clean_conditions({"required_role_ids": [None, None], "any_role": True,
                                  "bonus_chances": 5, "messages": None}) == {}
    assert core.clean_conditions({"required_role_ids": [1, 1], "any_role": True}) == {
        "required_role_ids": [1]}
    assert core.clean_conditions({"bonus_role_id": 3, "bonus_chances": 99}) == {
        "bonus_role_id": 3, "bonus_chances": core.MAX_BONUS_CHANCES}


def member_data(**changes):
    data = {"role_ids": [1], "account_created": NOW - timedelta(days=400),
            "joined_at": NOW - timedelta(days=30), "messages": 5, "now": NOW}
    return {**data, **changes}


@pytest.mark.parametrize("conditions, reason", [
    ({"required_role_ids": [1, 2]}, "roles"),
    ({"required_role_ids": [2, 3], "any_role": True}, "any_role"),
    ({"forbidden_role_id": 1}, "forbidden_role"),
    ({"account_days": 500}, "account_days"),
    ({"member_days": 31}, "member_days"),
    ({"messages": 6}, "messages"),
    ({"counted": 6}, "counted"),
])
def test_each_condition_refuses(conditions, reason):
    assert [r for r, _ in core.unmet(conditions, **member_data())] == [reason]


def test_a_member_who_meets_everything_enters():
    conditions = {"required_role_ids": [1, 2], "any_role": True, "account_days": 400,
                  "member_days": 30, "messages": 5, "forbidden_role_id": 9}
    assert core.unmet(conditions, **member_data()) == []


def test_every_missing_condition_is_said_at_once():
    missing = core.unmet({"messages": 6, "forbidden_role_id": 1}, **member_data())
    assert [r for r, _ in missing] == ["forbidden_role", "messages"]


def test_the_draw_gives_different_winners_and_weighs_chances():
    rng = random.Random(7)
    assert sorted(core.draw([(1, 1), (2, 1), (3, 1)], 10, rng)) == [1, 2, 3]
    assert core.draw([], 3, rng) == [] and core.draw([(1, 0)], 1, rng) == []
    wins = sum(core.draw([(1, 9), (2, 1)], 1, rng) == [1] for _ in range(1000))
    assert 850 < wins < 950


# ---------------------------------------------------------------- service --

class Repo:
    """``giveaways``, entries and message counts, in memory."""

    def __init__(self):
        self.rows, self.joined, self.counts, self._id = {}, {}, {}, 0

    async def create(self, **values):
        self._id += 1
        self.rows[self._id] = {
            "id": self._id, "message_id": None, "status": core.RUNNING, "winner_ids": [],
            "rerolled_ids": [], "announced": False, "ended_at": None, **values}
        return dict(self.rows[self._id])

    async def set_message(self, giveaway_id, message_id):
        self.rows[giveaway_id]["message_id"] = message_id

    async def get(self, giveaway_id):
        row = self.rows.get(giveaway_id)
        return dict(row) if row else None

    async def delete(self, giveaway_id):
        self.rows.pop(giveaway_id, None)

    async def running(self, guild_id):
        return [dict(r, entries=len(self.joined.get(r["id"], ()))) for r in self.rows.values()
                if r["guild_id"] == guild_id and r["status"] in ("running", "paused")]

    async def has_entry(self, giveaway_id, user_id):
        return user_id in self.joined.get(giveaway_id, ())

    async def add_entry(self, giveaway_id, user_id, max_entries):
        entries = self.joined.setdefault(giveaway_id, [])
        if max_entries and len(entries) >= max_entries:
            return False
        entries.append(user_id)
        return True

    async def remove_entry(self, giveaway_id, user_id):
        self.joined[giveaway_id].remove(user_id)

    async def entries(self, giveaway_id):
        return list(self.joined.get(giveaway_id, ()))

    async def entry_count(self, giveaway_id):
        return len(self.joined.get(giveaway_id, ()))

    async def counting_messages(self):
        return [(r["guild_id"], r["id"]) for r in self.rows.values()
                if "messages" in r["conditions"] and r["status"] != core.ENDED]

    async def add_messages(self, counts):
        for giveaway_id, user_id, n in counts:
            key = (giveaway_id, user_id)
            self.counts[key] = self.counts.get(key, 0) + n

    async def message_count(self, giveaway_id, user_id):
        return self.counts.get((giveaway_id, user_id), 0)

    async def message_counts(self, giveaway_id):
        return {u: n for (g, u), n in self.counts.items() if g == giveaway_id}

    async def claim(self, giveaway_id):
        row = self.rows.get(giveaway_id)
        if row is None or row["status"] not in (core.RUNNING, core.PAUSED):
            return None
        row["status"] = core.DRAWING
        return dict(row)

    async def finish(self, giveaway_id, winners):
        self.rows[giveaway_id].update(status=core.ENDED, ended_at=NOW, winner_ids=winners)
        return dict(self.rows[giveaway_id])

    async def reroll(self, giveaway_id, winners):
        row = self.rows[giveaway_id]
        row["rerolled_ids"] = row["rerolled_ids"] + winners
        return dict(row)

    async def set_announced(self, giveaway_id):
        self.rows[giveaway_id]["announced"] = True

    async def pause(self, giveaway_id):
        row = self.rows[giveaway_id]
        if row["status"] != core.RUNNING:
            return None
        row["status"] = core.PAUSED
        return dict(row)

    async def resume(self, giveaway_id):
        row = self.rows[giveaway_id]
        if row["status"] != core.PAUSED:
            return None
        row["status"] = core.RUNNING
        return dict(row)

    async def due(self):
        return [dict(r) for r in self.rows.values()
                if r["status"] == core.RUNNING
                and r["ends_at"] <= datetime.now(timezone.utc)]

    async def unannounced(self):
        return [dict(r) for r in self.rows.values()
                if r["status"] == core.ENDED and not r["announced"]]


def person(user_id, roles=(), bot=False):
    return SimpleNamespace(
        id=user_id, bot=bot, roles=[SimpleNamespace(id=r) for r in roles],
        created_at=NOW - timedelta(days=4000), joined_at=NOW - timedelta(days=4000))


class Guild:
    def __init__(self, members):
        self.id, self.name, self.unavailable = GUILD, "Serveur", False
        self.members = {m.id: m for m in members}
        self.partial = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock(),
                                       to_reference=lambda **kw: None)
        self.channel = SimpleNamespace(
            id=GENERAL, guild=self, send=AsyncMock(return_value=SimpleNamespace(id=555)),
            get_partial_message=lambda message_id: self.partial)

    def get_member(self, user_id):
        return self.members.get(user_id)

    async def fetch_member(self, user_id):
        raise discord.NotFound(SimpleNamespace(status=404, reason="gone"), "gone")

    async def query_members(self, *, user_ids, limit, cache):
        return [self.members[u] for u in user_ids if u in self.members]

    def get_channel_or_thread(self, channel_id):
        return self.channel if channel_id == GENERAL else None


def setup(members=(), settings=None):
    guild = Guild(members)
    module = SimpleNamespace(settings=settings or {"dm_winners": True})
    bot = SimpleNamespace(
        db=SimpleNamespace(giveaways=Repo()), get_guild=lambda gid: guild,
        module_manager=SimpleNamespace(
            get_module_instance=AsyncMock(return_value=module)),
        notifications=SimpleNamespace(send_dm=AsyncMock()))
    service = GiveawayService(bot)
    service.redraw_soon = lambda giveaway_id: None
    bot.giveaways = service
    return bot, service, guild


@pytest.fixture(autouse=True)
def server_language(monkeypatch):
    async def french(bot, guild):
        return "fr"

    monkeypatch.setattr("services.giveaway_service.guild_locale", french)


def start(service, guild, winners=1, duration=timedelta(hours=1), **conditions):
    return run(service.create(guild, guild.channel, ADMIN, prize="Nitro", winners=winners,
                              duration=duration, conditions=conditions))


def enter(service, row, member):
    return run(service.toggle_entry(run(service.repo.get(row["id"])), member))


def refusal(call):
    with pytest.raises(GiveawayError) as error:
        call()
    return error.value.code


def test_a_giveaway_is_posted_and_a_click_enters_then_leaves():
    _, service, guild = setup([person(31)])
    row = start(service, guild)
    assert row["message_id"] == 555 and "Nitro" in card_text(
        guild.channel.send.await_args.kwargs["view"])
    assert enter(service, row, guild.members[31]) == (True, 1)
    assert enter(service, row, guild.members[31]) == (False, 0)
    assert run(service.repo.entries(row["id"])) == []


def test_a_card_that_cannot_be_posted_leaves_nothing_behind():
    _, service, guild = setup()
    guild.channel.send.side_effect = discord.Forbidden(
        SimpleNamespace(status=403, reason="no"), "missing permissions")
    with pytest.raises(discord.Forbidden):
        start(service, guild)
    assert service.repo.rows == {}


def test_entries_stop_when_full_paused_or_over():
    _, service, guild = setup([person(31), person(32)])
    row = start(service, guild, max_entries=1)
    enter(service, row, guild.members[31])
    assert refusal(lambda: enter(service, row, guild.members[32])) == "full"
    run(service.pause(run(service.repo.get(row["id"])), True))
    assert refusal(lambda: enter(service, row, guild.members[32])) == "paused"
    run(service.pause(run(service.repo.get(row["id"])), False))
    run(service.end(row["id"]))
    assert refusal(lambda: enter(service, row, guild.members[32])) == "over"
    assert refusal(lambda: run(service.end(row["id"]))) == "over"


def test_messages_count_from_the_start_only():
    _, service, guild = setup([person(31)])
    service.note_message(GUILD, 31)                     # before the giveaway
    row = start(service, guild, messages=2)
    service.note_message(GUILD, 31)
    assert refusal(lambda: enter(service, row, guild.members[31])) == "conditions"
    service.note_message(GUILD, 31)
    assert enter(service, row, guild.members[31]) == (True, 1)
    run(service.end(row["id"]))
    assert service.tracked[GUILD] == set()              # nothing left to count


class Scores:
    """The part of ``bot.db.counting`` a giveaway reads."""

    def __init__(self, **scores):
        self.by_member = {int(k[1:]): v for k, v in scores.items()}

    async def member(self, guild_id, user_id):
        return {"count": self.by_member.get(user_id, 0), "rank": None}

    async def scores(self, guild_id):
        return dict(self.by_member)


def test_counted_numbers_open_the_giveaway_and_the_draw():
    bot, service, guild = setup([person(31), person(32)])
    bot.db.counting = Scores(m31=10, m32=3)
    row = start(service, guild, winners=2, counted=10)
    assert refusal(lambda: enter(service, row, guild.members[32])) == "conditions"
    assert enter(service, row, guild.members[31]) == (True, 1)
    bot.db.counting.by_member[31] = 0                  # erased before the draw
    assert run(service.end(row["id"]))["winner_ids"] == []


def test_asking_for_counted_numbers_needs_the_counting_module():
    bot = action_bot()
    result = run(runner.run("giveaways.create", ctx_for(bot, ADMIN), {
        "channel_id": GENERAL, "prize": "Nitro", "duration": "1h", "counted": 5}))
    assert result.status == "refused" and result.reason.endswith("counting_off")


def test_the_draw_skips_who_left_or_no_longer_qualifies():
    members = [person(31, [ROLE_LOW]), person(32, [ROLE_LOW]), person(33, [ROLE_LOW])]
    bot, service, guild = setup(members)
    row = start(service, guild, winners=5, required_role_ids=[ROLE_LOW])
    for member in members:
        enter(service, row, member)
    del guild.members[32]                               # left the server
    guild.members[33].roles = []                        # lost the role
    ended = run(service.end(row["id"]))
    assert ended["winner_ids"] == [31] and service.repo.rows[row["id"]]["announced"]
    announced = guild.channel.send.await_args
    assert "<@31>" in card_text(announced.kwargs["view"])
    assert [u.id for u in announced.kwargs["allowed_mentions"].users] == [31]
    assert bot.notifications.send_dm.await_count == 1
    source = bot.notifications.send_dm.await_args.kwargs["source"]
    assert source.guild_id == GUILD and source.base_reportable


def test_the_bonus_role_gives_more_chances():
    members = [person(31, [ROLE_HIGH]), person(32)]
    _, service, guild = setup(members)
    row = start(service, guild, winners=2, bonus_role_id=ROLE_HIGH, bonus_chances=4)
    assert enter(service, row, members[0]) == (True, 4)
    assert enter(service, row, members[1]) == (True, 1)
    assert sorted(run(service.end(row["id"]))["winner_ids"]) == [31, 32]


def test_no_entry_means_no_winner_and_no_private_message():
    bot, service, guild = setup()
    row = start(service, guild)
    assert run(service.end(row["id"]))["winner_ids"] == []
    assert bot.notifications.send_dm.await_count == 0
    assert guild.channel.send.await_count == 2          # the card, then the result


def test_a_server_may_turn_private_messages_off():
    bot, service, guild = setup([person(31)], settings={"dm_winners": False})
    row = start(service, guild)
    enter(service, row, guild.members[31])
    run(service.end(row["id"]))
    assert bot.notifications.send_dm.await_count == 0


def test_a_reroll_never_draws_a_past_winner():
    members = [person(31), person(32)]
    _, service, guild = setup(members)
    row = start(service, guild)
    for member in members:
        enter(service, row, member)
    assert refusal(lambda: run(service.reroll(
        run(service.repo.get(row["id"])), 1))) == "not_over"
    first = run(service.end(row["id"]))["winner_ids"]
    second = run(service.reroll(run(service.repo.get(row["id"])), 1))
    assert set(first) | set(second) == {31, 32}
    assert refusal(lambda: run(service.reroll(
        run(service.repo.get(row["id"])), 1))) == "nobody_left"


def test_the_sweeper_draws_what_is_due_after_a_restart():
    bot, service, guild = setup([person(31)])
    row = start(service, guild)
    enter(service, row, guild.members[31])
    service.repo.rows[row["id"]]["ends_at"] = NOW.replace(year=2000)
    restarted = GiveawayService(bot)
    run(restarted.sweep())
    assert service.repo.rows[row["id"]]["winner_ids"] == [31]


def test_a_server_that_does_not_answer_is_tried_again():
    _, service, guild = setup()
    row = start(service, guild)
    guild.unavailable = True
    assert refusal(lambda: run(service.end(row["id"]))) == "unavailable"
    assert service.repo.rows[row["id"]]["status"] == core.DRAWING


def test_a_lost_channel_is_not_announced_for_ever():
    _, service, guild = setup()
    row = start(service, guild)
    guild.channel.send.side_effect = discord.Forbidden(
        SimpleNamespace(status=403, reason="no"), "missing permissions")
    run(service.end(row["id"]))
    assert service.repo.rows[row["id"]]["announced"]


# ---------------------------------------------------------------- actions --

def action_bot(config=None):
    bot = make_bot({"giveaways": config or {"dm_winners": True}})
    bot.db.giveaways = Repo()
    # The fake channel reads the member's guild permissions as its own.
    bot.guild.members[ADMIN].guild_permissions = perms("manage_guild", "view_channel",
                                                       "send_messages")
    bot.giveaways = GiveawayService(bot)
    bot.giveaways.redraw = AsyncMock()
    run(bot.module_manager.load_guild_modules(GUILD))   # as at startup
    return bot


def stored(bot, **values):
    row = run(bot.db.giveaways.create(
        guild_id=GUILD, channel_id=GENERAL, host_id=ADMIN, prize="Nitro", winners_count=1,
        conditions={}, ends_at=NOW.replace(year=2100)))
    bot.db.giveaways.rows[row["id"]].update(values)
    return row["id"]


@pytest.mark.parametrize("action", ["end", "reroll", "pause", "resume", "delete"])
def test_managing_needs_manage_server_or_the_role(action):
    bot = action_bot()
    giveaway = stored(bot)
    result = run(runner.run(f"giveaways.{action}", ctx_for(bot, MEMBER),
                            {"giveaway_id": giveaway}))
    assert result.status == "refused" and result.reason_code == "staff_only"
    assert bot.db.giveaways.rows[giveaway]["status"] == core.RUNNING


def test_a_manager_role_manages_without_manage_server():
    bot = action_bot()
    module = run(bot.module_manager.get_module_instance(GUILD, "giveaways"))
    member = bot.guild.get_member(MEMBER)
    module.settings["manager_role_ids"] = [r.id for r in member.roles]
    giveaway = stored(bot)
    result = run(runner.run("giveaways.pause", ctx_for(bot, MEMBER),
                            {"giveaway_id": giveaway}))
    assert result.status == ("ok" if member.roles else "refused")


def test_a_giveaway_of_another_server_is_unknown():
    bot = action_bot()
    giveaway = stored(bot, guild_id=GUILD + 1)
    result = run(runner.run("giveaways.delete", ctx_for(bot, ADMIN),
                            {"giveaway_id": giveaway}))
    assert result.reason_code == "unknown" and giveaway in bot.db.giveaways.rows


def test_creating_needs_the_module_and_a_valid_duration():
    bot = action_bot()
    params = {"channel_id": GENERAL, "prize": "Nitro", "duration": "soon"}
    assert run(runner.run("giveaways.create", ctx_for(bot, ADMIN),
                          params)).reason_code == "duration"
    paused = action_bot({"dm_winners": True, "state": "paused"})
    result = run(runner.run("giveaways.create", ctx_for(paused, ADMIN),
                            {**params, "duration": "1h"}))
    assert result.status == "refused" and paused.db.giveaways.rows == {}


def test_a_refused_send_is_failed_never_done():
    bot = action_bot()
    bot.giveaways.create = AsyncMock(side_effect=discord.Forbidden(
        SimpleNamespace(status=403, reason="no"), "missing permissions"))
    result = run(runner.run("giveaways.create", ctx_for(bot, ADMIN),
                            {"channel_id": GENERAL, "prize": "Nitro", "duration": "1h"}))
    assert result.status == "failed"


def test_anyone_lists_the_running_giveaways():
    bot = action_bot()
    stored(bot)
    result = run(runner.run("giveaways.list", ctx_for(bot, MEMBER), {}))
    assert result.status == "ok" and result.data["giveaways"][0]["prize"] == "Nitro"


# ----------------------------------------------------------------- config --

def test_an_empty_config_is_off_and_a_saved_one_is_on():
    module = GiveawaysModule(SimpleNamespace(), GUILD)
    run(module.load_config({}))
    assert not module.enabled
    run(module.load_config({"manager_role_ids": [], "dm_winners": True}))
    assert module.enabled


# ------------------------------------------------------------------ cards --

def row_of(**values):
    row = {"id": 12, "prize": "Nitro", "status": core.RUNNING, "winners_count": 2,
           "conditions": {}, "host_id": 1, "ends_at": NOW, "ended_at": None,
           "winner_ids": [], "channel_id": GENERAL, "entries": 3}
    return {**row, **values}


EVERY_CONDITION = {"required_role_ids": [1, 2], "forbidden_role_id": 3, "messages": 10,
                   "counted": 100,
                   "account_days": 30, "member_days": 7, "bonus_role_id": 4,
                   "bonus_chances": 3, "max_entries": 50}


@pytest.mark.parametrize("locale", LOCALES)
def test_cards_are_translated_and_complete(locale):
    missing = [(r, {"roles": [1], "days": 3, "wanted": 5, "sent": 1, "counted": 2}) for r in
               ("roles", "any_role", "forbidden_role", "account_days", "member_days",
                "messages", "counted")]
    views = [
        GiveawayCardView(locale, row_of(conditions=EVERY_CONDITION), 3),
        GiveawayCardView(locale, row_of(status=core.PAUSED), 0),
        GiveawayCardView(locale, row_of(status=core.ENDED, winner_ids=[5]), 3),
        GiveawayCardView(locale, row_of(status=core.ENDED), 0),
        winners_view(locale, row_of(), [5, 6], reroll=False),
        winners_view(locale, row_of(), [5], reroll=True),
        winners_view(locale, row_of(), [], reroll=False),
        list_view(locale, [row_of(), row_of(id=13, status=core.PAUSED)]),
        list_view(locale, []),
        entry_view(locale, True, 3), entry_view(locale, False, 0),
        refused_view(locale, missing),
    ]
    for view in views:
        text = card_text(view)
        assert "modules.giveaways" not in text
        assert "{" not in "".join(
            item.content for item in view.walk_children()
            if isinstance(item, discord.ui.TextDisplay))
    assert len(condition_lines(locale, EVERY_CONDITION)) == 7


def test_a_prize_never_pings_or_formats():
    text = card_text(GiveawayCardView("fr", row_of(prize="@everyone **x**"), 0))
    assert "@everyone" not in text and "\\\\*\\\\*x" in text


def buttons(view):
    return [i.item for i in view.walk_children() if isinstance(i, discord.ui.DynamicItem)]


def test_the_button_is_there_only_while_one_may_enter():
    running, = buttons(GiveawayCardView("fr", row_of(), 0))
    assert running.custom_id == "moddy:giveaway:join:12" and not running.disabled
    paused, = buttons(GiveawayCardView("fr", row_of(status=core.PAUSED), 0))
    assert paused.disabled
    assert buttons(GiveawayCardView("fr", row_of(status=core.ENDED), 0)) == []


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
        for section in ("modules", "actions"):
            found.update(_flat(data[section]["giveaways"], f"{section}."))
        return {k: sorted(re.findall(r"\{(\w+)\}", v)) for k, v in found.items()}

    assert load(locale) == load("en-US")


def test_every_refusal_has_a_text():
    import re
    sources = "".join((ROOT / "services" / f"giveaway_{n}.py").read_text(encoding="utf-8")
                      for n in ("service", "actions"))
    codes = set(re.findall(r'GiveawayError\("(\w+)"', sources))
    codes |= set(re.findall(r'else "(not_paused)"', sources)) | {"not_running"}
    texts = json.loads((ROOT / "locales" / "en-US.json").read_text(encoding="utf-8"))
    assert codes <= set(texts["modules"]["giveaways"]["errors"])


# ------------------------------------------------------------------ panel --

def custom_ids(view):
    return {item.custom_id for item in view.walk_children()
            if getattr(item, "custom_id", None)}


def test_the_shell_knows_every_custom_id():
    ids = custom_ids(GiveawaysConfigView())
    for key in ("managers", "dm", "back", "save", "cancel"):
        assert f"moddy:giveaways:config:{key}" in ids


@pytest.mark.parametrize("locale", LOCALES)
def test_the_panel_offers_save_until_the_module_is_on(locale):
    off = GiveawaysConfigView(SimpleNamespace(), GUILD, ADMIN, locale, None)
    assert "moddy:giveaways:config:save" in custom_ids(off)
    on = GiveawaysConfigView(SimpleNamespace(), GUILD, ADMIN, locale,
                             {"manager_role_ids": [ROLE_LOW], "dm_winners": False})
    assert "moddy:giveaways:config:save" not in custom_ids(on)
    assert "modules.giveaways" not in card_text(on)
