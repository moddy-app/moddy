"""The rules Moddy applies itself in Discord AutoMod: detection, sanctions,
removal, exemptions, and the order that keeps ``automod_ai`` from sanctioning a
second time."""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from cogs.module_events import ModuleEvents
from modules.discord_automod import DiscordAutomodModule
from core.nativeautomod import filters
from core.nativeautomod import rules as core
from services import discord_automod_filters as runtime
from services import discord_automod_service
from tests.actions.config_fakes import BOT, GUILD, make_bot, perms

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
CHAT, ALERTS, CATEGORY, ROLE = 500, 501, 502, 503
AUTHOR = 600
#: Built at run time: a token-shaped string in the repository trips secret scanners.
TOKEN = ".".join((base64.urlsafe_b64encode(b"123456789012345678").decode().rstrip("="),
                  "Gabc12", "x" * 38))


def on(**rules):
    return core.normalize_config({
        "alert_channel_id": ALERTS,
        "filters": {name: {"enabled": True, **spec} for name, spec in rules.items()}})


# --------------------------------------------------------------------------- #
# Detection
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("text, percent", [
    ("STOP SHOUTING NOW", 100),
    ("Hello there everyone", 6),
    ("ok LOL", 0),                                   # too short to judge
    ("https://EXAMPLE.COM/LOUDPATH hello friends", 0),
    ("`SELECT * FROM USERS` did it for me", 0),
    ("ÉNORMÉMENT DE BRUIT", 100),
])
def test_caps_only_reads_what_was_typed(text, percent):
    assert filters.caps_percent(text, 10) == percent


@pytest.mark.parametrize("text, count", [
    ("😀😀😀", 3),
    ("<:moddy:123456789012345678> <a:wave:123456789012345679>", 2),
    ("👨‍👩‍👧‍👦", 1),                                 # one family, not four people
    ("👍🏽", 1),
    ("🇫🇷 🇧🇪", 2),
    ("1️⃣ 2️⃣", 2),
    ("price: 12 # 3 * 4", 0),
])
def test_emojis_are_counted_as_seen(text, count):
    assert filters.count_emojis(text) == count


@pytest.mark.parametrize("text, hit", [
    ("nooooooooooooo", True),
    ("noooo", False),
    ("see https://a.example/aaaaaaaaaaaaaaaa", False),
    ("a            b", False),                        # spaces are not characters
    ("!!!!!!!!!!!!", True),
])
def test_repeated_characters(text, hit):
    assert filters.has_repeated(text, 10) is hit


def test_a_token_is_told_apart_from_lookalikes():
    assert filters.has_token(f"here: {TOKEN}")
    assert not filters.has_token("aaaaaaaaaaaaaaaaaaaaaaaa.bbbbbb.cccccccccccccccccccccccccccc")
    assert not filters.has_token("nothing to see")


def test_dangerous_files():
    assert filters.dangerous_file(["photo.png", "Nitro.EXE"]) == "Nitro.EXE"
    assert filters.dangerous_file(["notes.txt"]) is None


def test_thresholds_are_bounded_and_durations_follow_the_action():
    config = on(flood={"messages": 1, "seconds": 9999, "action": "mute"},
                caps={"action": "ban"}, emojis={"action": "nonsense", "duration_seconds": 5})
    flood = config["filters"]["flood"]
    assert (flood["messages"], flood["seconds"], flood["duration_seconds"]) == (3, 60, 3600)
    assert config["filters"]["caps"]["duration_seconds"] == 0          # permanent
    emojis = config["filters"]["emojis"]
    assert (emojis["action"], emojis["duration_seconds"]) == ("delete", 0)


def test_a_saved_discord_timeout_becomes_a_mute():
    protection = core.normalize_protection("words", {"enabled": True, "timeout_seconds": 300})
    assert (protection["action"], protection["duration_seconds"]) == ("mute", 300)
    chosen = core.normalize_protection("words", {"timeout_seconds": 300, "action": "warn"})
    assert chosen["action"] == "warn" and "timeout_seconds" not in chosen


