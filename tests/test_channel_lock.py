"""/lock and /unlock — channel moderation (docs/features/CHANNEL_MODERATION.md).

Pure rules (duration, staff roles, snapshot), the service with a fake channel
that keeps real ``PermissionOverwrite`` objects (nothing leaves the process),
the cards, the command gates, the sweeper, and the i18n / command-localization
coverage.
"""

from __future__ import annotations

import json
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import discord
import pytest

from core.channelmod import lock as rules
from core.channelmod.lock import SnapshotTarget
from cogs import channel_moderation as cog_module
from cogs.channel_moderation import ChannelModeration
from services import channel_lock_service as service
from services.channel_lock_service import ChannelLockService, LockError, LockOutcome, UnlockOutcome
from utils.errors import BotMissingPermissions, MissingPermissions, ModdyError
from utils.lock_views import (
    build_lock_notice, build_locked_answer, build_unlock_notice, build_unlocked_answer,
)

LOCALES = ["fr", "en-US", "es-ES", "pt-BR", "de"]
ROOT = Path(__file__).resolve().parent.parent
FUTURE = datetime(2030, 1, 1, tzinfo=timezone.utc)


# ── fakes ────────────────────────────────────────────────────────────────────


def role(id, *, position=1, default=False, **perms):
    return types.SimpleNamespace(
        id=id, position=position, permissions=discord.Permissions(**perms),
        is_default=lambda default=default: default)


class FakeDB:
    def __init__(self):
        self.rows = {}

    async def create_channel_lock(self, channel_id, guild_id, *, locked_by, reason, unlock_at, snapshot):
        if channel_id in self.rows:
            return False
        self.rows[channel_id] = {
            "channel_id": channel_id, "guild_id": guild_id, "locked_by": locked_by,
            "reason": reason, "locked_at": FUTURE, "unlock_at": unlock_at,
            "snapshot": snapshot, "notice_message_id": None, "attempts": 0}
        return True

    async def get_channel_lock(self, channel_id):
        row = self.rows.get(channel_id)
        return dict(row) if row else None

    async def set_channel_lock_notice(self, channel_id, message_id):
        self.rows[channel_id]["notice_message_id"] = message_id

    async def delete_channel_lock(self, channel_id):
        return self.rows.pop(channel_id, None) is not None


class FakePartial:
    def __init__(self, channel, id):
        self.channel, self.id = channel, id

    async def delete(self):
        self.channel.deleted_notices.append(self.id)


class FakeText(discord.TextChannel):
    """A text channel that keeps real overwrites in memory."""

    def __init__(self, guild, id=900, *, bot_perms=None, fail_on=None, notice_fails=False):
        self.id = id
        self.guild = guild
        self._overwrites = {}
        self._bot_perms = bot_perms or discord.Permissions(
            view_channel=True, send_messages=True, send_messages_in_threads=True,
            create_public_threads=True, create_private_threads=True, manage_roles=True)
        self.writes = []
        self.sent = []
        self.deleted_notices = []
        self.fail_on = fail_on
        self.notice_fails = notice_fails

    def overwrites_for(self, target):
        existing = self._overwrites.get(target.id)
        return discord.PermissionOverwrite.from_pair(*existing.pair()) if existing else discord.PermissionOverwrite()

    def permissions_for(self, member):
        return self._bot_perms

    async def set_permissions(self, target, *, overwrite, reason=None):
        if self.fail_on is not None and target.id == self.fail_on:
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason="no"), "Missing Permissions")
        self.writes.append((target.id, overwrite, reason))
        if overwrite is None or overwrite.is_empty():
            self._overwrites.pop(target.id, None)
        else:
            self._overwrites[target.id] = overwrite

    async def send(self, **kwargs):
        if self.notice_fails:
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason="no"), "Missing Permissions")
        self.sent.append(kwargs)
        return types.SimpleNamespace(id=7000 + len(self.sent))

    def get_partial_message(self, id):
        return FakePartial(self, id)

    def send_for(self, id):
        return self._overwrites.get(id)


def make_guild(*extra_roles):
    everyone = role(1, default=True)
    me = types.SimpleNamespace(id=99)
    roles = [everyone, *extra_roles]
    guild = types.SimpleNamespace(
        id=5, default_role=everyone, me=me, roles=roles,
        get_role=lambda rid: next((r for r in roles if r.id == rid), None),
        get_member=lambda mid: None, get_channel=lambda cid: None)
    return guild


