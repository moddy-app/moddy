"""Temporary voice channels — pure rules, config, views, service lifecycle, i18n.

No gateway, no database: the service runs against an in-memory stand-in for the
``temp_voice_*`` repository and fake Discord objects, so the properties that
matter are checked on the real code:

- a locked / hidden / blocked channel really denies what it claims, and the
  owner and the bot are never locked out (`TestOverwrites`);
- a channel deleted while the bot was down is still deleted, and one that
  filled up in the meantime is not (`TestRecovery`, `TestSweep`);
- a member creates one channel, not a flood (`TestCreation`);
- every panel control refuses a stranger (`TestPanelAuth`);
- every string the code can ask for exists in the five languages (`TestI18n`).
"""

import asyncio
import json
import os
import pathlib
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

os.environ.setdefault("DISCORD_TOKEN", "test-token")

import discord  # noqa: E402

from modules.temp_voice import TempVoiceConfig, TempVoiceModule  # noqa: E402
from services.temp_voice_service import TempVoiceError, TempVoiceService  # noqa: E402
from core.tempvoice import rules, template  # noqa: E402
from core.tempvoice.config import (  # noqa: E402
    ACTIONS, CONFIG_DEFAULTS, EMPTY_DELAYS, action_enabled, config_problems,
    normalize_config,
)
from utils import emojis as E  # noqa: E402
from utils import temp_voice_views as views  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
GUILD_ID = 111111111111111111
EVERYONE_ID = GUILD_ID
BOT_ID = 999999999999999999
OWNER_ID = 222222222222222222
OTHER_ID = 333333333333333333
THIRD_ID = 444444444444444444
CREATOR_ID = 555555555555555555


@pytest.fixture(autouse=True, scope="module")
def _translations():
    from utils.i18n import i18n
    i18n.load_translations()


# =========================================================================== #
# Pure core
# =========================================================================== #

class TestConfig:
    def test_defaults_are_a_valid_but_unconfigured_module(self):
        config = normalize_config({})
        assert config["creator_channel_ids"] == []
        assert config_problems(config) == ["creator_required"]

    def test_garbage_never_raises_and_falls_back(self):
        config = normalize_config({
            "creator_channel_ids": "nope", "category_id": "x", "name_template": 12,
            "default_limit": "lots", "max_limit": -4, "actions": ["rename", "fly"],
            "empty_delay": 7, "max_per_user": 99, "owner_left": "explode",
            "waiting_room": 3, "manager_role_ids": [None, "12"], "logs_channel_id": "abc"})
        assert config["creator_channel_ids"] == []
        assert config["category_id"] is None
        assert config["empty_delay"] in EMPTY_DELAYS
        assert config["owner_left"] in ("claim", "transfer", "keep")
        assert config["waiting_room"] in ("off", "optional", "auto")
        assert set(config["actions"]) <= set(ACTIONS)
        assert config["logs_channel_id"] is None

    def test_creators_are_capped_and_deduplicated(self):
        config = normalize_config({"creator_channel_ids": [str(i) for i in (1, 1, 2, 3, 4, 5, 6, 7)]})
        assert config["creator_channel_ids"] == [1, 2, 3, 4, 5]

    def test_unknown_keys_survive(self):
        config = normalize_config({"creator_channel_ids": [1], "state": "paused", "app": "x"})
        assert config["state"] == "paused"

    def test_a_starting_limit_above_the_maximum_is_brought_down_to_it(self):
        config = normalize_config({"creator_channel_ids": [1], "default_limit": 20, "max_limit": 10})
        assert config["default_limit"] == 10
        assert config_problems(config) == []

    def test_actions_can_be_switched_off(self):
        config = normalize_config({"creator_channel_ids": [1], "actions": ["rename"]})
        assert action_enabled(config, "rename")
        assert not action_enabled(config, "delete")

    def test_schema_describes_every_default(self):
        assert set(CONFIG_DEFAULTS) <= set(TempVoiceConfig.model_fields)


class TestTemplate:
    def test_resolves_placeholders_once(self):
        assert template.resolve_name("Room of {user}", display_name="Alex", username="alex", count=3) == "Room of Alex"
        assert template.resolve_name("{username}-{count}", display_name="A", username="al", count=3) == "al-3"

    def test_a_name_that_contains_a_placeholder_is_not_expanded_again(self):
        name = template.resolve_name("{user}", display_name="{count}", username="u", count=9)
        assert name == "{count}"

    def test_control_and_bidi_characters_are_stripped(self):
        name = template.clean_name("a\u202eb\u200bc\x07 d")
        assert name == "abc d"

    def test_empty_result_falls_back_to_something_usable(self):
        name = template.resolve_name("{user}", display_name="\u200b", username="", count=1, fallback="Lobby")
        assert name == "Lobby"

    def test_name_is_capped_at_discords_limit(self):
        assert len(template.resolve_name("{user}", display_name="x" * 500, username="u", count=1)) <= 100

    def test_prefix_and_name_fit_together(self):
        assert len(template.fit_name("Waiting · ", "y" * 200)) <= 100


class TestOverwrites:
    def _by_target(self, specs):
        return {s.target_id: s for s in specs}

    def test_open_channel_denies_nothing_to_everyone(self):
        specs = self._by_target(rules.channel_overwrites(
            everyone_id=EVERYONE_ID, bot_id=BOT_ID, owner_id=OWNER_ID, locked=False, hidden=False))
        assert specs[EVERYONE_ID].deny == frozenset()

    def test_locked_channel_denies_connect_but_not_the_owner(self):
        specs = self._by_target(rules.channel_overwrites(
            everyone_id=EVERYONE_ID, bot_id=BOT_ID, owner_id=OWNER_ID, locked=True, hidden=False))
        assert "connect" in specs[EVERYONE_ID].deny
        assert "connect" in specs[OWNER_ID].allow

    def test_hidden_channel_denies_view(self):
        specs = self._by_target(rules.channel_overwrites(
            everyone_id=EVERYONE_ID, bot_id=BOT_ID, owner_id=OWNER_ID, locked=False, hidden=True))
        assert "view_channel" in specs[EVERYONE_ID].deny

    def test_the_bot_keeps_what_it_needs_whatever_is_locked(self):
        specs = self._by_target(rules.channel_overwrites(
            everyone_id=EVERYONE_ID, bot_id=BOT_ID, owner_id=OWNER_ID, locked=True, hidden=True))
        needed = {"view_channel", "connect", "manage_channels", "move_members", "send_messages"}
        assert needed <= specs[BOT_ID].allow

    def test_a_block_beats_an_invitation(self):
        specs = self._by_target(rules.channel_overwrites(
            everyone_id=EVERYONE_ID, bot_id=BOT_ID, owner_id=OWNER_ID, locked=True, hidden=False,
            allowed=[OTHER_ID], blocked=[OTHER_ID]))
        assert specs[OTHER_ID].allow == frozenset()
        assert "connect" in specs[OTHER_ID].deny

    def test_the_owner_and_the_bot_can_never_be_blocked(self):
        specs = self._by_target(rules.channel_overwrites(
            everyone_id=EVERYONE_ID, bot_id=BOT_ID, owner_id=OWNER_ID, locked=False, hidden=False,
            blocked=[OWNER_ID, BOT_ID]))
        assert specs[OWNER_ID].allow and not specs[OWNER_ID].deny
        assert specs[BOT_ID].allow and not specs[BOT_ID].deny

    def test_disabled_features_are_denied_to_everyone(self):
        specs = self._by_target(rules.channel_overwrites(
            everyone_id=EVERYONE_ID, bot_id=BOT_ID, owner_id=OWNER_ID, locked=False, hidden=False,
            disabled_features=["camera", "soundboard"]))
        assert {"stream", "use_soundboard"} <= specs[EVERYONE_ID].deny

    def test_waiting_room_lets_everyone_in_and_silences_them(self):
        specs = self._by_target(rules.waiting_room_overwrites(
            everyone_id=EVERYONE_ID, bot_id=BOT_ID, blocked=[OTHER_ID]))
        assert {"view_channel", "connect"} <= specs[EVERYONE_ID].allow
        assert "speak" in specs[EVERYONE_ID].deny
        assert "connect" in specs[OTHER_ID].deny