def test_a_rule_exemption_reaches_the_discord_rule():
    config = core.normalize_config({
        "exempt_role_ids": [1],
        "protections": {"invites": {"enabled": True, "exempt_role_ids": [1, 2],
                                    "exempt_channel_ids": [3]}}})
    spec = core.build_spec("invites", config)
    assert spec["exempt_role_ids"] == [1, 2] and spec["exempt_channel_ids"] == [3]


def test_one_message_one_sanction_the_heaviest():
    config = on(caps={"action": "warn"}, emojis={"action": "kick"})
    hits = [filters.Hit("caps", [(1, 2)]), filters.Hit("emojis", [(1, 2)])]
    best = filters.strongest(hits, config["filters"])
    assert best.rule == "emojis" and best.messages == [(1, 2)]


# --------------------------------------------------------------------------- #
# A server to act on
# --------------------------------------------------------------------------- #

class Channel:
    def __init__(self, channel_id, *, category_id=None, keys=("view_channel", "send_messages",
                                                             "manage_messages")):
        self.id, self.category_id = channel_id, category_id
        self.permissions = perms(*keys)
        self.deleted, self.sent = [], []
        self.refuse = None
        self.mention = f"<#{channel_id}>"
        self.name = "chat"

    def permissions_for(self, member):
        return self.permissions

    async def delete_messages(self, messages, **kwargs):
        if self.refuse:
            raise self.refuse
        self.deleted += [m.id for m in messages]

    def get_partial_message(self, message_id):
        async def delete():
            if self.refuse:
                raise self.refuse
            self.deleted.append(message_id)

        return SimpleNamespace(delete=delete)

    async def send(self, **kwargs):
        self.sent.append(kwargs)


def make_member(*keys, position=1, roles=()):
    member = MagicMock(spec=discord.Member)
    member.id, member.bot = AUTHOR, False
    member.guild_permissions = perms(*keys)
    member.top_role = SimpleNamespace(position=position, __ge__=lambda o: position >= o.position)
    member.roles = [SimpleNamespace(id=r) for r in roles]
    return member


class Server:
    def __init__(self):
        self.bot = make_bot()
        self.guild = self.bot.guild
        self.chat = Channel(CHAT, category_id=CATEGORY)
        self.alerts = Channel(ALERTS)
        channels = {CHAT: self.chat, ALERTS: self.alerts}
        self.guild.get_channel = self.guild.get_channel_or_thread = channels.get
        self.service = runtime.DiscordAutomodFilters(self.bot)
        self.member = make_member()
        self.member.guild = self.guild
        self.member.top_role = self.guild.role_map[next(iter(self.guild.role_map))]
        self.next_id = 0

    def message(self, content="", *, files=(), member=None, channel=None):
        self.next_id += 1
        member = member or self.member
        member.guild = self.guild
        return SimpleNamespace(
            id=self.next_id, guild=self.guild, author=member, content=content,
            channel=channel or self.chat, webhook_id=None, is_system=lambda: False,
            attachments=[SimpleNamespace(filename=f) for f in files])

    async def say(self, content, config, *, now=0.0, **kwargs):
        return await self.service.handle_message(self.message(content, **kwargs), config,
                                                 now=now)


@pytest.fixture
def sanctions(monkeypatch):
    from services import sanction_service
    from utils import global_sanctions

    applied = AsyncMock(return_value=SimpleNamespace(discord_ok=True))
    monkeypatch.setattr(sanction_service, "apply_sanction", applied)
    monkeypatch.setattr(global_sanctions, "is_limited", AsyncMock(return_value=False))
    return applied


def card(sent):
    return json.dumps(sent["view"].to_components(), ensure_ascii=False)


# --------------------------------------------------------------------------- #
# Removal and sanctions
# --------------------------------------------------------------------------- #

async def test_a_flood_is_removed_sanctioned_once_then_quietly(sanctions):
    server = Server()
    config = on(flood={"messages": 3, "seconds": 5, "action": "mute", "duration_seconds": 600})
    assert not await server.say("a1", config, now=0)
    assert not await server.say("a2", config, now=1)
    assert await server.say("a3", config, now=2)
    assert server.chat.deleted == [1, 2, 3]
    call = sanctions.await_args
    assert call.args[4] == "mute" and call.kwargs["duration"] == timedelta(seconds=600)
    assert await server.say("a4", config, now=3)
    assert server.chat.deleted == [1, 2, 3, 4]
    assert sanctions.await_count == 1 and len(server.alerts.sent) == 1
    assert not await server.say("later", config, now=60)


