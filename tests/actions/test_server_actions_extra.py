"""P2-22: purge, lock, invites pause, nicknames, voice, threads, invites, blocked words.

Everything goes through ``actions.runner`` as in production (Guard, policy,
judge). Discord is the in-memory server of ``tests/actions/server_fakes.py``,
given here the few calls these actions make.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest

from actions import registry, runner
from actions.policy import PolicySettings
from actions.spec import Risk
from services import server_actions_extra_impl as impl
from services.server_actions_extra import BLOCKED_WORDS_RULE, LOCK_PERMISSIONS
from shades.config import ShadesConfig
from tests.actions.server_fakes import (ADMIN, BOT, GENERAL, GUILD, MEMBER, MOD, OWNER, ROLE_STAFF,
                                        Channel, Guild, Message, Moderation, ctx_for, drain,
                                        http_error, make_bot)

EXTRA = {
    "messages.purge": (Risk.HIGH, None),
    "channels.lock": (Risk.HIGH, "channels.unlock"),
    "channels.unlock": (Risk.HIGH, "channels.lock"),
    "server.pause_invites": (Risk.HIGH, "server.resume_invites"),
    "server.resume_invites": (Risk.HIGH, None),
    "members.set_nickname": (Risk.MEDIUM, "members.revert_nickname"),
    "voice.move": (Risk.MEDIUM, None),
    "voice.disconnect": (Risk.MEDIUM, None),
    "threads.create": (Risk.LOW, None),
    "invites.create": (Risk.LOW, None),
    "blocked_words.add": (Risk.MEDIUM, "blocked_words.remove"),
    "blocked_words.remove": (Risk.MEDIUM, "blocked_words.add"),
    "blocked_words.list": (Risk.READ, None),
}
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
VOICE_A, VOICE_B, VOICE_PRIVATE = 801, 802, 803
EXTRA_KEYS = ("manage_nicknames", "move_members", "connect", "manage_guild",
              "create_public_threads", "create_private_threads", "send_messages_in_threads",
              "create_instant_invite")
ALLOW = {"decision": "allow", "reason": "explicit", "manipulation": False}


# --------------------------------------------------------------------------- #
# The few Discord calls these actions make
# --------------------------------------------------------------------------- #

def _now():
    return datetime.now(timezone.utc)


async def _purge(self, *, limit=100, check=None, after=None, bulk=True, reason=None, **_):
    deleted = []
    for message in sorted(self.messages.values(), key=lambda m: m.id, reverse=True)[:limit]:
        if after is not None and getattr(message, "created_at", _now()) <= after:
            continue
        if check is None or check(message):
            deleted.append(message)
    for message in deleted:
        self.messages.pop(message.id, None)
    self.guild.log.append(("purge", self.id, len(deleted), reason))
    return deleted


async def _create_thread(self, *, name, type=None, reason=None, message=None, **_):
    thread = SimpleNamespace(id=self.guild._new_id(), name=name, type=type, parent_id=self.id)
    self.guild.log.append(("create_thread", self.id, name, getattr(type, "name", None), reason))
    return thread


async def _message_thread(self, *, name, reason=None, **_):
    return await _create_thread(self.channel, name=name, reason=reason,
                                type=discord.ChannelType.public_thread)


async def _create_invite(self, *, max_age=0, max_uses=0, unique=True, reason=None, **_):
    self.guild.log.append(("create_invite", self.id, max_age, max_uses, reason))
    return SimpleNamespace(code="abc123", url="https://discord.gg/abc123")


async def _member_edit(self, *, nick=discord.utils.MISSING, reason=None, **_):
    if self.guild.fail is not None:
        raise self.guild.fail
    self.guild.log.append(("edit_member", self.id, nick, reason))
    self.nick = nick


async def _move_to(self, channel, *, reason=None):
    self.guild.log.append(("move", self.id, getattr(channel, "id", None), reason))
    self.voice = SimpleNamespace(channel=channel) if channel is not None else None


class Rule:
    def __init__(self, guild, name, words, creator_id):
        self.guild, self.name, self.creator_id = guild, name, creator_id
        self.id = guild._new_id()
        self.trigger = discord.AutoModTrigger(type=discord.AutoModRuleTriggerType.keyword,
                                              keyword_filter=list(words))

    async def edit(self, *, trigger=None, reason=None, **_):
        self.guild.log.append(("edit_rule", self.id, reason))
        self.trigger = trigger


async def _fetch_rules(self):
    return list(self.rules)


async def _create_rule(self, *, name, event_type, trigger, actions, enabled=False, reason=None):
    rule = Rule(self, name, trigger.keyword_filter, self.me.id)
    self.rules.append(rule)
    self.log.append(("create_rule", rule.id, enabled, reason))
    return rule


async def _guild_edit(self, *, reason=None, **kwargs):
    self.log.append(("edit_guild", tuple(sorted(kwargs)), reason))
    if "invites_disabled_until" in kwargs:
        self.invites_paused_until = kwargs["invites_disabled_until"]
    if "dms_disabled_until" in kwargs:
        self.dms_paused_until = kwargs["dms_disabled_until"]


@pytest.fixture
def world(monkeypatch):
    for cls, name, fn in ((Channel, "purge", _purge), (Channel, "create_thread", _create_thread),
                          (Channel, "create_invite", _create_invite),
                          (Message, "create_thread", _message_thread)):
        monkeypatch.setattr(cls, name, fn, raising=False)
    guild = Guild()
    guild.rules = []
    guild.invites_paused_until = guild.dms_paused_until = None
    guild.fetch_automod_rules = _fetch_rules.__get__(guild)
    guild.create_automod_rule = _create_rule.__get__(guild)
    guild.edit = _guild_edit.__get__(guild)
    for member in guild.members.values():
        member.nick, member.voice = None, None
        member.edit = _member_edit.__get__(member)
        member.move_to = _move_to.__get__(member)
    guild.me._keys += EXTRA_KEYS
    guild.get_member(ADMIN)._keys += EXTRA_KEYS
    guild.get_member(MEMBER)._keys += ("connect",)       # can join the public voice channels
    for channel_id, name in ((VOICE_A, "Vocal A"), (VOICE_B, "Vocal B"),
                             (VOICE_PRIVATE, "Vocal staff")):
        guild.channel_map[channel_id] = Channel(guild, channel_id, name,
                                                kind=discord.ChannelType.voice)
    guild.channel_map[VOICE_PRIVATE]._overwrites[guild.default_role] = \
        discord.PermissionOverwrite(view_channel=False)
    bot = make_bot()
    moderation = Moderation()
    monkeypatch.setattr("services.module_config_actions._moderate", moderation)

    async def get_settings(_bot, _guild_id):
        return ShadesConfig()

    monkeypatch.setattr("modules.shades.get_settings", get_settings)
    return SimpleNamespace(guild=guild, bot=bot, moderation=moderation)


def admin(world, member_id=ADMIN, **kwargs):
    return ctx_for(world.bot, world.guild, member_id, **kwargs)


def shade(world, member_id=ADMIN, text="Moddy, fais-le"):
    """A shade's request (its texts are moderated; HIGH goes to the judge)."""
    from tests.actions.test_server_actions import JudgeLLM, Poster

    world.bot.gateway = SimpleNamespace(llm=JudgeLLM(ALLOW))
    return ctx_for(world.bot, world.guild, member_id, surface="shade", request_text=text,
                   turn_id="t", policy=PolicySettings(), on_pending=Poster())