class TestLimitParsing:
    @pytest.mark.parametrize("text,expected", [("", 0), ("0", 0), (" 5 ", 5), ("99", 99), ("illimité", 0)])
    def test_valid(self, text, expected):
        assert rules.parse_limit(text, 99) == expected

    @pytest.mark.parametrize("text,reason", [("abc", "not_a_number"), ("1", "too_low"), ("-3", "too_low"),
                                             ("120", "too_high")])
    def test_invalid(self, text, reason):
        with pytest.raises(ValueError, match=reason):
            rules.parse_limit(text, 99)

    def test_server_maximum_applies(self):
        with pytest.raises(ValueError, match="too_high"):
            rules.parse_limit("12", 10)


class TestWhoMayDoWhat:
    def test_owner_manager_role_and_manage_guild_may_manage(self):
        base = dict(owner_id=OWNER_ID, manager_role_ids=[7], role_ids=[], manage_guild=False)
        assert rules.can_manage(user_id=OWNER_ID, **base)
        assert rules.can_manage(user_id=OTHER_ID, **{**base, "role_ids": [7]})
        assert rules.can_manage(user_id=OTHER_ID, **{**base, "manage_guild": True})
        assert not rules.can_manage(user_id=OTHER_ID, **base)

    def test_claim_needs_an_absent_owner_a_present_claimer_and_the_setting(self):
        ok = dict(owner_id=OWNER_ID, claimer_id=OTHER_ID, present_ids=[OTHER_ID], owner_left="claim")
        assert rules.can_claim(**ok)
        assert not rules.can_claim(**{**ok, "owner_left": "keep"})
        assert not rules.can_claim(**{**ok, "present_ids": [OTHER_ID, OWNER_ID]})
        assert not rules.can_claim(**{**ok, "present_ids": []})

    def test_next_owner_skips_the_excluded(self):
        assert rules.next_owner([OWNER_ID, OTHER_ID], exclude=[OWNER_ID]) == OTHER_ID
        assert rules.next_owner([OWNER_ID], exclude=[OWNER_ID]) is None

    def test_deletion_due(self):
        assert not rules.deletion_due(None, 30, 1000.0)
        assert not rules.deletion_due(990.0, 30, 1000.0)
        assert rules.deletion_due(970.0, 30, 1000.0)
        assert rules.deletion_due(1000.0, 0, 1000.0)


# =========================================================================== #
# Fakes
# =========================================================================== #

class FakeRepo:
    """In-memory stand-in for ``TempVoiceRepository`` (same method names)."""

    def __init__(self):
        self.channels = {}
        self.access = []
        self.logs = []

    async def tv_create_channel(self, *, channel_id, guild_id, owner_id, name, user_limit=0,
                                locked=False, hidden=False, creator_channel_id=None):
        if channel_id in self.channels:
            return None
        self.channels[channel_id] = {
            "channel_id": channel_id, "guild_id": guild_id, "owner_id": owner_id,
            "creator_channel_id": creator_channel_id, "name": name, "user_limit": user_limit,
            "locked": locked, "hidden": hidden, "waiting_channel_id": None,
            "panel_message_id": None, "created_at": datetime.now(timezone.utc), "empty_since": None}
        return dict(self.channels[channel_id])

    async def tv_get_channel(self, channel_id):
        row = self.channels.get(channel_id)
        return dict(row) if row else None

    async def tv_list_channels(self, guild_id=None):
        return [dict(r) for r in self.channels.values() if guild_id in (None, r["guild_id"])]

    async def tv_list_owned(self, guild_id, owner_id):
        return [dict(r) for r in self.channels.values()
                if r["guild_id"] == guild_id and r["owner_id"] == owner_id]

    async def tv_count_channels(self, guild_id):
        return sum(1 for r in self.channels.values() if r["guild_id"] == guild_id)

    async def tv_update_channel(self, channel_id, **fields):
        if channel_id not in self.channels:
            return False
        self.channels[channel_id].update(fields)
        return True

    async def tv_delete_channel(self, channel_id):
        self.access = [a for a in self.access if a["channel_id"] != channel_id]
        return self.channels.pop(channel_id, None) is not None

    async def tv_mark_empty(self, channel_id):
        row = self.channels.get(channel_id)
        if row is None:
            return None
        row["empty_since"] = row["empty_since"] or datetime.now(timezone.utc)
        return row["empty_since"]

    async def tv_mark_occupied(self, channel_id):
        if channel_id in self.channels:
            self.channels[channel_id]["empty_since"] = None

    async def tv_list_empty(self):
        return [dict(r) for r in self.channels.values() if r["empty_since"] is not None]

    async def tv_set_access(self, channel_id, user_id, kind, added_by=None):
        opposite = {"allow": "deny", "deny": "allow"}.get(kind)
        self.access = [a for a in self.access if not (
            a["channel_id"] == channel_id and a["user_id"] == user_id and a["kind"] in (opposite, kind))]
        self.access.append({"channel_id": channel_id, "user_id": user_id, "kind": kind,
                            "added_by": added_by, "created_at": datetime.now(timezone.utc)})

    async def tv_remove_access(self, channel_id, user_id, kind):
        before = len(self.access)
        self.access = [a for a in self.access if not (
            a["channel_id"] == channel_id and a["user_id"] == user_id and a["kind"] == kind)]
        return len(self.access) < before

    async def tv_list_access(self, channel_id, kind=None):
        return [dict(a) for a in self.access
                if a["channel_id"] == channel_id and kind in (None, a["kind"])]

    async def tv_has_access(self, channel_id, user_id, kind):
        return any(a["channel_id"] == channel_id and a["user_id"] == user_id and a["kind"] == kind
                   for a in self.access)

    async def tv_add_log(self, guild_id, action, **kw):
        self.logs.append({"guild_id": guild_id, "action": action, **kw})

    async def tv_prune_logs(self, retention_days=30):
        return 0


class FakeRole:
    def __init__(self, role_id):
        self.id = role_id


class FakeMember:
    def __init__(self, user_id, guild, *, bot=False, manage_guild=False, roles=()):
        self.id = user_id
        self.guild = guild
        self.bot = bot
        self.name = f"user{user_id % 1000}"
        self.display_name = f"User{user_id % 1000}"
        self.mention = f"<@{user_id}>"
        self.roles = [FakeRole(r) for r in roles]
        self.guild_permissions = discord.Permissions(manage_guild=manage_guild)
        self.voice = None

    async def move_to(self, channel, *, reason=None):
        old = self.voice.channel if self.voice else None
        if old is not None:
            old.voice_states.pop(self.id, None)
        if channel is None:
            self.voice = None
            return
        channel.voice_states[self.id] = object()
        self.voice = SimpleNamespace(channel=channel)


class FakeMessage:
    _next = 1000

    def __init__(self):
        FakeMessage._next += 1
        self.id = FakeMessage._next

    async def edit(self, **kw):
        return self

    async def delete(self):
        return None


class FakeVoiceChannel:
    _next = 5000

    def __init__(self, guild, name, *, user_limit=0, overwrites=None, category=None):
        FakeVoiceChannel._next += 1
        self.id = FakeVoiceChannel._next
        self.guild = guild
        self.name = name
        self.user_limit = user_limit
        self.category = category
        self.bitrate = 64000
        self.voice_states = {}
        self.sent = []
        self.deleted = False
        self._overwrites = dict(overwrites or {})

    def permissions_for(self, member):
        return discord.Permissions.all()

    def overwrites_for(self, target):
        return self._overwrites.get(target, discord.PermissionOverwrite())

    async def set_permissions(self, target, *, overwrite=None, reason=None):
        if overwrite is None:
            self._overwrites.pop(target, None)
        else:
            self._overwrites[target] = overwrite

    async def edit(self, **kw):
        for key, value in kw.items():
            if key in ("name", "user_limit"):
                setattr(self, key, value)

    async def send(self, content=None, **kw):
        message = FakeMessage()
        self.sent.append((content, kw))
        return message

    def get_partial_message(self, message_id):
        return FakeMessage()

    async def delete(self, *, reason=None):
        self.deleted = True
        self.guild.channels.pop(self.id, None)
        for uid in list(self.voice_states):
            member = self.guild.members.get(uid)
            if member is not None:
                member.voice = None
        self.voice_states.clear()


