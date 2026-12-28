"""Levels (docs/features/LEVELS.md) and the activity events behind it
(docs/features/ACTIVITY.md)."""

from __future__ import annotations

import io
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from PIL import Image

from core.activity import sources as src
from core.activity.service import ActivityEvent, ActivityService, emit_later
from cogs.activity import Activity, earning_voice_members
from core.levels import card
from core.levels.reactions import FOLDER, NAMES, LevelUpReactions, name_for
from core.levels.scale import EXAMPLE, XP_CEILING, Scale
from modules import levels as mod
from modules.configs import levels_config as panel
from modules.levels import LevelsModule, normalize_config

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
ALL = discord.Permissions.all()


def forbidden():
    return discord.Forbidden(NS(status=403, reason="Forbidden"), "Missing Access")


class Role:
    def __init__(self, role_id, position=1):
        self.id, self.position, self.name = role_id, position, f"r{role_id}"
        self.managed, self.mention = False, f"<@&{role_id}>"

    def is_default(self):
        return False

    def __ge__(self, other):
        return self.position >= other.position

    def __lt__(self, other):
        return self.position < other.position


class Guild:
    def __init__(self, roles=(), channels=(), perms=ALL):
        self.id, self.name, self.owner_id = 900, "Test", 1
        self.me = NS(id=99, guild_permissions=perms, top_role=Role(98, 50), roles=[])
        self.role_map = {r.id: r for r in roles}
        self.channel_map = {c.id: c for c in channels}

    def get_role(self, role_id):
        return self.role_map.get(role_id)

    def get_channel(self, channel_id):
        return self.channel_map.get(channel_id)

    get_channel_or_thread = get_channel


def text_channel(channel_id, perms=ALL, **attrs):
    return NS(id=channel_id, flags=NS(value=0), mention=f"<#{channel_id}>", send=AsyncMock(),
              permissions_for=lambda member: perms, **attrs)


def make_member(guild, *roles, member_id=10):
    return NS(id=member_id, bot=False, guild=guild, roles=list(roles), name="alice",
              display_name="Alice", mention=f"<@{member_id}>", color=discord.Colour(0),
              display_avatar=NS(url="https://cdn.discordapp.com/embed/avatars/0.png"),
              add_roles=AsyncMock(), remove_roles=AsyncMock())


class LevelsRepo:
    """``bot.db.levels`` for one member."""

    def __init__(self, xp=0):
        self.xp, self.touched = xp, 0

    async def add_xp(self, guild_id, member_id, delta, *, cap, active=False):
        before = self.xp
        self.xp = max(before, min(before + delta, cap)) if delta > 0 else max(0, before + delta)
        return before, self.xp

    async def set_xp(self, guild_id, member_id, value):
        before, self.xp = self.xp, value
        return before, value

    async def get(self, guild_id, member_id):
        return {"xp": self.xp, "rank": 1 if self.xp else None, "last_activity_at": None}

    async def touch(self, *args):
        self.touched += 1

    touch_all = touch


async def make_module(guild, xp=0, **config):
    bot = NS(db=NS(levels=LevelsRepo(xp), activity=NS(claim=AsyncMock(return_value=True)),
                   get_guild=AsyncMock(return_value={
                       "data": {"settings": {"language": "en-US"}}})),
             redis=None, stats=None, get_guild=lambda gid: guild,
             notifications=NS(send_dm=AsyncMock()),
             level_up_reactions=NS(get=AsyncMock(return_value="emoji")))
    bot.activity_rewards = ActivityService(bot)
    bot.activity_rewards.level_up = AsyncMock()
    module = LevelsModule(bot, guild.id)
    await module.load_config({"state": "active", **config})
    return module


def fixed(amount, **more):
    return {"message": {"min": amount, "max": amount, "cooldown": 0, **more}}


# --------------------------------------------------------------------------- #
# Curve, sources
# --------------------------------------------------------------------------- #

def test_level_and_xp_agree_at_every_boundary():
    scale = Scale([500, 100, 250])                     # stored in any order
    assert [scale.level_for(xp) for xp in (0, 99, 100, 249, 250, 499, 500, 9999)] == [
        0, 0, 1, 1, 2, 2, 3, 3]
    assert [scale.xp_for(n) for n in (-1, 0, 1, 3, 9)] == [0, 0, 100, 500, 500]
    here = scale.progress(175)
    assert (here.level, here.current, here.needed, here.ratio, here.at_max) == (
        1, 75, 150, 0.5, False)
    assert scale.progress(800).at_max and scale.progress(800).ratio == 1.0
    nothing = Scale().progress(800)                    # no level created
    assert (nothing.level, nothing.ratio, nothing.at_max) == (0, 0.0, False)
    assert list(EXAMPLE) == sorted(set(EXAMPLE))