async def run(action_id, ctx, params):
    return await runner.run(action_id, ctx, params)


def fill(world, count, *, author=MEMBER, start=1, pinned=(), old=()):
    channel = world.guild.get_channel(GENERAL)
    who = world.guild.get_member(author)
    for i in range(start, start + count):
        message = Message(channel, i, f"message {i}", author=who, pinned=i in pinned)
        message.created_at = _now() - (timedelta(days=20) if i in old else timedelta(minutes=5))
        channel.messages[i] = message
    return channel


# --------------------------------------------------------------------------- #
# Declarations
# --------------------------------------------------------------------------- #

def test_every_extra_action_is_declared_with_its_risk_and_inverse():
    registry.load()
    for action_id, (risk, undo) in EXTRA.items():
        spec = registry.get(action_id)
        assert spec is not None, action_id
        assert spec.risk == risk and spec.undo == undo, action_id
        assert spec.module is None
    assert registry.get("members.revert_nickname").surfaces == frozenset({"human", "dashboard"})
    for action_id in ("channels.lock", "server.pause_invites", "blocked_words.add"):
        assert registry.get(action_id).undo_params == "same", action_id
    assert not any(registry.get(a).initiative for a in EXTRA)


def test_descriptions_human_lines_and_reasons_exist_in_the_five_locales():
    registry.load()
    source = Path(impl.__file__).read_text()
    reasons = set(re.findall(r'refused\(\s*"([a-z_]+)"', source))
    humans = set(re.findall(r'human_key="([a-z_.]+)"', source))
    assert {"purge_nothing", "already_locked", "voice_no_access"} <= reasons
    for locale in LOCALES:
        data = json.loads(Path(f"locales/{locale}.json").read_text())
        for key in [registry.get(a).description_key for a in EXTRA] + sorted(humans) + [
                "actions.members.revert_nickname.description"]:
            node = data
            for part in key.split("."):
                node = node[part]
            assert isinstance(node, str) and node, (locale, key)
        for reason in reasons:
            assert data["actions"]["reasons"].get(reason), (locale, reason)