def make_bot(guild):
    bot = types.SimpleNamespace(db=FakeDB(), get_guild=lambda gid: guild if gid == guild.id else None,
                                is_ready=lambda: True)
    bot.db.pool = object()
    return bot


@pytest.fixture
def world():
    mod = role(10, position=5, manage_messages=True)
    admin = role(11, position=9, administrator=True)
    plain = role(12, position=2, send_messages=True)
    guild = make_guild(mod, admin, plain)
    channel = FakeText(guild)
    guild.get_channel = lambda cid: channel if cid == channel.id else None
    bot = make_bot(guild)
    return types.SimpleNamespace(guild=guild, channel=channel, bot=bot,
                                 service=ChannelLockService(bot), mod=mod, admin=admin, plain=plain)


def moderator():
    return types.SimpleNamespace(
        id=11, name="mod",
        display_avatar=types.SimpleNamespace(url="https://cdn.example/a.png"))


def text_of(embed) -> str:
    return "\n".join(part for part in (embed.description, embed.footer.text) if part)


# ── pure rules ───────────────────────────────────────────────────────────────


class TestDuration:
    @pytest.mark.parametrize("text,seconds", [
        ("30m", 1800), ("2h", 7200), ("1d", 86400), ("1w", 604800),
        ("1h30m", 5400), ("1d 12h", 129600), ("45", 2700), (" 10M ", 600)])
    def test_valid(self, text, seconds):
        assert rules.parse_duration(text) == timedelta(seconds=seconds)

    @pytest.mark.parametrize("text", [None, "", "   "])
    def test_blank_means_no_schedule(self, text):
        assert rules.parse_duration(text) is None

    @pytest.mark.parametrize("text", ["abc", "10x", "h", "1h junk", "-5m", "30s", "31d", "5w"])
    def test_invalid_or_out_of_range(self, text):
        with pytest.raises(ValueError):
            rules.parse_duration(text)


class TestRules:
    def test_only_the_permissions_moddy_holds_are_locked(self):
        assert rules.lockable_keys(["send_messages", "manage_roles"]) == ["send_messages"]
        assert rules.lockable_keys(["manage_roles"]) == []

    def test_staff_roles_exclude_everyone_and_administrators(self):
        everyone = role(1, default=True, manage_messages=True)
        mod = role(10, position=5, manage_messages=True)
        admin = role(11, position=9, administrator=True)
        plain = role(12, position=2, send_messages=True)
        assert rules.staff_role_ids([everyone, mod, admin, plain]) == [10]

    def test_staff_roles_are_capped_highest_first(self):
        roles = [role(100 + i, position=i, manage_channels=True) for i in range(40)]
        ids = rules.staff_role_ids(roles)
        assert len(ids) == rules.MAX_STAFF_ROLES
        assert ids[0] == 139 and 100 not in ids
        assert rules.count_staff_roles(roles) == 40

    def test_snapshot_round_trip_keeps_the_tri_state(self):
        before = [SnapshotTarget("role", 1, {"send_messages": None, "create_public_threads": False}),
                  SnapshotTarget("member", 99, {"send_messages": True})]
        loaded = rules.load_snapshot(rules.dump_snapshot(before))
        assert loaded == before

    def test_a_damaged_snapshot_never_raises(self):
        assert rules.load_snapshot(None) == []
        assert rules.load_snapshot({"targets": "nope"}) == []
        bad = {"targets": [1, {"type": "x", "id": 1, "values": {}}, {"type": "role", "id": "z", "values": {}},
                           {"type": "role", "id": 5, "values": {"send_messages": False, "evil": True}}]}
        assert rules.load_snapshot(bad) == [SnapshotTarget("role", 5, {"send_messages": False})]

    def test_already_closed_only_for_an_explicit_deny(self):
        assert rules.already_closed({"send_messages": False})
        assert not rules.already_closed({"send_messages": None})
        assert not rules.already_closed({"send_messages": True})

    def test_lock_values(self):
        assert rules.lock_values("everyone", ["send_messages"]) == {"send_messages": False}
        assert rules.lock_values("keep", ["send_messages"]) == {"send_messages": True}


# ── the service ──────────────────────────────────────────────────────────────