def test_every_source_has_a_default_amount_and_only_farmable_ones_are_off():
    config = normalize_config(None)
    assert set(config["sources"]) == set(src.SOURCES)
    off = {key for key, settings in config["sources"].items() if not src.is_on(key, settings)}
    assert off == {"reaction", "invite", "counting"}


@pytest.mark.parametrize("raw", [
    {"message": {"min": -1}}, {"message": {"min": 30, "max": 20}}, {"voice": {"max": 10**6}},
    {"reaction": {"cooldown": 0}}, {"invite": {"stay_days": 0}}, {"message": {"min": True}},
    "nope"])
def test_a_senseless_gain_is_a_problem(raw):
    assert src.find_problem(raw) is not None


# --------------------------------------------------------------------------- #
# Activity service and emitters
# --------------------------------------------------------------------------- #

async def test_cooldown_and_once_per_message():
    guild = Guild()
    service = ActivityService(NS(redis=None))
    alice, bob = make_member(guild), make_member(guild, member_id=11)
    say = {"min": 1, "max": 2, "cooldown": 60}
    assert await service.accept("levels", ActivityEvent("message", guild, alice), say)
    assert not await service.accept("levels", ActivityEvent("message", guild, alice), say)
    assert await service.accept("levels", ActivityEvent("message", guild, bob), say)
    assert await service.accept("economy", ActivityEvent("message", guild, alice), say)
    # Taking a reaction off and putting it back earns nothing.
    react = {"amount": 1, "cooldown": 0}
    event = ActivityEvent("reaction", guild, alice, ref="5")
    assert await service.accept("levels", event, react)
    assert not await service.accept("levels", event, react)


async def test_one_time_gains_are_claimed():
    guild = Guild()
    claim = AsyncMock(return_value=False)
    service = ActivityService(NS(redis=None, db=NS(activity=NS(claim=claim))))
    event = ActivityEvent("boost", guild, make_member(guild), ref="10")
    assert not await service.accept("levels", event, {"amount": 5, "renew_days": 30})
    claim.assert_awaited_once_with(900, "levels", "boost", "10", renew_days=30)
    # Off: nothing is claimed, turning it on later still works.
    assert not await service.accept("levels", event, {"amount": 0, "renew_days": 30})
    assert claim.await_count == 1


async def test_one_broken_module_never_stops_the_others():
    good = NS(MODULE_ID="b", enabled=True, on_activity=AsyncMock())
    bad = NS(MODULE_ID="a", enabled=True, on_activity=AsyncMock(side_effect=RuntimeError))
    paused = NS(MODULE_ID="c", enabled=False, on_activity=AsyncMock())
    service = ActivityService(NS(module_manager=NS(
        active_modules={900: {"a": bad, "b": good, "c": paused}})))
    guild = Guild()
    await service.emit(ActivityEvent("message", guild, make_member(guild)))
    good.on_activity.assert_awaited_once()
    paused.on_activity.assert_not_awaited()
    good.on_activity.reset_mock()
    await service.emit(ActivityEvent("message", guild, NS(id=5, bot=True)))
    good.on_activity.assert_not_awaited()


async def test_a_module_source_is_offered_only_with_its_module():
    async def instance(guild_id, module_id):
        return NS(enabled=True) if module_id == "starboard" else None
    service = ActivityService(NS(module_manager=NS(get_module_instance=instance)))
    available = await service.available_sources(900)
    assert "starboard" in available and "bump" not in available and "message" in available


def test_emit_later_is_harmless_without_the_service():
    emit_later(NS(), "bump", Guild(), 5)  # a mini-bot


def voice(**on):
    names = ("deaf", "self_deaf", "mute", "self_mute", "suppress")
    return NS(**{name: name in on for name in names})


def test_voice_needs_someone_else_listening_and_an_open_mic():
    earn = earning_voice_members
    assert earn({1: voice()}, set()) == []
    assert earn({1: voice(), 2: voice()}, {2}) == []                    # a bot is nobody
    assert earn({1: voice(), 2: voice(self_deaf=1)}, set()) == []
    assert sorted(earn({1: voice(), 2: voice()}, set())) == [1, 2]
    assert earn({1: voice(), 2: voice(self_mute=1)}, set()) == [1]
    assert earn({1: voice(), 2: voice(suppress=1)}, set()) == [1]       # stage audience