# --------------------------------------------------------------------------- #
# messages.purge
# --------------------------------------------------------------------------- #

async def test_purge_deletes_the_last_messages_and_keeps_no_content(world):
    channel = fill(world, 30)
    result = await run("messages.purge", admin(world), {"channel_id": GENERAL, "count": 10})
    assert result.ok, result
    assert result.done["deleted"] == 10 and len(channel.messages) == 20
    assert min(channel.messages) == 1 and max(channel.messages) == 20   # the last ten went
    await drain(world.bot)
    snapshot = world.bot.db.actions.runs[-1]["snapshot"]
    assert snapshot["count"] == 10 and snapshot["authors"] == {str(MEMBER): 10}
    assert "message" not in json.dumps(snapshot)                         # no content, ever


async def test_purge_keeps_pinned_old_and_the_request_and_filters(world):
    channel = fill(world, 10, pinned=(9,), old=(1, 2))
    fill(world, 5, author=MOD, start=11)
    state = SimpleNamespace(request_message_id=15)
    ctx = admin(world, extras={"shade_turn": state})
    result = await run("messages.purge", ctx, {"channel_id": GENERAL, "count": 100})
    assert result.ok, result
    assert set(channel.messages) == {1, 2, 9, 15}      # old, pinned, the request
    channel = fill(world, 6)
    channel.messages[3].content = "lien d'arnaque ici"
    only = await run("messages.purge", admin(world),
                     {"channel_id": GENERAL, "count": 5, "contains": "ARNAQUE"})
    assert only.done["deleted"] == 1 and 3 not in channel.messages
    fill(world, 4, author=MOD, start=50)
    theirs = await run("messages.purge", admin(world),
                       {"channel_id": GENERAL, "count": 10, "author_id": MOD})
    assert theirs.done["deleted"] == 5          # their 4 new ones + the old request (15)


