"""Anti-raid: the detections, the lockdown (channels and invites closed, then
put back exactly), the actions, the screens and i18n."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from modules.configs import discord_automod_config as screens
from modules.discord_automod import DiscordAutomodModule, antiraid_permissions
from core.nativeautomod import antiraid
from core.nativeautomod import rules as core
from services import sanction_service
from services.antiraid_service import (AntiraidService, LiftReport, LockdownReport, RaidOutcome,
                                        lift_from_dashboard)
from tests.actions.config_fakes import (ADMIN, GENERAL, GUILD, MEMBER, ctx_for, make_bot, perms,
                                        run_confirmed)
from utils import antiraid_views

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


def block(**detections):
    return antiraid.normalize(detections)


def join(user_id, at, *, age=400, avatar=None, name=None):
    return antiraid.Join(user_id, at, age, avatar, name or f"member{'abcdefghij'[user_id % 10]}")


# --------------------------------------------------------------------------- #
# Detections (pure)
# --------------------------------------------------------------------------- #

def test_nothing_is_watched_by_default():
    empty = antiraid.normalize(None)
    assert not antiraid.any_enabled(empty)
    assert antiraid.evaluate([join(1, 0)], join(1, 0), empty) == []


def test_settings_stay_within_bounds():
    out = block(mass_join={"joins": 1, "seconds": 9999, "action": "nuke"},
                lockdown={"minutes": 10**6})
    assert out["mass_join"]["joins"] == antiraid.min_joins(antiraid.MASS_JOIN)
    assert out["mass_join"]["seconds"] == antiraid.MAX_SECONDS
    assert out["mass_join"]["action"] == "lockdown"
    assert out["lockdown"]["minutes"] == antiraid.MAX_DURATION


def test_a_join_wave_counts_only_the_window():
    cfg = block(mass_join={"enabled": True, "joins": 3, "seconds": 10})
    joins = [join(1, 0), join(2, 20), join(3, 25)]
    assert antiraid.evaluate(joins, joins[-1], cfg) == []
    joins.append(join(4, 28))
    (hit,) = antiraid.evaluate(joins, joins[-1], cfg)
    assert hit.members == [2, 3, 4] and hit.action == "lockdown"


def test_only_young_accounts_count_and_only_when_a_young_one_arrives():
    cfg = block(young_accounts={"enabled": True, "joins": 2, "max_age_days": 7})
    joins = [join(1, 0, age=1), join(2, 1, age=300), join(3, 2, age=2)]
    (hit,) = antiraid.evaluate(joins, joins[2], cfg)
    assert hit.members == [1, 3]
    assert antiraid.evaluate(joins, joins[1], cfg) == []


def test_look_alikes_share_an_avatar_or_a_name():
    cfg = block(suspicious={"enabled": True, "joins": 3})
    named = [join(i, i, name=n) for i, n in enumerate(("Raider_01", "raider99", "r-a-i-d-e-r"), 1)]
    assert antiraid.evaluate(named, named[-1], cfg)[0].members == [1, 2, 3]
    avatars = [join(i, i, avatar="abc", name=n) for i, n in enumerate(("aa", "bb", "cc"), 1)]
    assert antiraid.evaluate(avatars, avatars[-1], cfg)[0].members == [1, 2, 3]
    # Default avatars and very short names are no sign of anything.
    plain = [join(i, i, name="ab") for i in range(1, 6)]
    assert antiraid.evaluate(plain, plain[-1], cfg) == []


def test_each_action_asks_for_its_own_permissions():
    assert antiraid_permissions(block()) == []
    assert antiraid_permissions(block(mass_join={"enabled": True, "action": "alert"})) == []
    assert antiraid_permissions(block(mass_join={"enabled": True, "action": "kick"})) == [
        "kick_members"]
    assert antiraid_permissions(block(mass_join={"enabled": True})) == [
        "manage_guild", "manage_roles"]


# --------------------------------------------------------------------------- #
# A server
# --------------------------------------------------------------------------- #

class Role:
    def __init__(self, role_id, position=0, keys=(), default=False):
        self.id, self.position, self.permissions = role_id, position, perms(*keys)
        self._default = default

    def is_default(self):
        return self._default

    def __ge__(self, other):
        return self.position >= other.position


class Channel(discord.TextChannel):
    def __init__(self, channel_id, guild, *, send=None, refuses=False):
        self.id, self.guild, self.refuses = channel_id, guild, refuses
        self.sent = []
        self.overwrites_map = {}
        if send is not None:
            self.overwrites_map[guild.default_role.id] = discord.PermissionOverwrite(
                send_messages=send)

    def overwrites_for(self, obj):
        overwrite = self.overwrites_map.get(obj.id, discord.PermissionOverwrite())
        return discord.PermissionOverwrite.from_pair(*overwrite.pair())

    def permissions_for(self, obj):
        if obj is self.guild.me:
            return perms("view_channel", "send_messages", "manage_roles",
                         "send_messages_in_threads", "create_public_threads",
                         "create_private_threads")
        out = perms("view_channel", "send_messages")
        overwrite = self.overwrites_for(obj)
        if overwrite.send_messages is False:
            out.send_messages = False
        return out

    async def set_permissions(self, target, *, overwrite, reason=None):
        if self.refuses:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="no"), "Missing Permissions")
        if overwrite is None:
            self.overwrites_map.pop(target.id, None)
        else:
            self.overwrites_map[target.id] = overwrite

    async def send(self, *args, **kwargs):
        self.sent.append(kwargs.get("view"))


class Member:
    def __init__(self, member_id, guild, *, age_days=400, position=0, bot=False):
        self.id, self.guild, self.bot = member_id, guild, bot
        self.name = f"member{member_id}"
        self.avatar = None
        self.created_at = discord.utils.utcnow() - timedelta(days=age_days)
        self.top_role = Role(1000 + member_id, position)


class Guild:
    def __init__(self):
        self.id, self.owner_id = GUILD, 1
        self.default_role = Role(GUILD, default=True)
        self.staff = Role(7, 5, ("kick_members",))
        self.roles = [self.default_role, self.staff]
        self.me = SimpleNamespace(
            id=99, top_role=Role(99, 50),
            guild_permissions=perms("manage_guild", "manage_roles", "kick_members"))
        self.members = {}
        self.invites_paused_until = None
        self.dms_paused_until = None
        self.edits = []
        self.text_channels = []

    def get_role(self, role_id):
        return next((r for r in self.roles if r.id == role_id), None)

    def get_member(self, member_id):
        return self.members.get(member_id)

    def get_channel(self, channel_id):
        return next((c for c in self.text_channels if c.id == channel_id), None)

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        self.invites_paused_until = kwargs["invites_disabled_until"]


class DB:
    def __init__(self):
        self.data = {}
        self.locks = {}

    async def get_guild(self, guild_id):
        return {"data": copy.deepcopy(self.data)}

    async def update_guild_data(self, guild_id, path, value):
        node = self.data
        *parents, leaf = path.split(".")
        for key in parents:
            node = node.setdefault(key, {})
        node[leaf] = value

    async def get_guilds_in_lockdown(self):
        stored = (self.data.get("discord_automod") or {}).get("lockdown")
        return [GUILD] if stored and stored.get("active") else []

    async def get_channel_lock(self, channel_id):
        return self.locks.get(channel_id)

    async def create_channel_lock(self, channel_id, guild_id, *, locked_by, reason, unlock_at,
                                  snapshot):
        self.locks[channel_id] = {
            "channel_id": channel_id, "guild_id": guild_id, "locked_by": locked_by,
            "reason": reason, "unlock_at": unlock_at, "snapshot": snapshot,
            "notice_message_id": None, "locked_at": datetime.now(timezone.utc)}
        return True

    async def delete_channel_lock(self, channel_id):
        return self.locks.pop(channel_id, None) is not None


def server(module_config=None):
    guild = Guild()
    open_one = Channel(11, guild)
    read_only = Channel(12, guild, send=False)
    allowed = Channel(13, guild, send=True)
    alerts = Channel(14, guild, send=False)
    guild.text_channels = [open_one, read_only, allowed, alerts]
    instance = SimpleNamespace(config=core.normalize_config(module_config or
                                                            {"alert_channel_id": 14}))
    bot = SimpleNamespace(
        db=DB(), get_guild=lambda gid: guild if gid == guild.id else None,
        module_manager=SimpleNamespace(get_module_instance=AsyncMock(return_value=instance)))
    return bot, guild, AntiraidService(bot)


def overwrites(guild):
    return {c.id: {k: o.pair() for k, o in c.overwrites_map.items() if not o.is_empty()}
            for c in guild.text_channels}


@pytest.fixture
def kicks(monkeypatch):
    done = []

    async def apply(bot, guild, moderator, member, action, **kwargs):
        done.append((member.id, action, kwargs))
        return SimpleNamespace(discord_ok=True)

    monkeypatch.setattr(sanction_service, "apply_sanction", apply)
    return done


LOCK = block()["lockdown"]


async def arrive(service, guild, config, member_id, at, **kwargs):
    member = guild.members[member_id] = Member(member_id, guild, **kwargs)
    return await service.handle_join(member, config, now=at)


# --------------------------------------------------------------------------- #
# Joins
# --------------------------------------------------------------------------- #

async def test_a_wave_is_kicked_once_each_and_alerted_once(kicks):
    bot, guild, service = server()
    cfg = block(mass_join={"enabled": True, "joins": 3, "action": "kick"})
    assert await arrive(service, guild, cfg, 101, 0) is None
    assert await arrive(service, guild, cfg, 102, 1) is None
    outcome = await arrive(service, guild, cfg, 103, 2)
    assert outcome.kicked == [101, 102, 103] and outcome.removed_newest
    outcome = await arrive(service, guild, cfg, 104, 3)
    assert outcome.kicked == [104]
    assert [k[0] for k in kicks] == [101, 102, 103, 104]
    assert len(guild.get_channel(14).sent) == 1       # one card in the minute


async def test_without_the_permission_nothing_is_claimed(kicks):
    bot, guild, service = server()
    guild.me.guild_permissions = perms()
    cfg = block(young_accounts={"enabled": True, "joins": 1})
    outcome = await arrive(service, guild, cfg, 101, 0, age_days=1)
    assert outcome.kicked == [] and outcome.refused == 1 and not outcome.removed_newest
    assert kicks == []


async def test_bots_and_members_above_moddy_are_left_alone(kicks):
    bot, guild, service = server()
    cfg = block(young_accounts={"enabled": True, "joins": 1})
    assert await arrive(service, guild, cfg, 101, 0, age_days=1, bot=True) is None
    outcome = await arrive(service, guild, cfg, 102, 1, age_days=1, position=90)
    assert outcome.kicked == [] and kicks == []


# --------------------------------------------------------------------------- #
# Lockdown
# --------------------------------------------------------------------------- #

async def test_lockdown_closes_open_channels_and_lifting_restores_everything():
    bot, guild, service = server()
    dms = discord.utils.utcnow() + timedelta(hours=2)
    guild.dms_paused_until = dms
    before = overwrites(guild)

    report = await service.start_lockdown(guild, LOCK, reason="manual", by=ADMIN)
    assert report.locked == 2 and report.invites_paused and not report.empty
    assert guild.get_channel(11).overwrites_for(guild.default_role).send_messages is False
    assert guild.get_channel(13).overwrites_for(guild.default_role).send_messages is False
    assert guild.get_channel(11).overwrites_for(guild.staff).send_messages is True
    assert guild.edits[0]["dms_disabled_until"] == dms      # direct messages untouched
    state = bot.db.data["discord_automod"]["lockdown"]
    assert state["active"] and state["channel_ids"] == [11, 13]
    assert await service.start_lockdown(guild, LOCK, reason="manual") is None

    # A restart: another service reads the stored lockdown and lifts it.
    lifted = await AntiraidService(bot).lift_lockdown(guild)
    assert lifted.reopened == 2 and lifted.invites_restored and not lifted.failed
    assert overwrites(guild) == before
    assert guild.invites_paused_until is None
    assert bot.db.locks == {}
    assert bot.db.data["discord_automod"]["lockdown"] is None


async def test_a_channel_locked_by_hand_stays_locked_after_the_lift():
    bot, guild, service = server()
    bot.db.locks[11] = {"channel_id": 11}
    await service.start_lockdown(guild, LOCK, reason="manual")
    assert bot.db.data["discord_automod"]["lockdown"]["channel_ids"] == [13]
    await service.lift_lockdown(guild)
    assert 11 in bot.db.locks


async def test_invites_paused_before_the_raid_stay_paused():
    bot, guild, service = server()
    earlier = discord.utils.utcnow() + timedelta(hours=5)
    guild.invites_paused_until = earlier
    await service.start_lockdown(guild, LOCK, reason="manual")
    await service.lift_lockdown(guild)
    assert abs((guild.invites_paused_until - earlier).total_seconds()) < 1


async def test_a_refused_lockdown_is_not_a_lockdown():
    bot, guild, service = server()
    for channel in guild.text_channels:
        channel.refuses = True
    report = await service.start_lockdown(
        guild, {**LOCK, "pause_invites": False}, reason="manual")
    assert report.empty and report.failed == 2
    assert await service.lockdown(guild.id) is None


async def test_the_sweeper_lifts_only_what_is_overdue():
    bot, guild, service = server()
    await service.start_lockdown(guild, LOCK, reason="mass_join")
    assert await service.sweep() == 0
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    bot.db.data["discord_automod"]["lockdown"]["until"] = past
    service._state.clear()
    assert await service.sweep() == 1
    assert await service.lockdown(guild.id) is None
    assert len(guild.get_channel(14).sent) == 1


async def test_a_manual_lockdown_never_expires_on_its_own():
    bot, guild, service = server()
    await service.start_lockdown(guild, {**LOCK, "minutes": 0}, reason="manual")
    assert bot.db.data["discord_automod"]["lockdown"]["until"] is None
    assert await service.sweep() == 0


async def test_a_wave_locks_the_server_and_newcomers_are_turned_away(kicks):
    bot, guild, service = server()
    cfg = block(mass_join={"enabled": True, "joins": 3},
                lockdown={"kick_new_joins": True})
    for index, member_id in enumerate((101, 102, 103)):
        outcome = await arrive(service, guild, cfg, member_id, index)
    assert outcome.lockdown.locked == 2 and outcome.kicked == []
    late = await arrive(service, guild, cfg, 104, 4)
    assert late.removed_newest and [k[0] for k in kicks] == [104]


async def test_a_paused_module_ignores_arrivals():
    module = DiscordAutomodModule(SimpleNamespace(), GUILD)
    await module.load_config({"antiraid": {"mass_join": {"enabled": True}}})
    assert module.enabled is True
    module.state = "paused"
    assert await module.on_member_join(SimpleNamespace()) is False


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #

async def test_only_manage_server_may_lock_or_lift():
    bot = make_bot()
    for action_id in ("discord_automod.lockdown_start", "discord_automod.lockdown_lift"):
        result = await run_confirmed(action_id, ctx_for(bot, MEMBER, via_shade=None))
        assert result.status == "refused" and result.reason == "actions.reasons.member_perms"


async def test_locking_without_the_permissions_is_refused():
    bot = make_bot()
    bot.db.get_guild = DB().get_guild
    bot.guild.me.guild_permissions = perms()
    result = await run_confirmed("discord_automod.lockdown_start",
                                 ctx_for(bot, via_shade=None))
    assert result.status == "refused" and result.reason == "actions.reasons.bot_perms"


async def test_lifting_nothing_is_refused():
    bot = make_bot()
    bot.db.get_guild = DB().get_guild
    result = await run_confirmed("discord_automod.lockdown_lift", ctx_for(bot, via_shade=None))
    assert result.status == "refused" and result.reason == "actions.reasons.lockdown_none"


async def test_a_lockdown_discord_refuses_is_failed_not_done(monkeypatch):
    bot = make_bot()
    bot.db.get_guild = DB().get_guild
    bot.guild.me.guild_permissions = perms("manage_guild", "manage_roles")
    monkeypatch.setattr(AntiraidService, "start_lockdown",
                        AsyncMock(return_value=LockdownReport(empty=True, failed=2)))
    result = await run_confirmed("discord_automod.lockdown_start",
                                 ctx_for(bot, via_shade=None))
    assert result.status == "failed" and result.reason == "actions.reasons.discord_forbidden"


async def test_the_dashboard_lift_needs_a_member_who_manages_the_server():
    bot = make_bot()
    bot.db.get_guild = DB().get_guild
    bot.get_guild = lambda gid: bot.guild if gid == GUILD else None
    assert await lift_from_dashboard(bot, 1, ADMIN) == {"ok": False, "error": "guild_not_found"}
    assert await lift_from_dashboard(bot, GUILD, None) == {"ok": False, "error": "forbidden"}
    assert await lift_from_dashboard(bot, GUILD, MEMBER) == {
        "ok": False, "error": "member_perms"}
    assert await lift_from_dashboard(bot, GUILD, ADMIN) == {
        "ok": False, "error": "lockdown_none"}



# --------------------------------------------------------------------------- #

FULL = {"alert_channel_id": GENERAL, "antiraid": {
    **{d: {"enabled": True} for d in antiraid.DETECTIONS}, "ping_role_id": 7}}
STATE = {"active": True, "channel_ids": [1, 2], "until": datetime.now(timezone.utc).isoformat()}


def all_views(locale):
    bot = SimpleNamespace()
    yield screens.AntiraidView(bot, None, locale, FULL)
    yield screens.AntiraidView(bot, None, locale, FULL, STATE)
    yield screens.AntiraidView(bot, None, locale, {}, None, True)
    for detection in antiraid.DETECTIONS:
        yield screens.DetectionView(bot, locale, detection, FULL)
    outcome = RaidOutcome(
        hits=[antiraid.Hit(d, "kick", list(range(1, 25)), 60) for d in antiraid.DETECTIONS],
        kicked=[1, 2], refused=1,
        lockdown=LockdownReport(locked=3, failed=1, invites_paused=True))
    yield antiraid_views.build_alert_card(locale, outcome, state=STATE, ping_role_id=7)
    yield antiraid_views.build_alert_card(locale, report=LockdownReport(locked=1), by=ADMIN)
    yield antiraid_views.build_lifted_card(
        locale, LiftReport(reopened=2, failed=1, invites_restored=True, invites_failed=True))
    yield antiraid_views.build_lifted_card(locale, LiftReport(reopened=2), by=ADMIN)


@pytest.mark.parametrize("locale", LOCALES)
async def test_every_screen_card_and_modal_is_translated(locale):
    for view in all_views(locale):
        dumped = json.dumps(view.to_components(), ensure_ascii=False)
        assert "[modules." not in dumped, dumped
        assert view.total_children_count <= 40
    for detection in antiraid.DETECTIONS:
        rule = antiraid.default_detection(detection)
        payload = screens.DetectionModal(detection, locale, rule).to_dict()
        assert "[modules." not in json.dumps(payload) and len(payload["components"]) <= 5


async def test_boot_shells_listen_to_every_button():
    seen = []
    for view in [screens.AntiraidView(), antiraid_views.AntiraidAlertView(),
                 *[screens.DetectionView(detection=d) for d in antiraid.DETECTIONS]]:
        seen += [i.custom_id for i in view.walk_children()
                 if getattr(i, "custom_id", None)]
    assert len(seen) == len(set(seen))
    for cid in ("raid:lock", "raid:confirm", "raid:cancel", "raid:lift_here", "raid:lift"):
        assert f"moddy:discord_automod:{cid}" in seen


async def test_the_modal_refuses_out_of_range_numbers():
    modal = screens.DetectionModal("mass_join", "fr", antiraid.default_detection("mass_join"))
    modal.fields["joins"]._value, modal.fields["seconds"]._value = "12", "30"
    assert modal.values() == {"joins": 12, "seconds": 30}
    modal.fields["joins"]._value = "1"
    assert modal.values() is None