async def test_reactions_to_oneself_or_to_old_messages_do_not_count():
    guild = Guild()
    cog = Activity(NS())
    cog.activity.emit = AsyncMock()
    recent = discord.utils.time_snowflake(datetime.now(timezone.utc) - timedelta(hours=1))
    old = discord.utils.time_snowflake(datetime.now(timezone.utc) - timedelta(days=30))

    async def react(author, message):
        await cog.on_raw_reaction_add(NS(guild_id=900, member=make_member(guild),
                                         message_author_id=author, message_id=message,
                                         channel_id=1))
    await react(10, recent)
    await react(None, recent)
    await react(11, old)
    cog.activity.emit.assert_not_awaited()
    await react(11, recent)
    cog.activity.emit.assert_awaited_once()


async def test_an_invitation_counts_only_for_an_old_enough_account_still_there():
    now = datetime.now(timezone.utc)
    young = discord.utils.time_snowflake(now - timedelta(days=5))
    grown = discord.utils.time_snowflake(now - timedelta(days=400))
    gone = grown + 1
    inviter = NS(id=10, bot=False)

    async def fetch(member_id):
        if member_id == gone:
            raise discord.NotFound(NS(status=404, reason=""), "")
        return NS(id=member_id, bot=False)
    guild = NS(id=900, fetch_member=fetch,
               get_member=lambda mid: inviter if mid == 10 else None)
    rows = [{"member_id": m, "inviter_id": 10, "joined_at": now - timedelta(days=4)}
            for m in (young, grown, gone)]
    repo = NS(due_invites=AsyncMock(return_value=rows), claim=AsyncMock(), invite_left=AsyncMock())
    cog = Activity(NS(db=NS(activity=repo)))
    module = NS(MODULE_ID="levels", on_activity=AsyncMock(),
                config={"sources": {"invite": {"amount": 5, "stay_days": 3, "account_days": 7}}})
    await cog._reward_invites(guild, module)
    (event,), _ = module.on_activity.await_args
    assert (event.member, event.ref) == (inviter, str(grown))
    assert module.on_activity.await_count == 1
    repo.claim.assert_awaited_once_with(900, "levels", "invite", str(young))   # settled
    repo.invite_left.assert_awaited_once_with(900, gone)


# --------------------------------------------------------------------------- #
# Module: earning
# --------------------------------------------------------------------------- #

async def test_gain_multiplier_exclusions_and_limit():
    vip, booster, muted = Role(1), Role(2), Role(3)
    guild = Guild([vip, booster, muted])
    channel = text_channel(5, category_id=7)
    module = await make_module(
        guild, sources=fixed(10), excluded_channel_ids=[7], excluded_role_ids=[3], announce=[],
        multipliers=[{"role_id": 1, "multiplier": 1.5}, {"role_id": 2, "multiplier": 2}])
    repo = module.bot.db.levels

    async def write(member, where=None):
        before = repo.xp
        await module.on_activity(ActivityEvent("message", guild, member, channel=where))
        return repo.xp - before
    assert await write(make_member(guild)) == 10
    assert await write(make_member(guild, vip, booster)) == 20        # the best one, never 3
    assert await write(make_member(guild, muted)) == 0
    assert await write(make_member(guild), channel) == 0              # its category is excluded
    assert repo.touched == 1                                          # present all the same
    repo.xp = XP_CEILING - 5
    assert await write(make_member(guild)) == 5


async def test_voice_minutes_multiply_the_gain():
    guild = Guild()
    module = await make_module(guild, sources={"voice": {"min": 4, "max": 4}}, announce=[])
    await module.on_activity(ActivityEvent("voice", guild, make_member(guild), units=5))
    assert module.bot.db.levels.xp == 20


# --------------------------------------------------------------------------- #
# Module: reward roles
# --------------------------------------------------------------------------- #

LEVELS = [{"xp": 300, "role_ids": [2]}, {"xp": 100, "role_ids": [1]}]


async def test_rewards_stack_or_only_the_highest():
    one, two = Role(1), Role(2)
    guild = Guild([one, two])
    module = await make_module(guild, levels=LEVELS)
    member = make_member(guild)
    assert set(await module.sync_roles(member, 2)) == {one, two}
    module.config["rewards_stack"] = False
    member = make_member(guild, one)
    assert await module.sync_roles(member, 2) == [two]
    member.remove_roles.assert_awaited_once()