async def test_purge_rights_and_nothing_to_delete(world):
    fill(world, 3)
    refused = await run("messages.purge", admin(world, MEMBER), {"channel_id": GENERAL, "count": 3})
    assert refused.reason_code == "member_perms"
    empty = await run("messages.purge", admin(world), {"channel_id": VOICE_A, "count": 3})
    assert empty.reason_code == "purge_nothing"
    assert (await run("messages.purge", admin(world), {"channel_id": GENERAL, "count": 101})
            ).reason_code == "invalid_params"


async def test_a_shade_purge_goes_through_the_judge(world):
    fill(world, 5)
    ctx = shade(world, text="Moddy, supprime les 5 derniers messages")
    result = await run("messages.purge", ctx, {"channel_id": GENERAL, "count": 5})
    assert result.ok, result
    assert world.bot.gateway.llm.requests          # the isolated judge was asked


# --------------------------------------------------------------------------- #
# channels.lock / unlock
# --------------------------------------------------------------------------- #

async def test_lock_then_unlock_a_channel(world):
    guild = world.guild
    channel = guild.get_channel(GENERAL)
    channel._overwrites[guild.get_role(ROLE_STAFF)] = discord.PermissionOverwrite(send_messages=True)
    locked = await run("channels.lock", admin(world), {"channel_id": GENERAL})
    assert locked.ok, locked
    overwrite = channel.overwrites[guild.default_role]
    assert all(getattr(overwrite, name) is False for name in LOCK_PERMISSIONS)
    assert not channel.permissions_for(guild.get_member(MEMBER)).send_messages
    assert locked.data["still_writing"] == [f"<@&{ROLE_STAFF}>"]
    again = await run("channels.lock", admin(world), {"channel_id": GENERAL})
    assert again.reason_code == "already_locked"
    unlocked = await run("channels.unlock", admin(world), {"channel_id": GENERAL})
    assert unlocked.ok and guild.default_role not in channel.overwrites
    assert channel.permissions_for(guild.get_member(MEMBER)).send_messages
    assert (await run("channels.unlock", admin(world), {"channel_id": GENERAL})
            ).reason_code == "not_locked"


async def test_unlock_keeps_the_other_permissions_of_everyone(world):
    guild = world.guild
    channel = guild.get_channel(GENERAL)
    channel._overwrites[guild.default_role] = discord.PermissionOverwrite(add_reactions=False)
    assert (await run("channels.lock", admin(world), {"channel_id": GENERAL})).ok
    assert (await run("channels.unlock", admin(world), {"channel_id": GENERAL})).ok
    overwrite = channel.overwrites[guild.default_role]
    assert overwrite.add_reactions is False and overwrite.send_messages is None


async def test_lock_rights_are_checked_in_the_channel(world):
    assert (await run("channels.lock", admin(world, MOD), {"channel_id": GENERAL})
            ).reason_code == "member_perms"


# --------------------------------------------------------------------------- #
# server.pause_invites / resume_invites
# --------------------------------------------------------------------------- #

async def test_pause_and_resume_invites(world):
    guild = world.guild
    result = await run("server.pause_invites", admin(world), {"hours": 6})
    assert result.ok, result
    assert guild.invites_paused_until > _now() + timedelta(hours=5)
    assert guild.dms_paused_until is None                 # not asked: kept as it was
    both = await run("server.pause_invites", admin(world), {"hours": 2, "dms": True})
    assert both.ok and guild.dms_paused_until is not None
    resumed = await run("server.resume_invites", admin(world), {"dms": False})
    assert resumed.ok and guild.invites_paused_until is None
    assert guild.dms_paused_until is not None             # DMs kept paused, as asked
    assert (await run("server.resume_invites", admin(world), {})).ok
    assert (await run("server.resume_invites", admin(world), {})).reason_code == "not_paused"
    assert (await run("server.pause_invites", admin(world), {"hours": 25})
            ).reason_code == "invalid_params"
    assert (await run("server.pause_invites", admin(world), {"invites": False})
            ).reason_code == "invalid_params"
    assert (await run("server.pause_invites", admin(world, MOD), {})).reason_code == "member_perms"


