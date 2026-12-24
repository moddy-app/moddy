"""The ``!`` moderation commands: parsing, permissions, what really runs, cards.

The actions run for real (Guard, validation, runner) against small Discord
stand-ins: only Discord itself, the database and the DM are faked.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import cogs.text_moderation as tm
from actions import guard, registry
from actions.spec import ActionContext, ActionResult, Actor
from tests.actions.fakes import GUILD, Channel, FakeActionsRepo, Perms, Role
from core.textcmd import parsing
from utils.i18n import t
from utils.sanction_cards import CONFIRM_ACCENT, sanction_confirmation
from utils.text_moderation_views import done_card, help_card, refusal_card, usage_card

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
MOD, TARGET, HIGHER = 111111111111111111, 222222222222222222, 333333333333333333
ABSENT = 444444444444444444
BOT, OWNER = 555555555555555555, 666666666666666666

MOD_PERMS = ("ban_members", "kick_members", "moderate_members", "manage_messages",
             "manage_channels", "manage_roles", "read_message_history", "send_messages")


class OrderedRole(Role):
    def __le__(self, other):
        return self.position <= other.position


def member(member_id: int, position: int, *perms: str):
    fake = MagicMock(spec=discord.Member)
    fake.id = member_id
    fake.mention = f"<@{member_id}>"
    fake.name = f"user{member_id}"
    fake.top_role = OrderedRole(member_id, position)
    fake.guild_permissions = Perms(*perms)
    fake.is_timed_out.return_value = False
    fake.timeout = AsyncMock()
    fake.kick = AsyncMock()
    return fake


class World:
    """One server: a moderator, a member below them, one above, Moddy."""

    def __init__(self, *, mod_perms=MOD_PERMS, bot_perms=MOD_PERMS):
        self.moderator = member(MOD, 10, *mod_perms)
        self.target = member(TARGET, 1)
        self.higher = member(HIGHER, 20)
        self.me = member(BOT, 50, *bot_perms)
        members = {m.id: m for m in (self.moderator, self.target, self.higher, self.me)}
        self.channel = Channel()
        self.guild = SimpleNamespace(
            id=GUILD, name="Test", owner_id=OWNER, me=self.me,
            get_member=members.get, fetch_member=AsyncMock(return_value=None),
            get_channel=lambda cid: self.channel if cid == self.channel.id else None,
            ban=AsyncMock(), unban=AsyncMock(), fetch_ban=AsyncMock())
        self.db = SimpleNamespace(actions=FakeActionsRepo(), add_event=AsyncMock(),
                                  get_case_by_reference=AsyncMock(return_value=None),
                                  get_case_by_id=AsyncMock(), search_cases=AsyncMock(return_value=[]),
                                  revoke_sanction=AsyncMock(return_value=True),
                                  remove_case_evidence=AsyncMock(return_value=0),
                                  list_active_bans=AsyncMock(return_value=[]))
        self.cases = SimpleNamespace(
            record_sanction=AsyncMock(return_value={"id": "1", "reference": "ABC234"}),
            revoke_sanction=AsyncMock(return_value=1))
        self.tasks = []
        self.bot = SimpleNamespace(
            db=self.db, cases=self.cases, module_manager=None,
            spawn=lambda coro, name=None: self.tasks.append(coro),
            get_cog=lambda name: None, get_user=lambda uid: None,
            fetch_user=AsyncMock(side_effect=lambda uid: SimpleNamespace(id=uid, name="gone")),
            get_prefix=AsyncMock(return_value=["!"]),
            expirations=SimpleNamespace(notify_ban_lifted=AsyncMock(return_value=True)))
        self.sent = []
        self.message = SimpleNamespace(
            guild=self.guild, channel=self.channel, author=self.moderator, attachments=[],
            add_reaction=AsyncMock(), delete=AsyncMock())

    def ctx(self):
        async def reply(**kwargs):
            self.sent.append(kwargs["view"])

        return SimpleNamespace(guild=self.guild, channel=self.channel, author=self.moderator,
                               message=self.message, reply=reply, send=reply, clean_prefix="!")

    def run(self, name: str, args: str = "") -> str:
        """Type ``!name args`` and return the text of the answer."""
        cog = tm.TextModeration(self.bot)
        command = next(c for c in tm.TextModeration.__cog_commands__ if c.name == name)

        async def go():
            await command.callback(cog, self.ctx(), args=args)
            while self.tasks:
                await self.tasks.pop(0)

        asyncio.run(go())
        return "\n".join(texts(self.sent[-1])) if self.sent else ""


def texts(view):
    return [item.content for item in view.walk_children()
            if isinstance(item, discord.ui.TextDisplay)]


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    async def locale(bot, guild):
        return "en-US"

    dm = AsyncMock()
    monkeypatch.setattr(tm, "guild_locale", locale)
    monkeypatch.setattr("cogs.moderation_commands._guild_locale", locale)
    monkeypatch.setattr("cogs.moderation_commands._send_sanction_dm", dm)
    return dm


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("token,seconds", [
    ("30m", 1800), ("2h", 7200), ("7d", 604800), ("7j", 604800), ("1w", 604800),
    ("1d12h", 129600), ("2mo", 2 * 30 * 86400), ("1y", 365 * 86400),
])
def test_durations(token, seconds):
    assert parsing.duration(token).total_seconds() == seconds


@pytest.mark.parametrize("token", ["", "10", "spam", "5x", "h", "0m", "1d spam"])
def test_a_word_of_the_reason_is_not_a_duration(token):
    assert parsing.duration(token) is None


def test_ids_references_and_links():
    assert parsing.user_id(f"<@!{TARGET}>") == TARGET
    assert parsing.user_id(str(TARGET)) == TARGET
    assert parsing.user_id("<#123456789012345678>") is None
    assert parsing.user_id("bob") is None
    assert parsing.reference("#abc234") == "ABC234"
    assert parsing.reference("hello") is None
    assert parsing.url("<https://example.com/a.png>".strip("<>")) == "https://example.com/a.png"
    assert parsing.url("javascript:alert(1)") is None


# --------------------------------------------------------------------------- #
# Through discord.py itself
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", list(tm.COMMANDS))
def test_discord_py_sees_one_typed_argument(name):
    """``ctx`` must never be read as something the user typed."""
    command = next(c for c in tm.TextModeration.__cog_commands__ if c.name == name)
    assert list(command.clean_params) == ["args"]


@pytest.mark.parametrize("content,expected", [
    (f"!warn {TARGET} bad language", "**warned**"),
    (f"!avertir <@{TARGET}> bad language", "**warned**"),
    ("!mute", "Command syntax"),
    ('!warn "unclosed quote', "Command syntax"),
])
def test_a_typed_message_reaches_the_command(content, expected):
    from discord.ext import commands

    world = World()

    async def go():
        bot = commands.Bot(command_prefix="!", help_command=None, intents=discord.Intents.none())
        bot._connection.user = SimpleNamespace(id=BOT)
        bot.db, bot.cases, bot.module_manager = world.db, world.cases, None
        bot.spawn = lambda coro, name=None: coro.close()
        bot.fetch_user = world.bot.fetch_user
        await bot.add_cog(tm.TextModeration(bot))
        message = SimpleNamespace(
            content=content, author=world.moderator, guild=world.guild, channel=world.channel,
            attachments=[], _state=bot._connection, add_reaction=AsyncMock())
        world.moderator.bot = False
        context = await bot.get_context(message)

        async def reply(**kwargs):
            world.sent.append(kwargs["view"])

        context.reply = reply
        await context.command.invoke(context)

    asyncio.run(go())
    assert expected in "\n".join(texts(world.sent[-1]))


# --------------------------------------------------------------------------- #
# Permissions
# --------------------------------------------------------------------------- #

def _refusal(action_id, mod_perms, bot_perms):
    world = World(mod_perms=mod_perms, bot_perms=bot_perms)
    ctx = ActionContext(bot=world.bot, guild=world.guild, channel=world.channel,
                        actor=Actor(surface="prefix", member=world.moderator, user_id=MOD))
    registry.load()
    result = guard.check_static(registry.get(action_id), ctx)
    return None if result is None else result.reason_code


@pytest.mark.parametrize("name", list(tm.COMMANDS))
def test_every_command_needs_its_permissions_from_the_member_and_from_moddy(name):
    action_id = tm.COMMANDS[name][0]
    registry.load()
    spec = registry.get(action_id)
    assert spec is not None and spec.member_perms
    assert "shade" not in spec.surfaces
    assert _refusal(action_id, MOD_PERMS, MOD_PERMS) is None
    assert _refusal(action_id, (), MOD_PERMS) == "member_perms"
    if spec.bot_perms:
        assert _refusal(action_id, MOD_PERMS, ()) == "bot_perms"


def test_a_member_without_permission_is_refused_before_anything():
    world = World(mod_perms=())
    answer = world.run("ban", f"{TARGET} spam")
    assert "Missing permission" in answer and "Ban members" in answer
    world.guild.ban.assert_not_called()
    world.cases.record_sanction.assert_not_called()


# --------------------------------------------------------------------------- #
# Sanctions
# --------------------------------------------------------------------------- #

def test_ban_records_the_case_bans_and_sends_the_dm(quiet):
    world = World()
    answer = world.run("ban", f"<@{TARGET}> 7d posting scams")
    kwargs = world.cases.record_sanction.call_args.kwargs
    assert kwargs["action"] == "ban" and kwargs["reason"] == "posting scams"
    assert kwargs["expires_at"] - datetime.now(timezone.utc) > timedelta(days=6, hours=23)
    world.guild.ban.assert_awaited_once()
    assert quiet.await_count == 1
    assert f"<@{TARGET}> **" in answer and "ABC234" in answer and "<t:" in answer


def test_someone_who_left_can_be_banned():
    world = World()
    answer = world.run("ban", f"{ABSENT} raid")
    world.guild.ban.assert_awaited_once()
    assert f"<@{ABSENT}> **" in answer
    assert world.cases.record_sanction.call_args.kwargs["expires_at"] is None


def test_mute_needs_a_duration():
    world = World()
    assert "Command syntax" in world.run("mute", f"{TARGET} being loud")
    world.target.timeout.assert_not_called()


def test_mute_above_28_days_is_refused():
    world = World()
    assert "28d" in world.run("mute", f"{TARGET} 2mo spam")
    world.cases.record_sanction.assert_not_called()


def test_mute_warn_and_kick():
    world = World()
    world.run("mute", f"{TARGET} 1h flood")
    world.target.timeout.assert_awaited_once()
    assert world.target.timeout.call_args.args[0] == timedelta(hours=1)
    assert world.cases.record_sanction.call_args.kwargs["action"] == "mute"
    world.run("warn", f"{TARGET} language")
    assert world.cases.record_sanction.call_args.kwargs["action"] == "warn"
    world.cases.record_sanction.reset_mock()
    world.run("kick", f"{TARGET} ads")
    world.target.kick.assert_awaited_once()
    world.cases.record_sanction.assert_not_called()


def test_the_answer_is_the_card_of_the_slash_command():
    world = World()
    answer = world.run("warn", f"{TARGET} language")
    case = {"id": "1", "reference": "ABC234"}
    slash = sanction_confirmation("warn", [{"user": SimpleNamespace(id=TARGET), "case": case}],
                                  "language", None, "en-US")
    assert answer.replace(str(world.target.mention), f"<@{TARGET}>") == "\n".join(texts(slash))
    container = world.sent[-1].children[0]
    assert container.accent_colour.value == CONFIRM_ACCENT


def test_attachments_of_the_command_become_proofs():
    world = World()
    world.message.attachments = [SimpleNamespace(url="https://cdn/a.png", content_type="image/png")]
    answer = world.run("warn", f"{TARGET} see picture")
    assert world.db.add_event.await_args.kwargs["payload"] == {"url": "https://cdn/a.png",
                                                               "kind": "image"}
    assert "ABC234" in answer


@pytest.mark.parametrize("name,args", [
    ("ban", "spam"), ("kick", "ads"), ("warn", "words"), ("mute", "1h flood"),
])
def test_nobody_sanctions_above_their_rank(name, args):
    world = World()
    answer = world.run(name, f"{HIGHER} {args}")
    assert "highest role" in answer.lower()
    world.cases.record_sanction.assert_not_called()
    world.guild.ban.assert_not_called()


@pytest.mark.parametrize("who", [OWNER, MOD, BOT])
def test_owner_self_and_moddy_cannot_be_banned(who):
    world = World()
    assert "###" in world.run("ban", f"{who} x")
    world.guild.ban.assert_not_called()


@pytest.mark.parametrize("name,args,target", [
    ("ban", "spam", "guild.ban"), ("kick", "ads", "target.kick"),
    ("mute", "1h flood", "target.timeout"),
])
def test_what_discord_refuses_is_never_confirmed(quiet, name, args, target):
    world = World()
    quiet.return_value = SimpleNamespace(delete=AsyncMock())
    owner, method = target.split(".")
    getattr(getattr(world, owner), method).side_effect = discord.Forbidden(
        SimpleNamespace(status=403, reason="x"), "no")
    answer = world.run(name, f"{TARGET} {args}")
    assert t("commands.moderation.errors.all_failed", locale="en-US") in answer
    if name == "mute":
        quiet.assert_not_awaited()
    else:  # a ban / kick DM leaves first, and is taken back
        quiet.return_value.delete.assert_awaited_once()
    assert world.db.actions.runs[-1]["status"] == "failed"


# --------------------------------------------------------------------------- #
# Lifting
# --------------------------------------------------------------------------- #

def test_unban_lifts_and_closes_the_case():
    world = World()
    world.guild.fetch_ban.return_value = SimpleNamespace(user=SimpleNamespace(id=ABSENT))
    assert f"<@{ABSENT}> **unbanned**" in world.run("unban", str(ABSENT))
    world.guild.unban.assert_awaited_once()
    assert world.cases.revoke_sanction.call_args.kwargs["action"] == "ban"
    assert (GUILD, ABSENT, "unban") in world.bot._moddy_initiated_sanctions


def test_unban_of_someone_not_banned():
    world = World()
    world.guild.fetch_ban.side_effect = discord.NotFound(
        SimpleNamespace(status=404, reason="x"), "unknown ban")
    assert "not banned" in world.run("unban", str(ABSENT))
    world.guild.unban.assert_not_called()


def _temp_banned(world, *, expires_at=datetime(2027, 1, 1)):
    """ABSENT is banned on Discord and holds one ban sanction on the server."""
    world.guild.fetch_ban.return_value = SimpleNamespace(user=SimpleNamespace(id=ABSENT))
    world.db.list_active_bans.return_value = [
        {"subject_id": str(ABSENT), "reference": "ABC234", "expires_at": expires_at}]


def test_untempban_lifts_revokes_and_tells_the_member():
    world = World()
    _temp_banned(world)
    answer = world.run("untempban", f"{ABSENT} good behaviour")
    assert f"<@{ABSENT}> **unbanned**" in answer and "ABC234" in answer
    assert "direct message" not in answer
    world.guild.unban.assert_awaited_once()
    assert world.cases.revoke_sanction.call_args.kwargs["action"] == "ban"
    assert (GUILD, ABSENT, "unban") in world.bot._moddy_initiated_sanctions
    told = world.bot.expirations.notify_ban_lifted.await_args.kwargs
    assert told == {"reference": "ABC234", "reason": "good behaviour", "moderator_id": MOD}


@pytest.mark.parametrize("banned,expires_at,expected", [
    (True, None, "This ban is permanent"),
    (True, "none", "no temporary ban"),
    (False, "none", "not banned"),
])
def test_untempban_only_lifts_a_temporary_ban(banned, expires_at, expected):
    world = World()
    if expires_at is None:
        _temp_banned(world, expires_at=None)
    elif not banned:
        world.guild.fetch_ban.side_effect = discord.NotFound(
            SimpleNamespace(status=404, reason="x"), "unknown ban")
    assert expected in world.run("untempban", str(ABSENT))
    world.guild.unban.assert_not_called()
    world.cases.revoke_sanction.assert_not_called()


def test_untempban_says_when_the_member_could_not_be_told():
    world = World()
    _temp_banned(world)
    world.bot.expirations.notify_ban_lifted.return_value = False
    answer = world.run("untempban", str(ABSENT))
    assert "**unbanned**" in answer and "send them an invite" in answer


def test_untempban_refused_by_discord_changes_nothing():
    world = World()
    _temp_banned(world)
    world.guild.unban.side_effect = discord.Forbidden(
        SimpleNamespace(status=403, reason="x"), "no")
    assert "**unbanned**" not in world.run("untempban", str(ABSENT))
    assert world.db.actions.runs[-1]["status"] == "failed"
    world.cases.revoke_sanction.assert_not_called()
    world.bot.expirations.notify_ban_lifted.assert_not_called()


@pytest.mark.parametrize("who", ["mod_perms", "bot_perms"])
def test_untempban_needs_ban_members_on_both_sides(who):
    world = World(**{who: tuple(p for p in MOD_PERMS if p != "ban_members")})
    _temp_banned(world)
    world.run("untempban", str(ABSENT))
    world.guild.unban.assert_not_called()


def _slash(world, *, can_ban=True):
    from cogs.moderation_commands import ModerationCommands

    cog = object.__new__(ModerationCommands)
    cog.bot = world.bot
    interaction = SimpleNamespace(
        guild=world.guild, channel=world.channel, client=world.bot, locale="en-US",
        type=discord.InteractionType.application_command,
        user=world.moderator if can_ban else member(TARGET, 1),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(),
                                 is_done=lambda: False),
        followup=SimpleNamespace(send=AsyncMock()))
    return cog, interaction


def test_the_slash_command_answers_with_the_same_card():
    world = World()
    _temp_banned(world)
    cog, interaction = _slash(world)
    asyncio.run(cog.untempban.callback(cog, interaction, str(ABSENT), None, True))
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    view = interaction.followup.send.await_args.kwargs["view"]
    assert f"<@{ABSENT}> **unbanned**" in "\n".join(texts(view))


def test_the_slash_command_refuses_a_name_that_is_not_an_id():
    world = World()
    cog, interaction = _slash(world)
    asyncio.run(cog.untempban.callback(cog, interaction, "bob", None, True))
    assert interaction.response.send_message.await_args.kwargs["ephemeral"] is True
    world.guild.unban.assert_not_called()


def test_the_autocomplete_lists_temporary_bans_to_who_may_ban():
    world = World()
    world.db.list_active_bans.return_value = [
        {"subject_id": str(ABSENT), "reference": "ABC234",
         "expires_at": datetime(2027, 1, 1, tzinfo=timezone.utc)}]
    cog, interaction = _slash(world)
    choices = asyncio.run(cog._untempban_choices(interaction, ""))
    assert [(c.name, c.value) for c in choices] == [
        ("gone · 2027-01-01 00:00 UTC · ABC234", str(ABSENT))]
    assert world.db.list_active_bans.await_args.kwargs["temporary_only"] is True
    assert asyncio.run(cog._untempban_choices(interaction, "nobody")) == []

    _, outsider = _slash(world, can_ban=False)
    assert asyncio.run(cog._untempban_choices(outsider, "")) == []


def test_unmute():
    world = World()
    assert "not timed out" in world.run("unmute", str(TARGET))
    world.target.is_timed_out.return_value = True
    assert f"<@{TARGET}> **unmuted**" in world.run("unmute", str(TARGET))
    world.target.timeout.assert_awaited_once()
    assert world.target.timeout.call_args.args == (None,)


def _case(reference="ABC234", *, scope=GUILD, subject=TARGET, sanctions=()):
    return {"case": {"id": "11111111-1111-1111-1111-111111111111", "reference": reference,
                     "type": "guild", "subject_type": "discord_user", "subject_id": str(subject),
                     "issuer_type": "discord_user", "issuer_id": str(MOD), "reason": "r",
                     "scope_type": "discord_guild", "scope_id": str(scope), "status": "open"},
            "sanctions": list(sanctions), "events": []}


def test_unwarn_removes_the_latest_warning():
    world = World()
    old = {"id": 1, "action": "warn", "status": "active", "created_at": datetime(2026, 1, 1)}
    new = {"id": 2, "action": "warn", "status": "active", "created_at": datetime(2026, 6, 1)}
    world.db.search_cases.return_value = [{"id": "c"}]
    world.db.get_case_by_id.return_value = _case(sanctions=[old, new])
    assert "one warning less" in world.run("unwarn", f"{TARGET} appeal accepted")
    assert world.db.revoke_sanction.call_args.args[0] == 2


def test_unwarn_without_any_warning():
    assert "no active warning" in World().run("unwarn", str(TARGET))


# --------------------------------------------------------------------------- #
# Cases
# --------------------------------------------------------------------------- #

def test_a_case_of_another_server_cannot_be_touched():
    world = World()
    world.db.get_case_by_reference.return_value = _case(scope=12345)
    for name, args in (("note", "ABC234 hello"), ("proof", "ABC234 https://x.y/z"),
                       ("delproof", "ABC234")):
        assert "does not exist on this server" in world.run(name, args)
    world.db.add_event.assert_not_called()
    world.db.remove_case_evidence.assert_not_called()


def test_note_and_proof():
    world = World()
    world.db.get_case_by_reference.return_value = _case()
    assert "**Comment added**" in world.run("note", "#abc234 seen twice")
    assert world.db.add_event.await_args.args[1] == "comment"
    assert "**added**" in world.run("proof", "ABC234 https://example.com/p.png")
    assert world.db.add_event.await_args.args[1] == "evidence"
    assert "Invalid link" in world.run("proof", "ABC234 ftp://nope")
    world.db.remove_case_evidence.return_value = 2
    assert "**removed**" in world.run("delproof", "ABC234")


def test_the_note_text_is_not_stored_in_the_audit():
    world = World()
    world.db.get_case_by_reference.return_value = _case()
    world.run("note", "ABC234 very private words")
    assert "private" not in str(world.db.actions.runs[-1]["params"])


# --------------------------------------------------------------------------- #
# Channels
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name,args", [
    ("clear", ""), ("clear", "many"), ("clear", "5 everything"), ("slowmode", ""),
    ("unlock", "general"),
])
def test_channel_commands_show_their_syntax(name, args):
    assert "Command syntax" in World().run(name, args)


def test_clear_refuses_more_than_the_limit():
    assert "1000" in World().run("clear", "5000")


def test_slowmode_explains_a_bad_value():
    assert t("commands.slowmode.errors.invalid", locale="en-US", value="soon") in World().run("slowmode", "soon")


def _text_channel(world):
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 777777777777777777
    channel.permissions_for = lambda m: m.guild_permissions
    world.guild.get_channel = {channel.id: channel}.get
    return channel


def test_slowmode_reaches_the_service(monkeypatch):
    world = World()
    channel = _text_channel(world)
    set_slowmode = AsyncMock(return_value=SimpleNamespace(previous=0))
    monkeypatch.setattr("services.channel_slowmode_service.set_slowmode", set_slowmode)
    monkeypatch.setattr(tm, "build_slowmode_card", lambda outcome, locale: discord.ui.LayoutView())
    world.run("slowmode", f"<#{channel.id}> 1h 30m")
    assert set_slowmode.await_args.args[1:4] == (channel, 5400, MOD)


@pytest.mark.parametrize("args,reason,seconds", [
    ("2h raid in progress", "raid in progress", 7200),
    ("calm down", "calm down", None),
    ("", None, None),
])
def test_lock_reads_the_channel_the_duration_and_the_reason(monkeypatch, args, reason, seconds):
    world = World()
    channel = _text_channel(world)
    lock = AsyncMock(return_value=SimpleNamespace(notice_posted=True))
    monkeypatch.setattr("services.channel_lock_service.ChannelLockService.lock", lock)
    monkeypatch.setattr(tm, "build_locked_answer", lambda outcome, locale: discord.ui.LayoutView())
    world.run("lock", f"<#{channel.id}> {args}")
    kwargs = lock.await_args.kwargs
    assert kwargs["reason"] == reason
    assert kwargs["duration"] == (timedelta(seconds=seconds) if seconds else None)


def test_a_lock_refusal_uses_the_slash_command_text(monkeypatch):
    from services.channel_lock_service import LockError

    world = World()
    channel = _text_channel(world)
    monkeypatch.setattr("services.channel_lock_service.ChannelLockService.unlock",
                        AsyncMock(side_effect=LockError("not_locked")))
    answer = world.run("unlock", f"<#{channel.id}>")
    assert "[commands." not in answer and "Moddy" in answer


def test_clear_skips_the_command_message_and_removes_it(monkeypatch):
    world = World()
    monkeypatch.setattr("services.channel_clean_service.is_cleanable", lambda channel: True)
    run = AsyncMock(return_value=SimpleNamespace(deleted=3))
    monkeypatch.setattr("services.channel_clean_service.run", run)
    monkeypatch.setattr(tm, "build_result_card",
                        lambda result, channel_id, locale: discord.ui.LayoutView())

    async def send(**kwargs):
        world.sent.append(kwargs["view"])

    ctx = world.ctx()
    ctx.send = send
    cog = tm.TextModeration(world.bot)
    command = next(c for c in tm.TextModeration.__cog_commands__ if c.name == "clear")
    asyncio.run(command.callback(cog, ctx, args=f"3 <@{TARGET}> links"))
    request = run.await_args.args[1]
    assert (request.amount, request.member_id, request.kind) == (3, TARGET, "clean_links")
    assert run.await_args.kwargs["before"] is world.message
    world.message.delete.assert_awaited_once()


# --------------------------------------------------------------------------- #
# Case browser
# --------------------------------------------------------------------------- #

def test_caselist_only_asks_for_one_moderator_s_cases():
    world = World()
    world.db.count_cases = AsyncMock(return_value=0)
    world.run("caselist", f"<@{HIGHER}>")
    assert world.db.search_cases.await_args.kwargs["issuer_id"] == HIGHER
    world.run("cases", f"<@{TARGET}>")
    assert "issuer_id" not in world.db.search_cases.await_args.kwargs
    assert world.db.search_cases.await_args.kwargs["scope_id"] == GUILD


def test_case_of_another_server_is_not_opened():
    world = World()
    world.db.get_case_by_reference.return_value = _case(scope=12345)
    assert t("commands.cases.browser.not_found_title", locale="en-US") in world.run("case", "ABC234")


def test_after_a_restart_the_public_browser_still_needs_the_permission():
    from utils.cases_views import CasesBrowserView

    async def may(user):
        view = CasesBrowserView(None, mode="server")
        interaction = MagicMock()
        interaction.user = user
        interaction.locale = discord.Locale.american_english
        interaction.response.is_done.return_value = False
        interaction.response.send_message = AsyncMock()
        return await view._may_rehydrate(interaction)

    assert asyncio.run(may(member(TARGET, 1, "manage_messages"))) is True
    assert asyncio.run(may(member(TARGET, 1))) is False


# --------------------------------------------------------------------------- #
# Help and texts
# --------------------------------------------------------------------------- #

def test_help_lists_only_what_the_member_may_use():
    world = World(mod_perms=("moderate_members",))
    cog = tm.TextModeration(world.bot)
    command = next(c for c in tm.TextModeration.__cog_commands__ if c.name == "help")
    asyncio.run(command.callback(cog, world.ctx()))
    answer = "\n".join(texts(world.sent[-1]))
    assert "!warn" in answer and "!ban " not in answer and "!clear" not in answer
    nobody = World(mod_perms=())
    asyncio.run(command.callback(tm.TextModeration(nobody.bot), nobody.ctx()))
    assert nobody.sent == []


@pytest.mark.parametrize("locale", LOCALES)
def test_every_text_exists_in_the_five_locales(locale):
    views = [help_card([(g, [n for n in tm.COMMANDS if tm.COMMANDS[n][2] == g])
                        for g in tm.GROUPS], "!", locale)]
    views += [usage_card(n, tm.COMMANDS[n][1], "!", locale) for n in tm.COMMANDS]
    someone = SimpleNamespace(id=TARGET)
    for action in ("ban", "kick", "mute", "warn"):
        views.append(sanction_confirmation(action, [{"user": someone, "case": None}], "r",
                                           None, locale))
    for kind in ("unban", "unmute", "unwarn"):
        views.append(done_card(kind, user_id=TARGET, locale=locale, reason="r",
                               reference="ABC234"))
    views += [done_card(kind, locale=locale, reference="ABC234", count=1)
              for kind in ("note", "proof", "delproof")]
    for action_id, _, _ in tm.COMMANDS.values():
        for code in ("member_perms", "bot_perms"):
            views.append(refusal_card(ActionResult.refused(code, permissions=["ban_members"]),
                                      action_id, locale))
    for code in ("target_owner", "target_self", "target_bot", "target_unknown",
                 "hierarchy_member", "hierarchy_bot", "target_administrator", "not_banned",
                 "not_timed_out", "no_warning", "no_proof", "lock_duration"):
        views.append(refusal_card(ActionResult.refused(code, param="user_id"),
                                  "moderation.ban", locale))
    for view in views:
        for text in texts(view):
            assert "[commands." not in text and "[actions." not in text, text


def test_no_command_or_alias_is_declared_twice():
    names = [n for name, (_, aliases, _) in tm.COMMANDS.items() for n in (name, *aliases)]
    names += ["help", "aide", "modhelp", "clearcache", "cc", "testbl"]
    assert len(names) == len(set(names))