async def test_a_lower_level_takes_roles_back_only_if_asked():
    one, two = Role(1), Role(2)
    guild = Guild([one, two])
    module = await make_module(guild, levels=LEVELS)
    member = make_member(guild, one, two)
    await module.apply_change(member, 300, 299)
    member.remove_roles.assert_not_awaited()
    module.config["rewards_removed_on_drop"] = True
    await module.apply_change(member, 300, 299)
    assert member.remove_roles.await_args.args == (two,)
    module.bot.activity_rewards.level_up.assert_not_awaited()


async def test_a_level_gives_several_roles_or_none():
    one, two, three = Role(1), Role(2), Role(3)
    guild = Guild([one, two, three])
    module = await make_module(guild, rewards_stack=False, levels=[
        {"xp": 10, "role_ids": [1, 2]}, {"xp": 20, "role_ids": []}, {"xp": 30, "role_ids": [2, 3]}])
    assert set(await module.sync_roles(make_member(guild), 2)) == {one, two}  # level 2 gives none
    member = make_member(guild, one, two)
    assert await module.sync_roles(member, 3) == [three]
    assert member.remove_roles.await_args.args == (one,)                      # 2 is still earned


async def test_new_levels_reach_members_already_past_them():
    one = Role(1)
    guild = Guild([one])
    module = await make_module(guild, sources=fixed(10), xp=150)
    member = make_member(guild)
    event = ActivityEvent("message", guild, member)
    await module.on_activity(event)
    member.add_roles.assert_not_awaited()
    await module.load_config({"state": "active", "sources": fixed(10), "levels": LEVELS})
    await module.on_activity(event)
    assert member.add_roles.await_args.args == (one,)
    module.bot.activity_rewards.level_up.assert_not_awaited()                 # not a level-up
    await module.on_activity(event)
    assert member.add_roles.await_count == 1      # taken away by the staff: stays away


async def test_role_refusals_are_silent():
    high = Role(1, position=80)
    guild = Guild([high])
    module = await make_module(guild, levels=LEVELS)   # role 2 was deleted
    member = make_member(guild)
    assert await module.sync_roles(member, 2) == []
    member.add_roles.assert_not_awaited()
    guild.role_map = {1: Role(1)}
    member.add_roles.side_effect = forbidden()
    assert await module.sync_roles(member, 2) == []


# --------------------------------------------------------------------------- #
# Module: announcing
# --------------------------------------------------------------------------- #

async def level_up(module, guild, channel, message=None, start=99):
    module.bot.db.levels.xp = start
    await module.load_config({**module.config, "levels": [{"xp": 100, "role_ids": []}]})
    await module.on_activity(ActivityEvent("message", guild, make_member(guild),
                                           channel=channel, message=message))


async def test_every_way_of_announcing_on_its_own_and_together():
    here, there = text_channel(5), text_channel(6)
    guild = Guild(channels=[here, there])
    message = NS(guild=guild, channel=here, add_reaction=AsyncMock())
    expected = {(): (0, 0, 0, 0), ("same",): (1, 0, 0, 0), ("channel",): (0, 1, 0, 0),
                ("dm",): (0, 0, 1, 0), ("reaction",): (0, 0, 0, 1),
                ("same", "channel", "dm", "reaction"): (1, 1, 1, 1)}
    for modes, calls in expected.items():
        module = await make_module(guild, sources=fixed(10), announce=list(modes),
                                   announce_channel_id=6)
        for mock in (here.send, there.send, message.add_reaction):
            mock.reset_mock()
        await level_up(module, guild, here, message)
        got = (here.send.await_count, there.send.await_count,
               module.bot.notifications.send_dm.await_count, message.add_reaction.await_count)
        assert got == calls, modes
        module.bot.activity_rewards.level_up.assert_awaited_once()


async def test_same_channel_twice_is_one_message_and_a_failure_costs_only_itself():
    here = text_channel(5)
    guild = Guild(channels=[here])
    module = await make_module(guild, sources=fixed(10), announce=["same", "channel", "dm"],
                               announce_channel_id=5)
    here.send.side_effect = forbidden()
    await level_up(module, guild, here)
    assert here.send.await_count == 1
    module.bot.notifications.send_dm.assert_awaited_once()


async def test_no_permission_no_message_no_reaction():
    here = text_channel(5, perms=discord.Permissions(view_channel=True))
    guild = Guild(channels=[here])
    message = NS(guild=guild, channel=here, add_reaction=AsyncMock())
    module = await make_module(guild, sources=fixed(10), announce=["same", "reaction"])
    await level_up(module, guild, here, message)
    here.send.assert_not_awaited()
    message.add_reaction.assert_not_awaited()