async def test_the_undo_of_a_pause_resumes_what_it_paused(world):
    from tests.actions.test_undo import click

    assert (await run("server.pause_invites", admin(world), {"hours": 3})).ok
    await drain(world.bot)
    run_id = world.bot.db.actions.runs[-1]["id"]
    assert (await click(world, run_id)).ok
    assert world.guild.invites_paused_until is None


# --------------------------------------------------------------------------- #
# members.set_nickname
# --------------------------------------------------------------------------- #

async def test_set_a_nickname_then_undo_it(world):
    from tests.actions.test_undo import click

    member = world.guild.get_member(MEMBER)
    member.nick = "Ancien"
    result = await run("members.set_nickname", shade(world),
                       {"member_id": MEMBER, "nickname": "  Nouveau  "})
    assert result.ok and member.nick == "Nouveau"
    assert world.moderation.texts == ["Nouveau"]             # a shade's text is moderated
    await drain(world.bot)
    assert (await click(world, world.bot.db.actions.runs[-1]["id"])).ok
    assert member.nick == "Ancien"
    reset = await run("members.set_nickname", admin(world), {"member_id": MEMBER, "nickname": ""})
    assert reset.ok and member.nick is None
    assert (await run("members.set_nickname", admin(world), {"member_id": MEMBER})
            ).reason_code == "no_change"


@pytest.mark.parametrize("target, reason", [(OWNER, "target_owner"), (BOT, "target_bot")])
async def test_nickname_targets_go_through_the_guard(world, target, reason):
    result = await run("members.set_nickname", admin(world), {"member_id": target, "nickname": "x"})
    assert result.reason_code == reason


async def test_a_refused_nickname_text_changes_nothing(world):
    world.moderation.allowed = False
    result = await run("members.set_nickname", shade(world), {"member_id": MEMBER, "nickname": "x"})
    assert result.status == "refused" and world.guild.get_member(MEMBER).nick is None


# --------------------------------------------------------------------------- #
# voice.move / voice.disconnect
# --------------------------------------------------------------------------- #

async def test_move_and_disconnect_a_member_in_voice(world):
    guild = world.guild
    member = guild.get_member(MEMBER)
    assert (await run("voice.move", admin(world), {"member_id": MEMBER, "channel_id": VOICE_B})
            ).reason_code == "not_in_voice"
    member.voice = SimpleNamespace(channel=guild.get_channel(VOICE_A))
    moved = await run("voice.move", admin(world), {"member_id": MEMBER, "channel_id": VOICE_B})
    assert moved.ok and member.voice.channel.id == VOICE_B
    # Never into a channel the member could not join themself (the staff can see it).
    private = guild.get_channel(VOICE_PRIVATE)
    for staff in (ADMIN, BOT):
        private._overwrites[guild.get_member(staff)] = discord.PermissionOverwrite(
            view_channel=True, connect=True)
    hidden = await run("voice.move", admin(world),
                       {"member_id": MEMBER, "channel_id": VOICE_PRIVATE})
    assert hidden.reason_code == "voice_no_access"
    assert (await run("voice.move", admin(world), {"member_id": MEMBER, "channel_id": GENERAL})
            ).reason_code == "not_a_voice_channel"
    gone = await run("voice.disconnect", admin(world), {"member_id": MEMBER})
    assert gone.ok and member.voice is None


async def test_disconnect_needs_move_members_where_the_member_is(world):
    member = world.guild.get_member(MEMBER)
    member.voice = SimpleNamespace(channel=world.guild.get_channel(VOICE_A))
    result = await run("voice.disconnect", admin(world, MOD), {"member_id": MEMBER})
    assert result.reason_code == "member_perms" and member.voice is not None


# --------------------------------------------------------------------------- #
# threads.create / invites.create
# --------------------------------------------------------------------------- #