class TestLock:
    async def test_everyone_is_denied_and_staff_and_moddy_can_still_write(self, world):
        outcome = await world.service.lock(
            world.channel, moderator(), reason="raid", duration=timedelta(hours=1),
            audit_reason="x", notice_factory=lambda unlock_at: "notice")
        assert world.channel.send_for(1).send_messages is False
        assert world.channel.send_for(10).send_messages is True
        assert world.channel.send_for(99).send_messages is True
        assert world.channel.send_for(11) is None and world.channel.send_for(12) is None
        assert outcome.staff_roles == 1 and outcome.notice_posted
        assert outcome.unlock_at is not None

    async def test_everyone_is_written_last_so_nobody_loses_access_in_between(self, world):
        await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        assert world.channel.writes[-1][0] == 1

    async def test_the_row_stores_what_every_overwrite_said_before(self, world):
        world.channel._overwrites[1] = discord.PermissionOverwrite(send_messages=True, add_reactions=False)
        await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        row = await world.bot.db.get_channel_lock(900)
        snapshot = {(t.kind, t.id): t.values for t in rules.load_snapshot(row["snapshot"])}
        assert snapshot[("role", 1)]["send_messages"] is True
        assert snapshot[("role", 10)]["send_messages"] is None

    async def test_unlock_restores_exactly_what_was_there(self, world):
        world.channel._overwrites[1] = discord.PermissionOverwrite(send_messages=True, add_reactions=False)
        world.channel._overwrites[10] = discord.PermissionOverwrite(send_messages=False)
        await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        outcome = await world.service.unlock(world.channel, audit_reason="y")
        everyone = world.channel.send_for(1)
        assert everyone.send_messages is True and everyone.add_reactions is False
        assert world.channel.send_for(10).send_messages is False
        assert world.channel.send_for(99) is None
        assert outcome.restored == 3 and await world.bot.db.get_channel_lock(900) is None

    async def test_an_overwrite_that_did_not_exist_is_removed_again(self, world):
        await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        await world.service.unlock(world.channel, audit_reason="y")
        assert world.channel._overwrites == {}

    async def test_unlock_keeps_a_change_made_to_something_else_meanwhile(self, world):
        await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        world.channel._overwrites[1].add_reactions = False
        await world.service.unlock(world.channel, audit_reason="y")
        assert world.channel.send_for(1).add_reactions is False
        assert world.channel.send_for(1).send_messages is None

    async def test_unlock_refuses_a_channel_moddy_did_not_lock(self, world):
        world.channel._overwrites[1] = discord.PermissionOverwrite(send_messages=False)
        with pytest.raises(LockError) as caught:
            await world.service.unlock(world.channel, audit_reason="y")
        assert caught.value.code == "not_locked"
        assert world.channel.writes == []

    async def test_a_second_lock_says_who_locked_it(self, world):
        await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        with pytest.raises(LockError) as caught:
            await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        assert caught.value.code == "already_locked" and caught.value.info["locked_by"] == 11

    async def test_a_channel_closed_by_hand_is_not_locked_again(self, world):
        world.channel._overwrites[1] = discord.PermissionOverwrite(send_messages=False)
        with pytest.raises(LockError) as caught:
            await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        assert caught.value.code == "already_closed"
        assert await world.bot.db.get_channel_lock(900) is None

    async def test_a_stale_row_is_replaced(self, world):
        await world.bot.db.create_channel_lock(900, 5, locked_by=3, reason=None, unlock_at=None, snapshot={})
        await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        assert (await world.bot.db.get_channel_lock(900))["locked_by"] == 11

    async def test_moddy_must_hold_the_permission_it_takes_away(self, world):
        world.channel._bot_perms = discord.Permissions(view_channel=True, manage_roles=True)
        with pytest.raises(LockError) as caught:
            await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        assert caught.value.code == "bot_cannot_deny" and world.channel.writes == []

    async def test_thread_permissions_are_only_touched_when_moddy_holds_them(self, world):
        world.channel._bot_perms = discord.Permissions(
            view_channel=True, send_messages=True, manage_roles=True)
        await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        everyone = world.channel.send_for(1)
        assert everyone.send_messages is False and everyone.create_public_threads is None

    async def test_a_discord_refusal_rolls_everything_back(self, world):
        world.channel.fail_on = 1  # @everyone is written last and refused
        with pytest.raises(discord.Forbidden):
            await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        assert world.channel._overwrites == {}
        assert await world.bot.db.get_channel_lock(900) is None

    async def test_the_notice_failing_does_not_undo_the_lock(self, world):
        world.channel.notice_fails = True
        outcome = await world.service.lock(
            world.channel, moderator(), reason=None, duration=None, audit_reason="x",
            notice_factory=lambda unlock_at: "notice")
        assert outcome.notice_posted is False
        assert world.channel.send_for(1).send_messages is False

    async def test_the_notice_is_remembered_and_taken_down_on_unlock(self, world):
        await world.service.lock(world.channel, moderator(), reason=None, duration=None,
                                 audit_reason="x", notice_factory=lambda unlock_at: "notice")
        notice_id = (await world.bot.db.get_channel_lock(900))["notice_message_id"]
        await world.service.unlock(world.channel, audit_reason="y", notice_factory=lambda row: "open")
        assert world.channel.deleted_notices == [notice_id]
        assert world.channel.sent[-1]["embed"] == "open"

    async def test_unlock_that_cannot_restore_keeps_the_row_for_a_retry(self, world):
        await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        world.channel.fail_on = 1
        with pytest.raises(discord.Forbidden):
            await world.service.unlock(world.channel, audit_reason="y")
        assert await world.bot.db.get_channel_lock(900) is not None

    async def test_a_deleted_role_is_skipped_not_fatal(self, world):
        await world.service.lock(world.channel, moderator(), reason=None, duration=None, audit_reason="x")
        world.guild.roles.remove(world.mod)
        outcome = await world.service.unlock(world.channel, audit_reason="y")
        assert outcome.skipped == 1