async def test_a_private_message_with_the_server_words_is_reportable():
    guild = Guild()
    module = await make_module(guild, sources=fixed(10), announce=["dm"])
    await level_up(module, guild, None)
    call = module.bot.notifications.send_dm.await_args.kwargs
    assert not call["source"].base_reportable and "{server}" in call["content"].body
    module.config["announce_message"] = "Yo {username}"
    await level_up(module, guild, None)
    call = module.bot.notifications.send_dm.await_args.kwargs
    assert call["source"].base_reportable and call["variables"]["username"] == "Alice"
    # So is the name of a level: the server wrote it too.
    module.config.update(announce_message=None, levels=[{"xp": 1, "name": "Pro", "role_ids": []}])
    await mod.send_level_up_dm(module.bot, module.config, make_member(guild), guild, 1, 5, [],
                               "en-US", None)
    call = module.bot.notifications.send_dm.await_args.kwargs
    assert call["source"].base_reportable and call["variables"]["level_name"] == "Pro"


def test_a_message_is_replaced_plainly():
    guild = Guild()
    config = normalize_config({"levels": [{"xp": 1, "name": " *Old*  hand "}, {"xp": 2}]})

    def write(level):
        return mod.render_message(
            "{user} {level} {level_name} {xp} {server} {oops} {",
            mod.level_up_values(config, make_member(guild), guild, level, 480, "en-US"))
    assert write(1) == "<@10> 1 \\*Old\\* hand 480 Test {oops} {"
    assert write(2) == "<@10> 2 Level 2 480 Test {oops} {"      # no name: still readable
    assert "{level_name}" in mod.level_up_template(config, 1, "en-US")
    assert "{level_name}" not in mod.level_up_template(config, 2, "en-US")


def test_rarer_levels_get_a_rarer_reaction():
    assert [name_for(level, 8) for level in range(1, 9)] == [
        *["level_up"] * 3, *["level_up_star"] * 2, *["level_up_rocket"] * 2, "level_up_crown"]


def test_the_reaction_pictures_fit_discord():
    for name in NAMES:
        path = FOLDER / f"{name}.png"
        assert path.stat().st_size < 256 * 1024 and Image.open(path).size == (128, 128)


async def test_a_reaction_emoji_is_uploaded_once_and_a_refusal_waits():
    known = NS(name="level_up_star")
    bot = NS(fetch_application_emojis=AsyncMock(return_value=[known, NS(name="other")]),
             create_application_emoji=AsyncMock(side_effect=lambda name, image: NS(name=name)))
    reactions = LevelUpReactions(bot)
    assert (await reactions.get("level_up")).name == "level_up"
    assert await reactions.get("level_up_star") is known
    await reactions.get("level_up")
    assert bot.create_application_emoji.await_count == 1
    bot.create_application_emoji.side_effect = forbidden()
    assert await reactions.get("level_up_crown") is None
    assert await reactions.get("level_up_crown") is None
    assert bot.create_application_emoji.await_count == 2


# --------------------------------------------------------------------------- #
# Module: configuration, inactivity
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("config,ok", [
    ({}, True), ({"sources": {"message": {"min": -5}}}, False),
    ({"decay_unit": "percent", "decay_amount": 150}, False), ({"decay_after_days": 0}, False),
    ({"announce": ["channel"]}, False), ({"announce": ["channel"], "announce_channel_id": 5}, True),
    ({"announce": []}, True), ({"levels": [{"xp": 5, "role_ids": [1]}] * 2}, False),
    ({"levels": [{"xp": 5, "role_ids": [777]}]}, True),             # deleted: blocks nothing
    ({"levels": [{"xp": 5, "role_ids": [1, 4]}]}, False),           # above Moddy
    ({"levels": [{"xp": 0}]}, False), ({"levels": [{"xp": 5, "name": "x" * 33}]}, False), ({"levels": [{"xp": 5}]}, True),
    ({"levels": [{"xp": 5, "role_ids": [1, 2, 3, 5, 6, 7]}]}, False), ({"levels": 3}, False)])
async def test_validation(config, ok):
    guild = Guild([Role(1), Role(4, 80)], [text_channel(5)])
    module = await make_module(guild)
    valid, error = await module.validate_config({**normalize_config(None), **config})
    assert valid is ok and bool(error) is not ok