async def test_create_threads(world):
    channel = fill(world, 1)
    public = await run("threads.create", admin(world), {"channel_id": GENERAL, "name": "Idées"})
    assert public.ok and world.guild.log[-1][3] == "public_thread"
    from_msg = await run("threads.create", admin(world),
                         {"channel_id": GENERAL, "name": "Suite", "message_id": 1})
    assert from_msg.ok
    assert (await run("threads.create", admin(world), {
        "channel_id": GENERAL, "name": "x", "message_id": 1, "private": True})
    ).reason_code == "thread_private_from_message"
    private = await run("threads.create", admin(world),
                        {"channel_id": GENERAL, "name": "Staff", "private": True})
    assert private.ok and world.guild.log[-1][3] == "private_thread"
    assert (await run("threads.create", admin(world), {"channel_id": VOICE_A, "name": "x"})
            ).reason_code == "thread_channel_type"
    assert channel is world.guild.get_channel(GENERAL)


async def test_create_an_invite_gives_its_link_to_the_turn(world):
    result = await run("invites.create", admin(world), {"channel_id": GENERAL, "max_age_hours": 2})
    assert result.ok and result.data["url"] == "https://discord.gg/abc123"
    assert result.data["links"] == ["https://discord.gg/abc123"]
    assert world.guild.log[-1][2] == 7200
    assert (await run("invites.create", admin(world), {"channel_id": GENERAL, "max_age_hours": 200})
            ).reason_code == "invalid_params"


async def test_the_link_an_action_made_is_allowed_in_the_shade_answer():
    from services.shades_service import _Tooling

    tooling = _Tooling(ctx=SimpleNamespace(extras={}), tools=[], channel=None, member=None)
    tooling.allowed_texts = ["the conversation"]
    await tooling._on_result(SimpleNamespace(ok=True, action_id="invites.create",
                                             data={"links": ["https://discord.gg/abc123"]},
                                             done={}, manipulation=False))
    assert "https://discord.gg/abc123" in tooling.allowed_texts
    from shades import safety

    assert safety._url_allowed("https://discord.gg/abc123",
                               " ".join(tooling.allowed_texts).casefold())


# --------------------------------------------------------------------------- #
# blocked_words.*
# --------------------------------------------------------------------------- #

async def test_blocked_words_keep_one_rule_of_their_own(world):
    guild = world.guild
    other = Rule(guild, "Anti-spam du staff", ["spam"], ADMIN)
    guild.rules.append(other)
    added = await run("blocked_words.add", admin(world), {"words": ["Arnaque", " arnaque ", "nul"]})
    assert added.ok and added.done == {"added": 2, "total": 2}
    rule = [r for r in guild.rules if r.name == BLOCKED_WORDS_RULE][0]
    assert rule.trigger.keyword_filter == ["arnaque", "nul"]
    more = await run("blocked_words.add", admin(world), {"words": ["nul", "pourri"]})
    assert more.done == {"added": 1, "total": 3} and len(guild.rules) == 2
    assert (await run("blocked_words.add", admin(world), {"words": ["nul"]})).reason_code == \
        "no_change"
    listed = await run("blocked_words.list", admin(world), {})
    assert listed.data["words"] == ["arnaque", "nul", "pourri"]
    removed = await run("blocked_words.remove", admin(world), {"words": ["NUL"]})
    assert removed.ok and rule.trigger.keyword_filter == ["arnaque", "pourri"]
    assert other.trigger.keyword_filter == ["spam"]                    # never touched
    assert (await run("blocked_words.add", admin(world, MOD), {"words": ["x"]})
            ).reason_code == "member_perms"
    assert (await run("blocked_words.add", admin(world), {"words": ["x" * 61]})
            ).reason_code == "invalid_params"


async def test_a_discord_refusal_after_the_checks_is_a_failure(world):
    world.guild.fail = http_error(code=50013)
    result = await run("members.set_nickname", admin(world), {"member_id": MEMBER, "nickname": "y"})
    assert result.status == "failed" and result.reason_code == "discord_forbidden"