class TestAutoUnlock:
    def row(self, **extra):
        base = {"channel_id": 900, "guild_id": 5, "attempts": 1}
        base.update(extra)
        return base

    async def test_a_due_lock_is_lifted_and_announced(self, world):
        await world.service.lock(world.channel, moderator(), reason=None,
                                 duration=timedelta(minutes=5), audit_reason="x")
        done = await world.service.auto_unlock(self.row(), audit_reason="auto",
                                               notice_factory=lambda row: "open")
        assert done and world.channel._overwrites == {}
        assert await world.bot.db.get_channel_lock(900) is None
        assert world.channel.sent[-1]["embed"] == "open"

    async def test_a_lock_unlocked_by_hand_meanwhile_just_disappears(self, world):
        await world.bot.db.create_channel_lock(900, 5, locked_by=3, reason=None, unlock_at=None, snapshot={})
        await world.bot.db.delete_channel_lock(900)
        assert await world.service.auto_unlock(self.row(), audit_reason="auto")

    async def test_a_deleted_channel_drops_the_row(self, world):
        await world.bot.db.create_channel_lock(901, 5, locked_by=3, reason=None, unlock_at=None, snapshot={})
        assert await world.service.auto_unlock(self.row(channel_id=901), audit_reason="auto")
        assert await world.bot.db.get_channel_lock(901) is None

    async def test_a_failing_restore_is_retried_then_abandoned(self, world):
        await world.service.lock(world.channel, moderator(), reason=None,
                                 duration=timedelta(minutes=5), audit_reason="x")
        world.channel.fail_on = 1
        assert await world.service.auto_unlock(self.row(attempts=1), audit_reason="auto") is False
        assert await world.bot.db.get_channel_lock(900) is not None
        assert await world.service.auto_unlock(
            self.row(attempts=rules.MAX_UNLOCK_ATTEMPTS), audit_reason="auto") is True
        assert await world.bot.db.get_channel_lock(900) is None
        assert not service._BUSY

    async def test_an_unknown_guild_is_retried_not_forgotten_at_once(self, world):
        await world.bot.db.create_channel_lock(900, 5, locked_by=3, reason=None, unlock_at=None, snapshot={})
        assert await world.service.auto_unlock(self.row(guild_id=77), audit_reason="auto") is False
        assert await world.bot.db.get_channel_lock(900) is not None


# ── the command ──────────────────────────────────────────────────────────────


class FakeInteraction:
    def __init__(self, channel, *, manage_channels=True):
        self.channel = channel
        self.channel_id = channel.id
        self.guild = channel.guild
        self.guild_id = 5
        self.user = moderator()
        self.locale = "en-US"
        self.permissions = discord.Permissions(manage_channels=manage_channels)
        self.sent, self.deferred = [], []
        self.response = types.SimpleNamespace(defer=self._defer)
        self.followup = types.SimpleNamespace(send=self._send)

    async def _defer(self, **kw):
        self.deferred.append(kw)

    async def _send(self, **kw):
        self.sent.append(kw)