async def test_copies_are_removed_and_never_deleted_twice(sanctions):
    server = Server()
    config = on(duplicate={"messages": 3, "seconds": 30, "action": "warn"})
    for at, text in enumerate(("Buy now", "buy   NOW", "buy now", "buy now")):
        await server.say(text, config, now=at)
    assert server.chat.deleted == [1, 2, 3, 4]
    assert sanctions.await_count == 1                  # a burst is one offence
    assert not await server.say("something else", config, now=5)


async def test_delete_only_leaves_a_note_and_an_alert(sanctions):
    server = Server()
    config = on(caps={})
    assert await server.say("STOP SHOUTING NOW", config)
    sanctions.assert_not_awaited()
    (note,) = server.chat.sent
    assert note["delete_after"] == 8 and str(AUTHOR) in card(note)
    (alert,) = server.alerts.sent
    assert "STOP SHOUTING NOW" in card(alert)
    assert alert["allowed_mentions"].users is False


async def test_a_token_is_removed_and_never_repeated(sanctions):
    server = Server()
    assert await server.say(f"my bot {TOKEN}", on(tokens={"action": "warn"}))
    (alert,) = server.alerts.sent
    assert TOKEN not in card(alert)
    assert TOKEN not in sanctions.await_args.kwargs["reason"]


async def test_a_dangerous_file(sanctions):
    server = Server()
    assert await server.say("", on(files={"action": "ban"}), files=("free-nitro.scr",))
    assert sanctions.await_args.args[4] == "ban"
    assert "free-nitro.scr" in card(server.alerts.sent[0])