async def test_permissions_are_asked_only_when_used():
    guild = Guild([Role(1)], perms=discord.Permissions(send_messages=True))
    module = await make_module(guild)
    assert (await module.validate_config(normalize_config(None)))[0]
    for change in ({"levels": [{"xp": 5, "role_ids": [1]}]},
                   {"sources": {"invite": {"amount": 10}}}):
        assert not (await module.validate_config(normalize_config(change)))[0]


async def test_inactivity_loss_and_its_clock():
    guild = Guild()
    module = await make_module(guild)
    module.bot.db.levels.decay = decay = AsyncMock(return_value=[])
    assert await module.decay() == 0
    decay.assert_not_awaited()                                         # off by default
    await module.load_config({"state": "active", "decay_enabled": True, "decay_floor_level": 2, "levels": LEVELS,
                              "decay_unit": "percent", "decay_amount": 500})
    await module.after_config_change({})
    assert module.bot.db.levels.touched == 1                           # nobody loses at once
    await module.after_config_change({"decay_enabled": True})
    assert module.bot.db.levels.touched == 1
    await module.decay()
    assert decay.await_args.kwargs["floor_xp"] == 300
    assert decay.await_args.kwargs["amount"] == 100
    # Loss on: presence is followed even when messages earn nothing.
    await module.load_config({"decay_enabled": True, "sources": fixed(0)})
    assert module.wants_activity("message") and not module.wants_activity("reaction")


# --------------------------------------------------------------------------- #
# The card
# --------------------------------------------------------------------------- #

def picture(color, size=(64, 64), fmt="PNG"):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, fmt)
    return out.getvalue()


STATS = [card.Stat("Level", "1000"), card.Stat("Rank", "#12 345"), card.Stat("XP", "30 070 000")]


@pytest.mark.parametrize("options", [
    {}, {"avatar": b"not a picture"}, {"avatar": picture((255, 0, 0))}, {"plain": True},
    {"background": picture((0, 90, 200), (300, 900))}, {"background": b"broken"},
    {"accent": (0, 0, 0)}, {"show_username": False}, {"title": "W" * 32}, {"title": "漢字"}, {"stats": STATS[:1]}])
def test_the_card_is_always_drawn(options):
    png = card.render(**{"name": "A" * 40, "username": "alice", "stats": STATS, "ratio": 2.0,
                         "badge": "100 %", "footer": "x" * 200, **options})
    image = Image.open(io.BytesIO(png))
    assert image.size == (card.WIDTH, card.HEIGHT) and image.getpixel((0, 0))[3] == 0


def test_a_message_shows_the_card_smaller():
    image = Image.open(io.BytesIO(card.render(
        name="Alice", username="alice", stats=STATS, ratio=0.5, badge="50 %", footer="x",
        margin=card.MARGIN)))
    assert image.size == (card.WIDTH + card.MARGIN, card.HEIGHT)
    assert image.getpixel((card.WIDTH - 60, 200))[3] == 255
    assert image.crop((card.WIDTH, 0, *image.size)).getchannel("A").getextrema() == (0, 0)


def test_names_the_font_cannot_write():
    assert card.writable_name("𝓙𝓾𝓵𝓮𝓼", "jules") == "Jules"
    assert card.writable_name("✨ Zoé 🐋", "zoe") == "Zoé"
    assert card.writable_name("漢字", "kanji") == "kanji"
    assert card.writable_name("🐋", "whale") == "whale"


def test_card_colors():
    red, _, blue = card.lively_color(Image.open(io.BytesIO(picture((220, 30, 30)))))
    assert red > blue
    assert card.lively_color(Image.new("RGB", (9, 9), (128, 128, 128))) is None
    assert card._luminance(card.readable((0, 0, 0))) >= 135


def test_a_server_background_is_cropped_and_light():
    raw = card.prepare_background(Image.new("RGBA", (3000, 3000), (10, 200, 90, 255)))
    assert Image.open(io.BytesIO(raw)).size == card.BACKGROUND_SIZE and len(raw) < 400_000


async def test_the_card_follows_the_server_style(monkeypatch):
    from utils import levels_views
    guild = Guild()
    member = make_member(guild)
    member.display_avatar = NS(replace=MagicMock(side_effect=discord.DiscordException()))
    seen = {}
    monkeypatch.setattr(levels_views.card, "render", lambda **kw: seen.update(kw) or b"png")
    bot = NS(db=NS(levels=NS(get_card_image=AsyncMock(return_value=b"bg"))))
    info = {"xp": 250, "rank": 1, "progress": Scale(EXAMPLE).progress(250)}
    await levels_views.draw_level(bot, member, info, normalize_config(
        {"card_background": "image", "card_color": 0xFF0000, "card_show": ["rank"],
         "card_shade": "strong"}), "fr")
    assert (seen["background"], seen["accent"], seen["shade"]) == (b"bg", (255, 0, 0), "strong")
    assert len(seen["stats"]) == 2 and not seen["show_username"]
    bot.db.levels.get_card_image.side_effect = RuntimeError   # still drawn
    assert await levels_views.draw_level(bot, member, info, normalize_config(
        {"card_background": "image"}), "fr") == b"png"