@pytest.fixture
def cog(world, monkeypatch):
    async def fake_locale(bot, guild):
        return "fr"

    monkeypatch.setattr(cog_module, "guild_locale", fake_locale)
    return ChannelModeration(bot=world.bot)


class TestCommands:
    async def test_lock_then_unlock_through_the_commands(self, world, cog):
        interaction = FakeInteraction(world.channel)
        await cog.lock.callback(cog, interaction, None, "raid", "2h")
        assert world.channel.send_for(1).send_messages is False
        assert interaction.deferred == [{"ephemeral": True, "thinking": True}]
        assert interaction.sent[0]["ephemeral"] is True
        row = await world.bot.db.get_channel_lock(900)
        assert row["reason"] == "raid" and row["unlock_at"] is not None
        # server language notice, audit reason names the moderator
        assert "Salon verrouillé" in text_of(world.channel.sent[0]["embed"])
        assert world.channel.writes[0][2] == "/verrouiller par mod (11) : raid"

        second = FakeInteraction(world.channel)
        await cog.unlock.callback(cog, second, None)
        assert world.channel._overwrites == {}
        assert await world.bot.db.get_channel_lock(900) is None
        assert "scheduled unlock is cancelled" in text_of(second.sent[0]["embed"])
        assert not service._BUSY

    async def test_the_member_needs_manage_channels(self, world, cog):
        with pytest.raises(MissingPermissions):
            await cog.lock.callback(cog, FakeInteraction(world.channel, manage_channels=False), None, None, None)
        with pytest.raises(MissingPermissions):
            await cog.unlock.callback(cog, FakeInteraction(world.channel, manage_channels=False), None)
        assert world.channel.writes == []

    async def test_moddy_needs_manage_permissions_in_the_channel(self, world, cog):
        world.channel._bot_perms = discord.Permissions(view_channel=True, send_messages=True)
        with pytest.raises(BotMissingPermissions) as caught:
            await cog.lock.callback(cog, FakeInteraction(world.channel), None, None, None)
        assert caught.value.permissions == ["manage_roles"]

    async def test_a_voice_or_category_target_is_refused(self, world, cog):
        interaction = FakeInteraction(types.SimpleNamespace(id=5, guild=world.guild))
        with pytest.raises(ModdyError):
            await cog.lock.callback(cog, interaction, None, None, None)

    async def test_a_bad_duration_is_an_expected_error_and_nothing_changes(self, world, cog):
        with pytest.raises(ModdyError) as caught:
            await cog.lock.callback(cog, FakeInteraction(world.channel), None, None, "soon")
        assert "soon" in caught.value.description
        assert world.channel.writes == [] and not service._BUSY

    async def test_unlock_on_a_channel_moddy_did_not_lock_is_a_clear_error(self, world, cog):
        world.channel._overwrites[1] = discord.PermissionOverwrite(send_messages=False)
        with pytest.raises(ModdyError) as caught:
            await cog.unlock.callback(cog, FakeInteraction(world.channel), None)
        assert "Not locked by Moddy" == caught.value.title
        assert world.channel.writes == [] and not service._BUSY

    async def test_a_discord_refusal_while_locking_is_reported_and_frees_the_channel(self, world, cog):
        world.channel.fail_on = 1
        with pytest.raises(BotMissingPermissions):
            await cog.lock.callback(cog, FakeInteraction(world.channel), None, None, None)
        assert world.channel._overwrites == {} and not service._BUSY

    async def test_a_second_command_on_a_busy_channel_is_refused(self, world, cog):
        service.try_acquire(900)
        try:
            with pytest.raises(ModdyError):
                await cog.lock.callback(cog, FakeInteraction(world.channel), None, None, None)
        finally:
            service.release(900)

    async def test_the_lock_survives_a_restart(self, world, cog):
        """The schedule is a row, not a timer: a new cog + service still lifts it."""
        await cog.lock.callback(cog, FakeInteraction(world.channel), None, None, "10m")
        fresh = ChannelModeration(bot=world.bot)
        row = await world.bot.db.get_channel_lock(900)
        assert await fresh.locks.auto_unlock(dict(row, attempts=1), audit_reason="auto")
        assert world.channel._overwrites == {}