async def test_a_refused_deletion_is_said_and_no_note_is_left(sanctions):
    server = Server()
    server.chat.refuse = discord.Forbidden(
        SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
    assert await server.say("STOP SHOUTING NOW", on(caps={}))
    assert not server.chat.sent
    assert "could not delete" in card(server.alerts.sent[0])


async def test_escalation_and_the_rule_sanction_are_not_stacked(sanctions):
    server = Server()
    config = on(caps={"action": "warn"})
    config["escalation"] = {"window_minutes": 60, "steps": core.normalize_steps(
        [{"count": 2, "action": "mute", "duration_seconds": 600}])}
    await server.say("STOP SHOUTING NOW", config, now=0)
    await server.say("STOP SHOUTING AGAIN", config, now=100)
    assert [c.args[4] for c in sanctions.await_args_list] == ["warn", "mute"]


async def test_a_burst_never_holds_back_a_heavier_sanction(sanctions):
    server = Server()
    config = on(caps={"action": "warn"}, files={"action": "ban"})
    await server.say("STOP SHOUTING NOW", config, now=0)
    await server.say("STOP SHOUTING AGAIN", config, now=1)
    await server.say("", config, now=2, files=("virus.exe",))
    assert [c.args[4] for c in sanctions.await_args_list] == ["warn", "ban"]


async def test_a_member_moddy_cannot_reach_is_only_filtered(sanctions):
    server = Server()
    server.member.top_role = server.guild.role_map[list(server.guild.role_map)[1]]
    assert await server.say("STOP SHOUTING NOW", on(caps={"action": "ban"}))
    sanctions.assert_not_awaited()
    assert server.chat.deleted and "could not be applied" in card(server.alerts.sent[0])


@pytest.mark.parametrize("config", [
    core.normalize_config({"exempt_channel_ids": [CHAT], "filters": {"caps": {"enabled": True}}}),
    core.normalize_config({"exempt_role_ids": [ROLE], "filters": {"caps": {"enabled": True}}}),
    on(caps={"exempt_channel_ids": [CATEGORY]}),
    on(caps={"exempt_role_ids": [ROLE]}),
], ids=["module channel", "module role", "rule category", "rule role"])
async def test_exemptions(sanctions, config):
    server = Server()
    server.member.roles = [SimpleNamespace(id=ROLE)]
    assert not await server.say("STOP SHOUTING NOW", config)
    assert not server.chat.deleted


async def test_moderators_bots_and_webhooks_are_not_filtered(sanctions):
    server = Server()
    config = on(caps={})
    assert not await server.say("STOP SHOUTING NOW", config,
                                member=make_member("manage_messages"))
    bot_member = make_member()
    bot_member.bot = True
    assert not await server.say("STOP SHOUTING NOW", config, member=bot_member)
    message = server.message("STOP SHOUTING NOW")
    message.webhook_id = 1
    assert not await server.service.handle_message(message, config)


async def test_an_edit_is_read_again_but_never_counted_as_a_new_message(sanctions):
    server = Server()
    config = on(caps={}, flood={"messages": 3, "seconds": 5})
    edit = server.message("NOW I AM SHOUTING")
    assert await server.service.handle_message(edit, config, edited=True)
    for _ in range(5):
        fine = server.message("fine")
        assert not await server.service.handle_message(fine, config, edited=True)


# --------------------------------------------------------------------------- #
# Module, permissions, order
# --------------------------------------------------------------------------- #

async def test_the_module_runs_with_a_filter_alone():
    module = DiscordAutomodModule(SimpleNamespace(), GUILD)
    await module.load_config({"filters": {"caps": {"enabled": True}}})
    assert module.enabled is True
    assert DiscordAutomodModule.channel_requirements(
        {"alert_channel_id": ALERTS, "filters": {"caps": {"enabled": True}}}) == {
            ALERTS: ["view_channel", "send_messages"]}


async def test_each_action_needs_its_permission():
    bot = make_bot()
    bot.guild.me.guild_permissions = perms("manage_guild", "moderate_members")
    module = DiscordAutomodModule(bot, GUILD)
    caps = {"filters": {"caps": {"enabled": True}}}
    ok, error = await module.validate_config(caps)
    assert not ok and "manage messages" in error.lower()
    bot.guild.me.guild_permissions = perms("manage_guild", "moderate_members",
                                           "manage_messages")
    assert (await module.validate_config(caps))[0]
    ok, error = await module.validate_config(
        {"protections": {"invites": {"enabled": True, "action": "kick"}}})
    assert not ok and "kick members" in error.lower()


async def test_a_blocked_message_applies_the_rule_action(sanctions):
    from tests.test_discord_automod import ready, execution

    config = core.normalize_config(
        {"protections": {"invites": {"enabled": True, "action": "kick"}}})
    bot, guild, rule, svc = await ready(config)
    await svc.handle_execution(execution(guild, rule.id), config)
    await svc.handle_execution(execution(guild, rule.id), config)
    assert [c.args[4] for c in sanctions.await_args_list] == ["kick"]


async def test_a_taken_message_never_reaches_automod_ai():
    filtering = SimpleNamespace(enabled=True, on_message=AsyncMock(return_value=True))
    automod_ai = SimpleNamespace(enabled=True, on_message=AsyncMock())

    async def instance(guild_id, module_id):
        return {"discord_automod": filtering, "automod_ai": automod_ai}.get(module_id)

    cog = ModuleEvents(SimpleNamespace(
        module_manager=SimpleNamespace(get_module_instance=instance)))
    message = SimpleNamespace(author=SimpleNamespace(bot=False),
                              guild=SimpleNamespace(id=GUILD), content="x", attachments=[])
    await cog.on_message(message)
    automod_ai.on_message.assert_not_awaited()
    filtering.on_message.return_value = False
    await cog.on_message(message)
    automod_ai.on_message.assert_awaited_once()


@pytest.mark.parametrize("locale", LOCALES)
def test_every_notice_and_alert_is_translated(locale):
    from utils.discord_automod_views import build_alert, build_notice

    for rule in filters.FILTERS:
        dumped = json.dumps(build_notice(locale, rule=rule, user_id=AUTHOR).to_components())
        assert "[modules." not in dumped
    for action in (None, *filters.ACTIONS):
        view = build_alert(locale, rule_name="x", user_id=AUTHOR, channel_id=CHAT,
                           action=action, seconds=0, content="hi", removed=False, refused=True)
        assert "[modules." not in json.dumps(view.to_components())