class FakeGuild:
    def __init__(self):
        self.id = GUILD_ID
        self.channels = {}
        self.members = {}
        self.roles = {}
        self.default_role = FakeRole(EVERYONE_ID)
        self.bitrate_limit = 96000
        self.name = "Test Guild"
        self.preferred_locale = discord.Locale.american_english
        self.me = FakeMember(BOT_ID, self, bot=True)
        self.me.guild_permissions = discord.Permissions.all()
        self.members[BOT_ID] = self.me

    def add_member(self, user_id, **kw):
        member = FakeMember(user_id, self, **kw)
        self.members[user_id] = member
        return member

    def get_member(self, user_id):
        return self.members.get(user_id)

    def add_role(self, role_id):
        return self.roles.setdefault(role_id, FakeRole(role_id))

    def get_role(self, role_id):
        return self.default_role if role_id == EVERYONE_ID else self.roles.get(role_id)

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    async def fetch_channel(self, channel_id):
        channel = self.channels.get(channel_id)
        if channel is None:
            raise discord.NotFound(SimpleNamespace(status=404, reason="nf"), "gone")
        return channel

    async def create_voice_channel(self, name, *, overwrites=None, category=None, user_limit=0, **kw):
        channel = FakeVoiceChannel(self, name, user_limit=user_limit or 0, overwrites=overwrites,
                                   category=category)
        self.channels[channel.id] = channel
        return channel

    def add_voice_channel(self, name="Join to create"):
        channel = FakeVoiceChannel(self, name)
        self.channels[channel.id] = channel
        return channel


class FakeModule:
    def __init__(self, settings):
        self.enabled = True
        self.settings = settings


class FakeBot:
    def __init__(self, guild, config=None):
        self.guild = guild
        self.db = FakeRepo()
        self.stats = None
        self.notifications = None
        self.module_manager = SimpleNamespace(get_module_instance=self._module)
        self.settings = normalize_config({"creator_channel_ids": [CREATOR_ID], **(config or {})})

    async def _module(self, guild_id, module_id):
        return FakeModule(self.settings)

    def get_guild(self, guild_id):
        return self.guild if guild_id == self.guild.id else None

    def get_channel(self, channel_id):
        return self.guild.channels.get(channel_id)


@pytest.fixture
def world():
    guild = FakeGuild()
    creator = guild.add_voice_channel()
    bot = FakeBot(guild)
    bot.settings = normalize_config({"creator_channel_ids": [creator.id]})
    service = TempVoiceService(bot)
    service.set_creators(guild.id, [creator.id])
    bot.temp_voice = service

    async def lang(*a, **k):
        return "en-US"
    service.locale = lang
    return SimpleNamespace(guild=guild, creator=creator, bot=bot, service=service, db=bot.db)


async def join_creator(world, member):
    await member.move_to(world.creator)
    await world.service.create_for(member, world.creator, world.bot.settings)
    return next(r for r in world.db.channels.values() if r["owner_id"] == member.id)


# =========================================================================== #
# Creation
# =========================================================================== #