# --------------------------------------------------------------------------- #
# /config, texts
# --------------------------------------------------------------------------- #

FULL = {"state": "active", "announce": list(mod.ANNOUNCE_MODES), "announce_channel_id": 5,
        "levels": [{"xp": (i + 1) * 1_000_000, "name": "W" * 32, "role_ids": [10**18 + i * 9 + n for n in range(5)]}
                   for i in range(mod.MAX_LEVELS)],
        "multipliers": [{"role_id": i + 1, "multiplier": 2} for i in range(mod.MAX_MULTIPLIERS)],
        "excluded_channel_ids": [1], "excluded_role_ids": [1],
        "decay_enabled": True, "decay_floor_level": 3, "card_background": "image",
        "card_color": 0x123456, "announce_card": True,
        "announce_message": "x" * mod.MAX_MESSAGE_LENGTH}


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("screen", ("home", *panel.SCREENS))
@pytest.mark.parametrize("stored", [None, FULL], ids=["new", "full"])
def test_every_screen_fits_and_has_no_missing_text(screen, locale, stored):
    view = panel.LevelsConfigView(stored, locale, screen, test_channel_id=5)
    payload = json.dumps(view.to_components(), ensure_ascii=False)
    assert view.total_children_count <= 40 and view.content_length() <= 4000
    assert "[modules." not in payload and "[activity." not in payload
    assert not re.search(r"\{(count|channel|level|amount|days|min|max)\}", payload.replace(
        "**{level}**", ""))


@pytest.mark.parametrize("locale", LOCALES)
def test_every_modal_fits(locale):
    config = normalize_config(FULL)
    modals = [panel.open_modal(action, locale, config)
              for action in (*panel._MODALS, *panel._CARD_MODALS)]
    modals += [panel.SourceModal(locale, key, config["sources"][key], None, "home")
               for key in src.SOURCES]
    for modal in modals:
        data = modal.to_dict()
        assert len(data["components"]) <= 5 and "[" not in data["title"]


def test_every_control_of_the_panel_answers_after_a_restart():
    from utils.leaderboard_views import LeaderboardView
    registered = []
    bot = NS(add_dynamic_items=lambda *items: registered.extend(items))
    panel.LevelsConfigView.register_persistent(bot)
    LeaderboardView.register_persistent(bot)
    board = {"page": 2, "pages": 3, "own_rank": 1,
             "rows": [{"rank": 11, "member_id": 5, "level": 1, "xp": 100}]}
    views = [panel.LevelsConfigView(FULL, "fr", s) for s in ("home", *panel.SCREENS)]
    views += [panel.LevelsConfigView(None, "fr"), LeaderboardView(board, 5, "fr")]
    ids = {i.custom_id for v in views for i in v.walk_children()
           if getattr(i, "custom_id", None)
           and re.match("moddy:(levels|board):", i.custom_id)
           and not i.custom_id.endswith(":indicator")}
    assert len(ids) > 25
    for cid in ids:
        assert sum(bool(c.__discord_ui_compiled_template__.fullmatch(cid))
                   for c in registered) == 1, cid


def test_the_leaderboard_turns_with_arrows_around_the_page_number():
    from utils.leaderboard_views import LeaderboardView
    row = {"rank": 1, "member_id": 5, "level": 1, "xp": 100}

    def buttons(page, pages):
        view = LeaderboardView({"page": page, "pages": pages, "own_rank": None, "rows": [row]},
                               5, "fr")
        return [(b.get("label"), "emoji" in b, b["disabled"]) for row in view.to_components()
                if row["type"] == 1 for b in row["components"]]
    assert buttons(1, 4) == [(None, True, True), ("1/4", False, True), (None, True, False)]
    assert buttons(4, 4) == [(None, True, False), ("4/4", False, True), (None, True, True)]
    assert buttons(1, 1) == []