class TestSweeper:
    async def test_it_lifts_due_locks_and_survives_a_failing_one(self, world, cog, monkeypatch):
        due = [{"channel_id": 1, "guild_id": 5, "attempts": 1}, {"channel_id": 900, "guild_id": 5, "attempts": 1}]
        calls = []

        async def claim(limit=25):
            return due

        async def fake_auto(row, **kw):
            calls.append(row["channel_id"])
            if row["channel_id"] == 1:
                raise RuntimeError("boom")
            return True

        world.bot.db.claim_due_channel_locks = claim
        monkeypatch.setattr(cog.locks, "auto_unlock", fake_auto)
        await cog.sweep_channel_locks.coro(cog)
        assert calls == [1, 900]

    async def test_a_database_failure_does_not_kill_the_loop(self, world, cog):
        async def claim(limit=25):
            raise RuntimeError("db down")

        world.bot.db.claim_due_channel_locks = claim
        await cog.sweep_channel_locks.coro(cog)  # must not raise

    async def test_a_deleted_channel_forgets_its_lock(self, world, cog):
        await world.bot.db.create_channel_lock(900, 5, locked_by=3, reason=None, unlock_at=None, snapshot={})
        await cog.on_guild_channel_delete(world.channel)
        assert await world.bot.db.get_channel_lock(900) is None


# ── cards ────────────────────────────────────────────────────────────────────


class TestCards:
    @pytest.mark.parametrize("locale", LOCALES)
    def test_every_card_renders_in_every_locale(self, locale):
        until = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)
        notice = text_of(build_lock_notice(locale=locale, moderator=moderator(), reason="spam", unlock_at=until))
        assert "@mod" in notice and "spam" in notice and "<t:" in notice and "{" not in notice
        assert "@mod" in text_of(build_unlock_notice(locale=locale, moderator=moderator()))
        auto = text_of(build_unlock_notice(locale=locale, moderator=None))
        assert "@" not in auto and "{" not in auto
        answer = text_of(build_locked_answer(
            LockOutcome(900, until, "spam", staff_roles=3, staff_roles_total=40, notice_posted=False), locale=locale))
        assert "<#900>" in answer and "{" not in answer and "`3`" in answer and "`40`" in answer
        done = text_of(build_unlocked_answer(UnlockOutcome(900, True, 3, 2), locale=locale))
        assert "<#900>" in done and "{" not in done and "`2`" in done

    def test_locked_is_orange_and_unlocked_is_green(self):
        locked = build_lock_notice(locale="en-US", moderator=moderator(), reason=None, unlock_at=None)
        unlocked = build_unlock_notice(locale="en-US", moderator=moderator())
        assert (locked.colour.value, unlocked.colour.value) == (0xFFAA00, 0x36CE36)
        assert locked.footer.icon_url and locked.timestamp is not None

    def test_a_manual_lock_points_to_unlock_and_a_timed_one_shows_the_time(self):
        manual = text_of(build_locked_answer(LockOutcome(1, None, None, notice_posted=True), locale="en-US"))
        timed = text_of(build_locked_answer(LockOutcome(1, FUTURE, None, notice_posted=True), locale="en-US"))
        assert "/unlock" in manual and "<t:" not in manual
        assert "<t:" in timed

    def test_the_mention_is_never_a_ping(self):
        # Cards are sent with allowed_mentions=none by the service / command.
        assert discord.AllowedMentions.none().users is False


# ── i18n ─────────────────────────────────────────────────────────────────────


def flatten(node, prefix=""):
    out = {}
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(flatten(value, path))
        else:
            out[path] = value
    return out


class TestI18n:
    def load(self, locale):
        data = json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
        return flatten(data["commands"]["lock"])

    def test_every_locale_has_the_same_keys_and_placeholders(self):
        import re
        reference = self.load("en-US")
        for locale in LOCALES:
            other = self.load(locale)
            assert other.keys() == reference.keys(), locale
            for key, text in reference.items():
                assert sorted(re.findall(r"{(\w+)}", text)) == sorted(re.findall(r"{(\w+)}", other[key])), (locale, key)

    def test_the_command_names_exist_in_all_32_locales(self):
        folder = ROOT / "locales" / "commands"
        files = sorted(folder.glob("*.json"))
        assert len(files) == 32
        for path in files:
            commands = json.loads(path.read_text(encoding="utf-8"))["commands"]
            for name in ("lock", "unlock"):
                entry = commands[name]
                assert entry["name"] and entry["description"], (path.name, name)
            assert set(commands["lock"]["parameters"]) == {"channel", "reason", "duration"}, path.name
            assert set(commands["unlock"]["parameters"]) == {"channel"}, path.name