class TestCreation:
    async def test_joining_the_creator_creates_a_named_channel_and_moves_the_member(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        assert channel.name == owner.display_name
        assert owner.voice.channel is channel
        assert record["owner_id"] == OWNER_ID
        assert world.service.is_temp(channel.id)

    async def test_the_panel_is_posted_in_the_channel_chat(self, world):
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        channel = world.guild.channels[record["channel_id"]]
        assert channel.sent and "view" in channel.sent[0][1]
        assert world.db.channels[channel.id]["panel_message_id"]

    async def test_the_owner_overwrite_and_the_bot_overwrite_are_set_at_creation(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        assert channel.overwrites_for(owner).connect is True
        assert channel.overwrites_for(world.guild.me).manage_channels is True

    async def test_default_limit_and_locked_start_are_applied(self, world):
        world.bot.settings = normalize_config({"creator_channel_ids": [world.creator.id],
                                               "default_limit": 4, "default_locked": True})
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        assert channel.user_limit == 4
        assert channel.overwrites_for(world.guild.default_role).connect is False

    async def test_a_member_already_owning_a_channel_is_taken_back_to_it(self, world):
        owner = world.guild.add_member(OWNER_ID)
        first = await join_creator(world, owner)
        await owner.move_to(world.creator)
        again = await world.service.create_for(owner, world.creator, world.bot.settings)
        assert again.id == first["channel_id"]
        assert len(world.db.channels) == 1
        assert owner.voice.channel.id == first["channel_id"]

    async def test_two_per_member_when_the_server_allows_it(self, world):
        world.bot.settings = normalize_config({"creator_channel_ids": [world.creator.id],
                                               "max_per_user": 2})
        owner = world.guild.add_member(OWNER_ID)
        await join_creator(world, owner)
        await owner.move_to(world.creator)
        await world.service.create_for(owner, world.creator, world.bot.settings)
        assert len(world.db.channels) == 2

    async def test_a_creation_is_logged(self, world):
        await join_creator(world, world.guild.add_member(OWNER_ID))
        assert [log["action"] for log in world.db.logs] == ["created"]

    async def test_missing_manage_roles_creates_nothing(self, world):
        world.guild.me.guild_permissions = discord.Permissions(manage_channels=True, move_members=True)
        owner = world.guild.add_member(OWNER_ID)
        await owner.move_to(world.creator)
        assert await world.service.create_for(owner, world.creator, world.bot.settings) is None
        assert not world.db.channels

    async def test_a_voice_event_on_the_creator_channel_goes_through_the_listener(self, world):
        owner = world.guild.add_member(OWNER_ID)
        before = SimpleNamespace(channel=None)
        await owner.move_to(world.creator)
        after = SimpleNamespace(channel=world.creator)
        await world.service.on_voice_state(owner, before, after)
        assert len(world.db.channels) == 1

    async def test_a_bot_joining_the_creator_creates_nothing(self, world):
        robot = world.guild.add_member(777, bot=True)
        await robot.move_to(world.creator)
        await world.service.on_voice_state(robot, SimpleNamespace(channel=None),
                                           SimpleNamespace(channel=world.creator))
        assert not world.db.channels

    async def test_moddy_itself_counts_as_a_member_it_is_the_staff_test_account(self, world):
        """`d.join` puts Moddy in a creator channel: it gets a channel like anyone."""
        me = world.guild.me
        await me.move_to(world.creator)
        await world.service.on_voice_state(me, SimpleNamespace(channel=None),
                                           SimpleNamespace(channel=world.creator))
        assert len(world.db.channels) == 1
        assert next(iter(world.db.channels.values()))["owner_id"] == me.id

    def test_only_other_bots_are_left_out_of_the_head_count(self, world):
        from services.temp_voice_service import TempVoiceService
        robot = world.guild.add_member(777, bot=True)
        human = world.guild.add_member(778)
        channel = world.creator
        for member in (robot, human, world.guild.me):
            channel.voice_states[member.id] = object()
        assert TempVoiceService.is_other_bot(robot)
        assert not TempVoiceService.is_other_bot(world.guild.me)
        assert not TempVoiceService.is_other_bot(human)
        assert sorted(TempVoiceService.humans(channel)) == sorted([human.id, world.guild.me.id])


# =========================================================================== #
# Emptiness, deletion, sweeper, recovery
# =========================================================================== #

class TestSweep:
    async def _owner_leaves(self, world, owner, record):
        channel = world.guild.channels[record["channel_id"]]
        await owner.move_to(None)
        await world.service.on_voice_state(owner, SimpleNamespace(channel=channel),
                                           SimpleNamespace(channel=None))
        return channel

    async def test_an_emptied_channel_is_marked_not_deleted_when_there_is_a_delay(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = await self._owner_leaves(world, owner, record)
        assert not channel.deleted
        assert world.db.channels[channel.id]["empty_since"] is not None

    async def test_delay_zero_deletes_at_once(self, world):
        world.bot.settings = normalize_config({"creator_channel_ids": [world.creator.id], "empty_delay": 0})
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = await self._owner_leaves(world, owner, record)
        assert channel.deleted
        assert not world.db.channels
        assert not world.service.is_temp(channel.id)

    async def test_the_sweeper_deletes_only_what_is_due(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = await self._owner_leaves(world, owner, record)
        assert await world.service.sweep() == 0 and not channel.deleted
        world.db.channels[channel.id]["empty_since"] = datetime.now(timezone.utc) - timedelta(seconds=120)
        assert await world.service.sweep() == 1
        assert channel.deleted and not world.db.channels

    async def test_a_channel_someone_joined_meanwhile_is_kept(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = await self._owner_leaves(world, owner, record)
        world.db.channels[channel.id]["empty_since"] = datetime.now(timezone.utc) - timedelta(hours=1)
        other = world.guild.add_member(OTHER_ID)
        await other.move_to(channel)          # the join event has not reached us yet
        assert await world.service.sweep() == 0
        assert not channel.deleted
        assert world.db.channels[channel.id]["empty_since"] is None

    async def test_joining_clears_the_countdown(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = await self._owner_leaves(world, owner, record)
        await owner.move_to(channel)
        await world.service.on_voice_state(owner, SimpleNamespace(channel=None),
                                           SimpleNamespace(channel=channel))
        assert world.db.channels[channel.id]["empty_since"] is None

    async def test_bots_do_not_keep_a_channel_alive(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        robot = world.guild.add_member(777, bot=True)
        await robot.move_to(channel)
        await self._owner_leaves(world, owner, record)
        assert world.db.channels[channel.id]["empty_since"] is not None

    async def test_a_channel_deleted_by_hand_loses_its_row(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        await channel.delete()
        await world.service.on_channel_delete(channel)
        assert not world.db.channels
        assert not world.service.is_temp(channel.id)


class TestRecovery:
    async def test_a_channel_that_vanished_while_the_bot_was_down_loses_its_row(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        del world.guild.channels[record["channel_id"]]
        report = await world.service.reconcile()
        assert report["gone"] == 1 and not world.db.channels

    async def test_a_channel_that_emptied_while_the_bot_was_down_is_marked(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        await owner.move_to(None)
        report = await world.service.reconcile()
        assert report["empty"] == 1
        assert world.db.channels[record["channel_id"]]["empty_since"] is not None

    async def test_a_channel_that_filled_up_is_cleared(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        world.db.channels[record["channel_id"]]["empty_since"] = datetime.now(timezone.utc)
        report = await world.service.reconcile()
        assert report["busy"] == 1
        assert world.db.channels[record["channel_id"]]["empty_since"] is None

    async def test_hydrate_restores_the_registry_after_a_restart(self, world):
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        fresh = TempVoiceService(world.bot)
        assert not fresh.is_temp(record["channel_id"])
        await fresh.hydrate()
        assert fresh.is_temp(record["channel_id"])

    async def test_one_broken_row_does_not_stop_the_recovery(self, world):
        a = await join_creator(world, world.guild.add_member(OWNER_ID))
        b = await join_creator(world, world.guild.add_member(OTHER_ID))
        original = world.service._channel

        async def flaky(guild, channel_id):
            if channel_id == a["channel_id"]:
                raise RuntimeError("boom")
            return await original(guild, channel_id)
        world.service._channel = flaky
        report = await world.service.reconcile()
        assert report["busy"] + report["empty"] >= 1
        assert b["channel_id"] in world.db.channels


# =========================================================================== #
# Settings, members, waiting room
# =========================================================================== #

class TestOwnerActions:
    async def test_lock_denies_connect_to_everyone(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        await world.service.set_locked(world.guild, record, True, actor_id=OWNER_ID)
        channel = world.guild.channels[record["channel_id"]]
        assert channel.overwrites_for(world.guild.default_role).connect is False
        assert world.db.channels[channel.id]["locked"] is True

    async def test_hiding_keeps_the_people_already_inside(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        guest = world.guild.add_member(OTHER_ID)
        await guest.move_to(channel)
        await world.service.set_hidden(world.guild, record, True, actor_id=OWNER_ID)
        assert channel.overwrites_for(world.guild.default_role).view_channel is False
        assert channel.overwrites_for(guest).view_channel is True
        assert await world.db.tv_has_access(channel.id, OTHER_ID, "temp")

    async def test_the_temporary_access_ends_when_the_guest_leaves(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        guest = world.guild.add_member(OTHER_ID)
        await guest.move_to(channel)
        await world.service.set_hidden(world.guild, record, True, actor_id=OWNER_ID)
        await guest.move_to(None)
        await world.service.on_voice_state(guest, SimpleNamespace(channel=channel),
                                           SimpleNamespace(channel=None))
        assert not await world.db.tv_has_access(channel.id, OTHER_ID, "temp")
        assert channel.overwrites_for(guest).view_channel is None

    async def test_limit_is_applied_and_stored(self, world):
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        await world.service.set_limit(world.guild, record, 6, actor_id=OWNER_ID)
        assert world.guild.channels[record["channel_id"]].user_limit == 6
        assert world.db.channels[record["channel_id"]]["user_limit"] == 6

    async def test_rename_cleans_the_name_and_stops_after_two_in_ten_minutes(self, world):
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        await world.service.rename(world.guild, record, "  New \u202ename ", actor_id=OWNER_ID)
        assert world.guild.channels[record["channel_id"]].name == "New name"
        await world.service.rename(world.guild, record, "Other", actor_id=OWNER_ID)
        with pytest.raises(TempVoiceError) as caught:
            await world.service.rename(world.guild, record, "Third", actor_id=OWNER_ID)
        assert caught.value.key == "rename_limited"

    async def test_an_empty_name_is_refused(self, world):
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        with pytest.raises(TempVoiceError) as caught:
            await world.service.rename(world.guild, record, "\u200b  ", actor_id=OWNER_ID)
        assert caught.value.key == "name_empty"

    async def test_block_disconnects_and_denies(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        guest = world.guild.add_member(OTHER_ID)
        await guest.move_to(channel)
        await world.service.block(world.guild, record, OTHER_ID, actor_id=OWNER_ID)
        assert guest.voice is None
        assert channel.overwrites_for(guest).connect is False
        assert await world.db.tv_has_access(channel.id, OTHER_ID, "deny")

    async def test_a_blocked_member_who_gets_in_anyway_is_removed(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        guest = world.guild.add_member(OTHER_ID)
        await world.db.tv_set_access(channel.id, OTHER_ID, "deny", OWNER_ID)
        await guest.move_to(channel)             # e.g. an administrator, walking through the overwrite
        await world.service.on_voice_state(guest, SimpleNamespace(channel=None),
                                           SimpleNamespace(channel=channel))
        assert guest.voice is None

    async def test_invite_allows_even_a_locked_channel_and_unblocks(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        world.guild.add_member(OTHER_ID)
        await world.service.block(world.guild, record, OTHER_ID, actor_id=OWNER_ID)
        await world.service.invite(world.guild, record, OTHER_ID, actor_id=OWNER_ID)
        assert not await world.db.tv_has_access(channel.id, OTHER_ID, "deny")
        assert await world.db.tv_has_access(channel.id, OTHER_ID, "allow")
        assert channel.overwrites_for(world.guild.get_member(OTHER_ID)).connect is True

    async def test_nobody_can_block_the_owner_or_a_bot(self, world):
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        world.guild.add_member(777, bot=True)
        for target, key in ((OWNER_ID, "target_is_owner"), (777, "target_is_bot")):
            with pytest.raises(TempVoiceError) as caught:
                await world.service.block(world.guild, record, target, actor_id=OWNER_ID)
            assert caught.value.key == key

    async def test_transfer_hands_over_the_controls(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        guest = world.guild.add_member(OTHER_ID)
        await guest.move_to(channel)
        await world.service.transfer(world.guild, record, OTHER_ID, actor_id=OWNER_ID)
        assert world.db.channels[channel.id]["owner_id"] == OTHER_ID
        assert channel.overwrites_for(guest).connect is True

    async def test_transfer_needs_the_target_inside(self, world):
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        world.guild.add_member(OTHER_ID)
        with pytest.raises(TempVoiceError) as caught:
            await world.service.transfer(world.guild, record, OTHER_ID, actor_id=OWNER_ID)
        assert caught.value.key == "not_in_channel"

    async def test_owner_leaving_transfers_when_the_server_chose_so(self, world):
        world.bot.settings = normalize_config({"creator_channel_ids": [world.creator.id],
                                               "owner_left": "transfer"})
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        guest = world.guild.add_member(OTHER_ID)
        await guest.move_to(channel)
        await owner.move_to(None)
        await world.service.on_voice_state(owner, SimpleNamespace(channel=channel),
                                           SimpleNamespace(channel=None))
        assert world.db.channels[channel.id]["owner_id"] == OTHER_ID

    async def test_claim_works_only_when_the_owner_is_gone(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        channel = world.guild.channels[record["channel_id"]]
        guest = world.guild.add_member(OTHER_ID)
        await guest.move_to(channel)
        with pytest.raises(TempVoiceError) as caught:
            await world.service.claim(world.guild, record, guest)
        assert caught.value.key == "owner_present"
        await owner.move_to(None)
        await world.service.claim(world.guild, record, guest)
        assert world.db.channels[channel.id]["owner_id"] == OTHER_ID

    async def test_a_claim_from_outside_the_channel_is_refused(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        outsider = world.guild.add_member(OTHER_ID)
        await owner.move_to(None)
        with pytest.raises(TempVoiceError) as caught:
            await world.service.claim(world.guild, record, outsider)
        assert caught.value.key == "claim_not_in_channel"

    async def test_actions_are_logged_with_their_actor(self, world):
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        await world.service.set_locked(world.guild, record, True, actor_id=OWNER_ID)
        assert world.db.logs[-1]["action"] == "locked" and world.db.logs[-1]["actor_id"] == OWNER_ID


class TestWaitingRoom:
    async def _open(self, world):
        world.bot.settings = normalize_config({"creator_channel_ids": [world.creator.id],
                                               "waiting_room": "optional"})
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        waiting = await world.service.open_waiting_room(world.guild, record, actor_id=OWNER_ID)
        record = await world.db.tv_get_channel(record["channel_id"])
        return owner, record, waiting

    async def test_opening_creates_a_linked_channel(self, world):
        owner, record, waiting = await self._open(world)
        assert record["waiting_channel_id"] == waiting.id
        assert world.service.is_waiting(waiting.id)

    async def test_it_refuses_when_the_server_has_none(self, world):
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        world.bot.settings = normalize_config({"creator_channel_ids": [world.creator.id],
                                               "waiting_room": "off"})
        with pytest.raises(TempVoiceError) as caught:
            await world.service.open_waiting_room(world.guild, record, actor_id=OWNER_ID)
        assert caught.value.key == "waiting_room_off"

    async def test_a_waiting_member_triggers_one_request_card(self, world):
        owner, record, waiting = await self._open(world)
        guest = world.guild.add_member(OTHER_ID)
        await guest.move_to(waiting)
        for _ in range(2):
            await world.service.on_voice_state(guest, SimpleNamespace(channel=None),
                                               SimpleNamespace(channel=waiting))
        main = world.guild.channels[record["channel_id"]]
        cards = [kw for _, kw in main.sent[1:] if "view" in kw]
        assert len(cards) == 1

    async def test_moddy_as_the_test_member_asks_like_anyone_despite_its_admin_rights(self, world):
        owner, record, waiting = await self._open(world)
        me = world.guild.me           # Administrator in the fake, like the dev bot
        await me.move_to(waiting)
        await world.service.on_voice_state(me, SimpleNamespace(channel=None),
                                           SimpleNamespace(channel=waiting))
        main = world.guild.channels[record["channel_id"]]
        cards = [kw for _, kw in main.sent[1:] if "view" in kw]
        assert len(cards) == 1
        assert me.voice.channel is waiting

    async def test_accepting_moves_the_member_in_with_a_temporary_access(self, world):
        owner, record, waiting = await self._open(world)
        guest = world.guild.add_member(OTHER_ID)
        await guest.move_to(waiting)
        await world.service.decide_request(world.guild, record, OTHER_ID, True, actor_id=OWNER_ID)
        main = world.guild.channels[record["channel_id"]]
        assert guest.voice.channel is main
        assert await world.db.tv_has_access(main.id, OTHER_ID, "temp")

    async def test_leaving_after_being_accepted_ends_the_access(self, world):
        owner, record, waiting = await self._open(world)
        guest = world.guild.add_member(OTHER_ID)
        await guest.move_to(waiting)
        await world.service.decide_request(world.guild, record, OTHER_ID, True, actor_id=OWNER_ID)
        main = world.guild.channels[record["channel_id"]]
        await guest.move_to(None)
        await world.service.on_voice_state(guest, SimpleNamespace(channel=main),
                                           SimpleNamespace(channel=None))
        assert not await world.db.tv_has_access(main.id, OTHER_ID, "temp")

    async def test_denying_disconnects_and_imposes_a_cooldown(self, world):
        owner, record, waiting = await self._open(world)
        guest = world.guild.add_member(OTHER_ID)
        await guest.move_to(waiting)
        await world.service.on_voice_state(guest, SimpleNamespace(channel=None),
                                           SimpleNamespace(channel=waiting))
        await world.service.decide_request(world.guild, record, OTHER_ID, False, actor_id=OWNER_ID)
        assert guest.voice is None
        await guest.move_to(waiting)
        await world.service.on_voice_state(guest, SimpleNamespace(channel=None),
                                           SimpleNamespace(channel=waiting))
        assert guest.voice is None            # turned away again, no new card
        main = world.guild.channels[record["channel_id"]]
        assert len([kw for _, kw in main.sent[1:] if "view" in kw]) == 1

    async def test_answering_after_the_requester_left_is_refused(self, world):
        owner, record, waiting = await self._open(world)
        world.guild.add_member(OTHER_ID)
        with pytest.raises(TempVoiceError) as caught:
            await world.service.decide_request(world.guild, record, OTHER_ID, True, actor_id=OWNER_ID)
        assert caught.value.key == "requester_left"

    async def test_a_blocked_member_is_turned_away_from_the_waiting_room(self, world):
        owner, record, waiting = await self._open(world)
        guest = world.guild.add_member(OTHER_ID)
        await world.db.tv_set_access(record["channel_id"], OTHER_ID, "deny", OWNER_ID)
        await guest.move_to(waiting)
        await world.service.on_voice_state(guest, SimpleNamespace(channel=None),
                                           SimpleNamespace(channel=waiting))
        assert guest.voice is None

    async def test_an_invited_member_walks_straight_in(self, world):
        owner, record, waiting = await self._open(world)
        guest = world.guild.add_member(OTHER_ID)
        await world.db.tv_set_access(record["channel_id"], OTHER_ID, "allow", OWNER_ID)
        await guest.move_to(waiting)
        await world.service.on_voice_state(guest, SimpleNamespace(channel=None),
                                           SimpleNamespace(channel=waiting))
        assert guest.voice.channel.id == record["channel_id"]

    async def test_deleting_the_channel_deletes_its_waiting_room(self, world):
        owner, record, waiting = await self._open(world)
        await world.service.delete_channel(world.guild, record, actor_id=OWNER_ID)
        assert waiting.deleted
        assert not world.service.is_waiting(waiting.id)

    async def test_closing_removes_the_waiting_room_only(self, world):
        owner, record, waiting = await self._open(world)
        await world.service.close_waiting_room(world.guild, record, actor_id=OWNER_ID)
        assert waiting.deleted
        assert record["channel_id"] in world.db.channels
        assert world.db.channels[record["channel_id"]]["waiting_channel_id"] is None


# =========================================================================== #
# Panel authorisation and rendering
# =========================================================================== #

def _interaction(world, member, channel_id):
    return SimpleNamespace(channel_id=channel_id, user=member, guild=world.guild,
                           client=world.bot, guild_id=GUILD_ID)


class TestPanelAuth:
    async def test_the_owner_resolves(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)
        resolved = await world.service.resolve(_interaction(world, owner, record["channel_id"]))
        assert resolved[0]["owner_id"] == OWNER_ID

    async def test_a_stranger_is_refused(self, world):
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        stranger = world.guild.add_member(OTHER_ID)
        with pytest.raises(TempVoiceError) as caught:
            await world.service.resolve(_interaction(world, stranger, record["channel_id"]))
        assert caught.value.key == "not_owner"

    async def test_a_manager_role_and_manage_server_are_accepted(self, world):
        world.bot.settings = normalize_config({"creator_channel_ids": [world.creator.id],
                                               "manager_role_ids": [42]})
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        by_role = world.guild.add_member(OTHER_ID, roles=[42])
        by_perm = world.guild.add_member(THIRD_ID, manage_guild=True)
        for member in (by_role, by_perm):
            await world.service.resolve(_interaction(world, member, record["channel_id"]))

    async def test_a_channel_that_is_not_temporary_is_refused(self, world):
        owner = world.guild.add_member(OWNER_ID)
        with pytest.raises(TempVoiceError) as caught:
            await world.service.resolve(_interaction(world, owner, 123))
        assert caught.value.key == "not_temp_channel"

    async def test_a_paused_module_is_refused(self, world):
        owner = world.guild.add_member(OWNER_ID)
        record = await join_creator(world, owner)

        async def off(guild_id, module_id):
            return None
        world.bot.module_manager.get_module_instance = off
        with pytest.raises(TempVoiceError) as caught:
            await world.service.resolve(_interaction(world, owner, record["channel_id"]))
        assert caught.value.key == "module_off"

    async def test_a_disabled_action_is_refused(self, world):
        world.bot.settings = normalize_config({"creator_channel_ids": [world.creator.id],
                                               "actions": ["rename"]})
        with pytest.raises(TempVoiceError) as caught:
            world.service.require_action(world.bot.settings, "delete")
        assert caught.value.key == "action_disabled"


class TestModerators:
    ROLE_ID, OTHER_ROLE_ID = 42, 43

    def _moderated(self, world, *role_ids):
        for role_id in role_ids:
            world.guild.add_role(role_id)
        world.bot.settings = normalize_config({"creator_channel_ids": [world.creator.id],
                                               "manager_role_ids": list(role_ids)})
        world.service.set_moderators(GUILD_ID, role_ids)

    @staticmethod
    def _access(channel, role):
        overwrite = channel.overwrites_for(role)
        return overwrite.view_channel, overwrite.connect

    async def test_they_get_into_a_locked_hidden_channel(self, world):
        self._moderated(world, self.ROLE_ID)
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        await world.service.set_locked(world.guild, record, True, actor_id=OWNER_ID)
        await world.service.set_hidden(world.guild, record, True, actor_id=OWNER_ID)
        channel = world.guild.get_channel(record["channel_id"])
        assert self._access(channel, world.guild.default_role) == (False, False)
        assert self._access(channel, world.guild.get_role(self.ROLE_ID)) == (True, True)

    async def test_a_deleted_role_does_not_stop_the_creation(self, world):
        self._moderated(world, self.ROLE_ID)
        world.guild.roles.clear()
        assert await join_creator(world, world.guild.add_member(OWNER_ID))

    async def test_live_channels_follow_a_change_of_roles(self, world):
        self._moderated(world, self.ROLE_ID)
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        channel = world.guild.get_channel(record["channel_id"])
        self._moderated(world, self.OTHER_ROLE_ID)
        for _ in range(5):
            await asyncio.sleep(0)
        assert self._access(channel, world.guild.get_role(self.ROLE_ID)) == (None, None)
        assert self._access(channel, world.guild.get_role(self.OTHER_ROLE_ID)) == (True, True)

    async def test_an_owner_cannot_block_one(self, world):
        self._moderated(world, self.ROLE_ID)
        record = await join_creator(world, world.guild.add_member(OWNER_ID))
        world.guild.add_member(OTHER_ID, roles=[self.ROLE_ID])
        with pytest.raises(TempVoiceError) as caught:
            await world.service.block(world.guild, record, OTHER_ID, actor_id=OWNER_ID)
        assert caught.value.key == "target_is_moderator"

    def test_everyone_is_never_a_moderator_role(self):
        assert rules.moderator_overwrites([EVERYONE_ID], everyone_id=EVERYONE_ID) == []

    async def test_a_loaded_module_hands_its_roles_to_the_service(self):
        seen = {}
        service = SimpleNamespace(set_creators=lambda g, ids: None,
                                  set_moderators=lambda g, ids: seen.update({g: list(ids)}))
        module = TempVoiceModule(SimpleNamespace(temp_voice=service), GUILD_ID)
        assert await module.load_config({"creator_channel_ids": [1], "manager_role_ids": ["42"]})
        assert seen == {GUILD_ID: [42]}


class TestConfigScreens:
    BOT = SimpleNamespace(module_manager=None)
    CONFIG = {"creator_channel_ids": [1], "manager_role_ids": [42]}

    def _main(self, changes=False):
        from modules.configs.temp_voice_config import TempVoiceConfigView
        view = TempVoiceConfigView(self.BOT, GUILD_ID, OWNER_ID, "fr", current_config=self.CONFIG)
        view.has_changes = changes
        view._build_view()
        return view

    def test_every_panel_action_has_the_icon_of_the_panel(self):
        from utils.temp_voice_views import ACTION_ICONS
        select = next(c for c in self._main().walk_children()
                      if getattr(c, "custom_id", None) == "moddy:tempvoice:config:actions")
        assert [option.value for option in select.options] == list(ACTIONS)
        for option in select.options:
            assert str(option.emoji) == ACTION_ICONS[option.value]

    def test_the_moderator_roles_are_on_the_main_screen(self):
        from modules.configs.temp_voice_config import TempVoiceAdvancedConfigView
        assert "moddy:tempvoice:config:moderators" in _ids(self._main())
        assert not any(isinstance(c, discord.ui.RoleSelect)
                       for c in TempVoiceAdvancedConfigView().walk_children())

    @pytest.mark.parametrize("changes", (False, True))
    def test_advanced_is_blue_and_the_menu_comes_last(self, changes):
        view = self._main(changes)
        row = list(view.children[-1].children)
        advanced = next(c for c in row if getattr(c, "custom_id", "") == "moddy:tempvoice:config:advanced")
        assert advanced.style is discord.ButtonStyle.primary and advanced.disabled is changes
        if not changes:
            assert row[-2] is advanced and row[-1] is not advanced
        assert _count(view) <= 40


def _state(**kw):
    base = dict(channel_id=1, name="Room", owner_id=OWNER_ID, owner_present=True, members=2,
                features={"camera": True, "activities": True, "soundboard": True})
    base.update(kw)
    return views.PanelState(**base)


def _ids(view):
    return [c.custom_id for c in view.walk_children() if getattr(c, "custom_id", None)]


def _count(view):
    return sum(1 for _ in view.walk_children())


class TestViews:
    def test_the_shell_declares_every_control(self):
        ids = _ids(views.TempVoicePanelView())
        for suffix in ("rename", "limit", "lock", "hide", "settings", "invite", "kick", "block",
                       "access", "transfer", "waiting", "delete", "claim"):
            assert f"moddy:tempvoice:panel:{suffix}" in ids

    def test_a_live_panel_only_shows_enabled_actions(self):
        config = normalize_config({"creator_channel_ids": [1], "actions": ["rename", "lock"],
                                   "waiting_room": "off"})
        ids = _ids(views.build_panel(_state(), config, "en-US"))
        assert sorted(ids) == ["moddy:tempvoice:panel:lock", "moddy:tempvoice:panel:rename"]

    def test_claim_only_shows_when_the_owner_is_away_and_the_server_allows_it(self):
        config = normalize_config({"creator_channel_ids": [1], "owner_left": "claim"})
        assert "moddy:tempvoice:panel:claim" not in _ids(views.build_panel(_state(), config, "en-US"))
        away = views.build_panel(_state(owner_present=False), config, "en-US")
        assert "moddy:tempvoice:panel:claim" in _ids(away)
        keep = normalize_config({"creator_channel_ids": [1], "owner_left": "keep"})
        assert "moddy:tempvoice:panel:claim" not in _ids(
            views.build_panel(_state(owner_present=False), keep, "en-US"))

    def test_lock_and_hide_labels_follow_the_state(self):
        config = normalize_config({"creator_channel_ids": [1]})
        locked = views.build_panel(_state(locked=True, hidden=True), config, "en-US")
        labels = [c.label for c in locked.walk_children() if getattr(c, "label", None)]
        assert "Unlock" in labels and "Show" in labels

    def test_the_panel_fits_discords_component_limit_in_every_state(self):
        config = normalize_config({"creator_channel_ids": [1], "waiting_room": "optional"})
        for state in (_state(), _state(locked=True, hidden=True, waiting_channel_id=9, allowed=3, blocked=2),
                      _state(owner_present=False)):
            assert _count(views.build_panel(state, config, "en-US")) <= 40

    @pytest.mark.parametrize("locale", LOCALES)
    def test_panel_text_is_translated(self, locale):
        config = normalize_config({"creator_channel_ids": [1], "waiting_room": "optional"})
        view = views.build_panel(_state(locked=True, waiting_channel_id=9, allowed=1, blocked=1),
                                 config, locale)
        text = " ".join(c.content for c in view.walk_children() if hasattr(c, "content"))
        assert "[modules." not in text

    def test_picker_shells_carry_one_select_per_action(self):
        assert sorted(i.rsplit(":", 1)[1] for i in _ids(views.TempVoicePickView())) == \
            ["block", "invite", "kick", "transfer"]

    def test_a_live_picker_has_a_single_select(self):
        assert _ids(views.TempVoicePickView("invite")) == ["moddy:tempvoice:pick:invite"]

    def test_the_decision_buttons_carry_the_waiting_members_id(self):
        card = views.build_request_card(
            SimpleNamespace(id=OTHER_ID, mention=f"<@{OTHER_ID}>"), OWNER_ID, "en-US")
        ids = _ids(card)
        assert ids == [f"moddy:tempvoice:waiting:accept:{OTHER_ID}",
                       f"moddy:tempvoice:waiting:deny:{OTHER_ID}"]
        for cid in ids:
            assert views.TempVoiceDecisionButton.__discord_ui_compiled_template__.fullmatch(cid)

    @pytest.mark.parametrize("locale,phrase", (("fr", "demande à rejoindre"), ("en-US", "wants to join")))
    def test_the_request_card_says_who_asks_and_shows_their_avatar(self, locale, phrase):
        member = SimpleNamespace(id=OTHER_ID, mention=f"<@{OTHER_ID}>",
                                 display_avatar=SimpleNamespace(url="https://cdn.example/a.png"))
        card = views.build_request_card(member, OWNER_ID, locale)
        text = " ".join(c.content for c in card.walk_children() if hasattr(c, "content"))
        assert f"<@{OTHER_ID}>" in text and phrase in text and f"<@{OWNER_ID}>" in text
        assert any(isinstance(c, discord.ui.Thumbnail) for c in card.walk_children())
        # buttons sit under the frame, never inside it
        assert not any(isinstance(c, discord.ui.Button)
                       for c in next(iter(card.children)).walk_children())

    def test_the_request_card_works_without_a_known_avatar(self):
        card = views.build_request_card(
            SimpleNamespace(id=OTHER_ID, mention=f"<@{OTHER_ID}>"), OWNER_ID, "fr")
        assert card.to_components()

    def test_every_control_sits_in_one_of_two_overflow_menus(self):
        from moddy.ui import OverflowMenu, OverflowMenuActionItem, OverflowMenuActionItemStyle
        config = normalize_config({"creator_channel_ids": [1], "waiting_room": "optional"})
        panel = views.build_panel(_state(), config, "en-US")
        assert not [c for c in panel.walk_children() if isinstance(c, discord.ui.Button)]
        menus = [c for c in panel.walk_children() if isinstance(c, OverflowMenu)]
        assert len(menus) == 2
        actions = {c.custom_id.rsplit(":", 1)[1]: c for c in panel.walk_children()
                   if isinstance(c, OverflowMenuActionItem)}
        assert set(actions) == {"rename", "limit", "lock", "hide", "settings", "waiting", "delete",
                                "invite", "kick", "block", "access", "transfer"}
        assert actions["delete"].style is OverflowMenuActionItemStyle.danger
        assert all(a.description for a in actions.values())

    def test_a_menu_never_holds_more_than_eight_actions(self):
        from moddy.ui import OverflowMenuActionItem
        shell = views.TempVoicePanelView()
        for menu in (c for c in shell.walk_children() if type(c).__name__ == "OverflowMenu"):
            assert sum(1 for c in menu.walk_children()
                       if isinstance(c, OverflowMenuActionItem)) <= 8

    def test_the_menu_is_dropped_when_every_action_of_it_is_disabled(self):
        from moddy.ui import OverflowMenu
        config = normalize_config({"creator_channel_ids": [1], "actions": ["rename", "lock"]})
        panel = views.build_panel(_state(), config, "en-US")
        assert sum(isinstance(c, OverflowMenu) for c in panel.walk_children()) == 1

    def test_the_panel_folds_its_details_and_stays_inside_the_limit(self):
        from moddy.ui import Collapsible
        config = normalize_config({"creator_channel_ids": [1], "owner_left": "claim",
                                   "waiting_room": "optional"})
        panel = views.build_panel(_state(owner_present=False, owner_avatar="https://x/y.png",
                                         allowed=2, blocked=1), config, "fr")
        assert any(isinstance(c, Collapsible) for c in panel.walk_children())
        assert panel.to_components()

    def test_take_over_is_a_visible_button_when_the_owner_is_away(self):
        config = normalize_config({"creator_channel_ids": [1], "owner_left": "claim"})
        panel = views.build_panel(_state(owner_present=False), config, "en-US")
        buttons = [c for c in panel.walk_children() if isinstance(c, discord.ui.Button)]
        assert [b.custom_id for b in buttons] == ["moddy:tempvoice:panel:claim"]
        assert buttons[0].style is discord.ButtonStyle.primary

    def test_no_separator_next_to_the_collapsible(self):
        """Discord already draws a line there: ours would double it."""
        panel = views.build_panel(_state(), normalize_config({"creator_channel_ids": [1]}), "en-US")
        assert not any(isinstance(c, discord.ui.Separator) for c in panel.walk_children())

    @pytest.mark.parametrize("state,shown,absent", (
        ({}, (E.TEMP_VOICE_UNLOCK, E.TEMP_VOICE_SHOW), (E.TEMP_VOICE_LOCK, E.TEMP_VOICE_HIDE)),
        ({"locked": True, "hidden": True},
         (E.TEMP_VOICE_LOCK, E.TEMP_VOICE_HIDE), (E.TEMP_VOICE_UNLOCK, E.TEMP_VOICE_SHOW))))
    def test_status_icons_show_the_state(self, state, shown, absent):
        text = "\n".join(views._panel_text(_state(**state), {}, "en-US"))
        assert all(icon in text for icon in shown) and not any(icon in text for icon in absent)

    def test_the_panel_container_has_no_accent_colour(self):
        panel = views.build_panel(_state(locked=True), normalize_config({"creator_channel_ids": [1]}),
                                  "en-US")
        container = next(iter(panel.children))
        assert container.accent_colour is None

    def test_the_panel_shows_the_owners_avatar_when_known(self):
        config = {**normalize_config({"creator_channel_ids": [1]})}
        with_avatar = views.build_panel(_state(owner_avatar="https://cdn.example/o.png"), config, "en-US")
        without = views.build_panel(_state(), config, "en-US")
        assert any(isinstance(c, discord.ui.Thumbnail) for c in with_avatar.walk_children())
        assert not any(isinstance(c, discord.ui.Thumbnail) for c in without.walk_children())

    def test_every_temp_voice_icon_is_white_and_has_its_dark_twin(self):
        """Never a grey icon of the server-log set (review of the module)."""
        names = [n for n in dir(E) if n.startswith("TEMP_VOICE")]
        assert names
        for name in names:
            value = getattr(E, name)
            assert value not in E.LOG_EMOJIS.values(), f"{name} is a server-log icon"
            match = re.fullmatch(r"<a?:([A-Za-z0-9_]{2,32}):\d{15,21}>", value)
            assert match, f"{name} has no icon"
            assert f"{match[1]}_dark" in E.DARK_VARIANTS, f"{name} has no dark twin"

    def test_titles_have_no_gap_while_their_icon_is_missing(self, monkeypatch):
        from modules.configs import temp_voice_config as config_ui
        monkeypatch.setattr(config_ui, "TEMP_VOICE", "")
        assert config_ui._title("Voice") == "### Voice"

    @pytest.mark.parametrize("action", sorted(views._LOG_STYLE))
    @pytest.mark.parametrize("locale", ("en-US", "fr"))
    def test_every_log_card_renders(self, action, locale):
        view = views.build_log_card(
            SimpleNamespace(id=GUILD_ID), action, channel_id=1, actor_id=OWNER_ID, target_id=OTHER_ID,
            details={"name": "Room", "from": "a", "to": "b", "feature": "camera", "enabled": True,
                     "how": "manual"}, locale=locale)
        text = " ".join(c.content for c in view.walk_children() if hasattr(c, "content"))
        assert "[modules." not in text and text

    def test_log_styles_cover_every_logged_action(self):
        from services.temp_voice_service import LOG_GROUP
        assert set(LOG_GROUP) <= set(views._LOG_STYLE)


class TestModule:
    def test_it_asks_for_specific_permissions_never_administrator(self):
        assert "administrator" not in TempVoiceModule.REQUIRED_BOT_PERMISSIONS

    def test_channel_requirements_follow_the_configuration(self):
        needs = TempVoiceModule.channel_requirements(
            {"creator_channel_ids": [10, 11], "category_id": 20, "logs_channel_id": 30})
        assert "move_members" in needs[10] and "move_members" in needs[11]
        assert "manage_channels" in needs[20] and "manage_channels" not in needs[10]
        assert "send_messages" in needs[30]

    def test_without_a_category_the_creator_needs_manage_channels(self):
        needs = TempVoiceModule.channel_requirements({"creator_channel_ids": [10]})
        assert "manage_channels" in needs[10]

    async def test_a_configured_module_is_enabled_and_registers_its_creators(self):
        service = SimpleNamespace(set_creators=lambda g, ids: seen.update({g: list(ids)}),
                                  set_moderators=lambda g, ids: None)
        seen = {}
        module = TempVoiceModule(SimpleNamespace(temp_voice=service), GUILD_ID)
        assert await module.load_config({"creator_channel_ids": [1, 2]})
        assert module.enabled and seen == {GUILD_ID: [1, 2]}

    async def test_an_empty_configuration_is_not_enabled(self):
        module = TempVoiceModule(SimpleNamespace(), GUILD_ID)
        await module.load_config({})
        assert not module.enabled

    async def test_the_schema_describes_the_stored_config(self):
        module = TempVoiceModule(SimpleNamespace(), GUILD_ID)
        TempVoiceConfig(**module.config_for_schema({"creator_channel_ids": [1]}))


# =========================================================================== #
# i18n
# =========================================================================== #

def _locale_tree(name):
    return json.loads((ROOT / "locales" / f"{name}.json").read_text(encoding="utf-8"))


def _lookup(tree, dotted):
    node = tree
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, str) else None


def _expected_keys():
    """Every key the code can ask for, found by reading it."""
    keys = set()
    sources = [ROOT / "utils" / "temp_voice_views.py", ROOT / "modules" / "temp_voice.py",
               ROOT / "modules" / "configs" / "temp_voice_config.py",
               ROOT / "services" / "temp_voice_service.py"]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r'_tx\(\s*"([a-z_.]+)"', text):
            if not match.group(1).endswith(("_", ".")):    # a prefix built at run time
                keys.add(f"modules.temp_voice.{match.group(1)}")
        for match in re.finditer(r'\bt\(\s*"(modules\.temp_voice\.[a-z_.]+)"', text):
            keys.add(match.group(1))
        for match in re.finditer(r'\bt\(\s*f?"(\{_P\}\.[a-z_.]+)"', text):
            keys.add(match.group(1).replace("{_P}", "modules.temp_voice.config"))
        for match in re.finditer(r'TempVoiceError\(\s*"([a-z_]+)"', text):
            keys.add(f"modules.temp_voice.errors.{match.group(1)}")
        if "config_problems" in text:
            keys.add("modules.temp_voice.errors.creator_required")
    base = "modules.temp_voice"
    for action in ("rename", "limit", "lock", "unlock", "hide", "show", "settings", "invite", "kick",
                   "block", "access", "transfer", "waiting_open", "waiting_close", "delete", "claim"):
        keys.add(f"{base}.buttons.{action}")
    for action in ("invite", "kick", "block", "transfer"):
        keys.update(f"{base}.pick.{action}.{part}" for part in ("title", "hint", "placeholder", "done"))
    keys.update(f"{base}.pick.invite.how_{how}" for how in ("dm", "channel", "none"))
    keys.update(f"{base}.errors.limit_{why}" for why in ("not_a_number", "too_high", "too_low"))
    keys.update(f"{base}.logs.actions.{a}" for a in views._LOG_STYLE)
    keys.update(f"{base}.settings.{f}" for f in rules.FEATURES)
    keys.update(f"{base}.logs.how_{h}" for h in ("emptied", "manual"))
    keys.update(f"{base}.config.actions.names.{a}" for a in ACTIONS)
    keys.update(f"{base}.config.advanced.delay.options.{d}" for d in EMPTY_DELAYS)
    keys.update(f"{base}.config.advanced.owner_left.options.{o}" for o in ("claim", "transfer", "keep"))
    keys.update(f"{base}.config.advanced.waiting.options.{o}" for o in ("off", "optional", "auto"))
    for section in ("creators", "category", "naming", "actions", "moderators"):
        keys.update(f"{base}.config.{section}.section_{p}" for p in ("title", "description"))
    for section in ("delay", "per_user", "owner_left", "waiting", "logs"):
        keys.update(f"{base}.config.advanced.{section}.section_{p}" for p in ("title", "description"))
        if section != "per_user":
            pass
    keys.update({f"{base}.name", f"{base}.description", "notifications.services.temp_voice"})
    return keys


class TestI18n:
    def test_the_scan_finds_a_meaningful_number_of_keys(self):
        assert len(_expected_keys()) > 150

    @pytest.mark.parametrize("locale", LOCALES)
    def test_every_key_exists_and_is_not_blank(self, locale):
        tree = _locale_tree(locale)
        missing = [k for k in sorted(_expected_keys()) if not (_lookup(tree, k) or "").strip()]
        assert not missing, f"{locale}: {missing}"

    def test_placeholders_match_across_languages(self):
        pattern = re.compile(r"\{(\w+)\}")
        reference = _locale_tree("en-US")["modules"]["temp_voice"]
        trees = {loc: _locale_tree(loc)["modules"]["temp_voice"] for loc in LOCALES}

        def walk(node, path=""):
            for key, value in node.items():
                here = f"{path}.{key}" if path else key
                if isinstance(value, dict):
                    yield from walk(value, here)
                else:
                    yield here, value

        for key, value in walk(reference):
            wanted = sorted(pattern.findall(value))
            for loc, tree in trees.items():
                other = _lookup({"x": tree}, f"x.{key}")
                assert other is not None, f"{loc} lacks {key}"
                assert sorted(pattern.findall(other)) == wanted, f"{loc}.{key}"

    def test_no_locale_has_a_key_the_others_lack(self):
        def flat(node, path=""):
            out = set()
            for key, value in node.items():
                here = f"{path}.{key}" if path else key
                out |= flat(value, here) if isinstance(value, dict) else {here}
            return out
        sets = {loc: flat(_locale_tree(loc)["modules"]["temp_voice"]) for loc in LOCALES}
        reference = sets["en-US"]
        for loc, keys in sets.items():
            assert keys == reference, f"{loc}: {sorted(keys ^ reference)[:5]}"


class TestRepositoryGuards:
    async def test_only_whitelisted_columns_are_updatable(self):
        from db.repositories.temp_voice import _UPDATABLE, TempVoiceRepository
        repo = TempVoiceRepository()
        with pytest.raises(ValueError):
            await repo.tv_update_channel(1, **{"owner_id = 1; DROP TABLE x; --": 1})
        assert "owner_id" in _UPDATABLE and "guild_id" not in _UPDATABLE

    async def test_unknown_access_kinds_are_refused(self):
        from db.repositories.temp_voice import TempVoiceRepository
        with pytest.raises(ValueError):
            await TempVoiceRepository().tv_set_access(1, 2, "owner")


class TestChannelRefParser:
    @pytest.mark.parametrize("raw,expected", [
        ("https://discord.com/channels/111/222", (111, 222)),
        ("<https://discord.com/channels/111/222>", (111, 222)),
        ("https://discordapp.com/channels/111/222/333", (111, 222)),
        ("<#222>", (None, 222)),
        ("222", (None, 222)),
        ("https://discord.com/channels/@me/222", (None, 222)),
    ])
    def test_it_reads_links_mentions_and_ids(self, raw, expected):
        from staff.framework.parsing import parse_channel_ref
        assert parse_channel_ref(raw) == expected

    @pytest.mark.parametrize("raw", ["", "hello", "https://example.com/channels/1/2x"])
    def test_it_refuses_anything_else(self, raw):
        from staff.framework.parsing import parse_channel_ref
        assert parse_channel_ref(raw) is None