def test_the_panel_offers_only_available_sources():
    view = panel.LevelsConfigView(None, "fr", available=["message", "voice"])
    select = next(i for i in view.walk_children() if isinstance(i, panel.LevelsConfigSelect))
    assert [o.value for o in select.item.options] == ["message", "voice"]


def fake_interaction(config):
    saved = {}

    async def save(guild_id, module_id, new, **kwargs):
        saved.clear()
        saved.update(new)
        return True, None
    manager = NS(get_module_config=AsyncMock(return_value=config), save_module_config=save)
    interaction = NS(client=NS(module_manager=manager, db=NS()), guild_id=900,
                     channel_id=5, user=NS(id=1), locale="fr", response=NS(
                         is_done=lambda: True), edit_original_response=AsyncMock())
    return interaction, saved


def submit(modal, xp, *roles, name=""):
    modal.name._value = name
    modal.numbers["xp"][0]._value = xp
    modal.roles._values = [NS(id=r) for r in roles]
    return modal.on_submit


async def test_creating_changing_and_deleting_levels(monkeypatch):
    monkeypatch.setattr(panel, "check_guild_perms", AsyncMock(return_value=True))
    monkeypatch.setattr(panel, "external_view", lambda *a, **k: None)
    monkeypatch.setattr(panel, "refuse_unassignable_roles", AsyncMock(return_value=False))
    monkeypatch.setattr(panel, "say", say := AsyncMock())
    stored = {"state": "active", "levels": LEVELS}
    config = normalize_config(stored)

    interaction, saved = fake_interaction(stored)
    await submit(panel.LevelModal("fr", config), "1 500", 3, 4, name=" Pro ")(interaction)
    assert saved["levels"][-1] == {"xp": 1500, "name": "Pro", "role_ids": [3, 4]} and len(saved["levels"]) == 3
    interaction, saved = fake_interaction(stored)
    await submit(panel.LevelModal("fr", config), "300")(interaction)      # taken: refused
    assert not saved and "300" in say.await_args.args[1]
    await submit(panel.LevelModal("fr", config, config["levels"][0]), "120", 1)(interaction)
    assert normalize_config(saved)["levels"] == [
        {"xp": 120, "name": None, "role_ids": [1]}, {"xp": 300, "name": None, "role_ids": [2]}]

    interaction, saved = fake_interaction(stored)
    interaction.data = {"values": ["100"]}
    await panel.LevelsConfigSelect("level_remove").callback(interaction)
    assert saved["levels"] == [{"xp": 300, "name": None, "role_ids": [2]}]
    await panel.LevelsConfigButton("example").callback(interaction)       # keeps the server's own
    assert len(saved["levels"]) == 2
    interaction, saved = fake_interaction({"state": "active"})
    await panel.LevelsConfigButton("example").callback(interaction)
    assert [e["xp"] for e in saved["levels"]] == list(EXAMPLE)


async def test_picking_ways_to_announce(monkeypatch):
    monkeypatch.setattr(panel, "check_guild_perms", AsyncMock(return_value=True))
    monkeypatch.setattr(panel, "external_view", lambda *a, **k: None)
    interaction, saved = fake_interaction({"state": "active", "announce": ["same"]})
    interaction.data = {"values": ["channel", "dm"]}
    await panel.LevelsConfigSelect("mode").callback(interaction)
    assert saved["announce"] == ["dm"]                # the channel is asked for first
    view = interaction.edit_original_response.await_args.kwargs["view"]
    assert any(isinstance(i, panel.LevelsConfigChannels) for i in view.walk_children())
    interaction, saved = fake_interaction({"state": "active", "announce": ["dm"]})
    interaction.data = {"values": ["5"]}
    await panel.LevelsConfigChannels("announce").callback(interaction)
    assert normalize_config(saved)["announce"] == ["channel", "dm"]
    interaction.data = {"values": []}
    await panel.LevelsConfigSelect("mode").callback(interaction)
    assert saved["announce"] == []


def test_texts_exist_in_the_five_languages():
    def keys(node, prefix=""):
        for key, value in node.items():
            if isinstance(value, dict):
                yield from keys(value, f"{prefix}{key}.")
            else:
                yield prefix + key, sorted(re.findall(r"\{\w+\}", value))
    found = []
    for locale in LOCALES:
        data = json.loads(Path(f"locales/{locale}.json").read_text(encoding="utf-8"))
        found.append({name: dict(keys(node)) for name, node in (
            ("module", data["modules"]["levels"]), ("activity", data["activity"]),
            ("actions", data["actions"]["levels"]), ("commands", data["commands"]["levels"]))})
    assert all(other == found[0] for other in found)
