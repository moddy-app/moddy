"""/slowmode — channel moderation (docs/features/CHANNEL_MODERATION.md).

Pure rules (duration, 6 h limit), the service with a fake channel and a real
Adaptive Slowmode module (the hand-over: pause while a manual value stands,
resume on 0, survive a restart), the card, the command gates and the i18n
coverage.
"""

from __future__ import annotations

import json
import time
import types
from pathlib import Path

import discord
import pytest

from core.channelmod import slowmode as rules
from core.channelmod.slowmode import MAX_SLOWMODE, SlowmodeError
from cogs import channel_moderation as cog_module
from cogs.channel_moderation import ChannelModeration
from modules.adaptive_slowmode import AdaptiveSlowmodeModule
from services import channel_slowmode_service as service
from services.channel_slowmode_service import SlowmodeOutcome
from utils.errors import BotMissingPermissions, MissingPermissions, ModdyError
from utils.slowmode_views import build_slowmode_card

LOCALES = ["fr", "en-US", "es-ES", "pt-BR", "de"]
ROOT = Path(__file__).resolve().parent.parent


# ── fakes ────────────────────────────────────────────────────────────────────


class FakeDB:
    def __init__(self):
        self.holds = {}

    async def set_slowmode_hold(self, channel_id, guild_id, *, delay, set_by):
        self.holds[channel_id] = (guild_id, delay, set_by)

    async def delete_slowmode_hold(self, channel_id):
        return self.holds.pop(channel_id, None) is not None

    async def list_slowmode_holds(self, guild_id):
        return {c: d for c, (g, d, _) in self.holds.items() if g == guild_id}


class FakeText(discord.TextChannel):
    def __init__(self, guild, id=900, *, delay=0, perms=None, refuse=False):
        self.id = id
        self.guild = guild
        self.slowmode_delay = delay
        self._perms = perms or discord.Permissions(view_channel=True, manage_channels=True)
        self.edits = []
        self.refuse = refuse

    def permissions_for(self, member):
        return self._perms

    async def edit(self, **kwargs):
        if self.refuse:
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason="no"), "Missing Permissions")
        self.edits.append(kwargs)
        self.slowmode_delay = kwargs["slowmode_delay"]


class FakeBot:
    def __init__(self, guild):
        self.db = FakeDB()
        self.guild = guild
        self.module = None
        self.module_manager = types.SimpleNamespace(get_module_instance=self._module)

    async def _module(self, guild_id, module_id):
        return self.module

    def get_guild(self, gid):
        return self.guild

    def wait_until_ready(self):
        return None


def make_world(watch=True, delay=0):
    guild = types.SimpleNamespace(id=5, me=types.SimpleNamespace(id=99))
    channel = FakeText(guild, delay=delay)
    guild.get_channel = lambda cid: channel if cid == channel.id else None
    bot = FakeBot(guild)
    module = AdaptiveSlowmodeModule(bot, 5)
    module.channels_config = {900: {"min_delay": 0, "max_delay": 120, "sensitivity": "medium"}} if watch else {}
    module._channel_states = {}
    module.enabled = watch
    bot.module = module if watch else None
    return types.SimpleNamespace(guild=guild, channel=channel, bot=bot, module=module)


# ── pure rules ───────────────────────────────────────────────────────────────


class TestParse:
    @pytest.mark.parametrize("text,seconds", [
        ("0", 0), ("off", 0), ("OFF", 0), ("10", 10), ("10s", 10), ("5m", 300), ("1h", 3600),
        ("1h30m", 5400), ("1h 30m 5s", 5405), ("6h", 21600), ("21600", 21600), ("360m", 21600)])
    def test_valid(self, text, seconds):
        assert rules.parse_delay(text) == seconds

    @pytest.mark.parametrize("text", ["6h1s", "21601", "7h", "1d", "361m"])
    def test_above_six_hours_is_refused_with_its_own_code(self, text):
        with pytest.raises(SlowmodeError) as caught:
            rules.parse_delay(text)
        assert caught.value.code == "too_long"

    @pytest.mark.parametrize("text", ["", "  ", None, "abc", "-5", "5x", "1h junk", "1.5h", "h"])
    def test_garbage_is_invalid(self, text):
        with pytest.raises(SlowmodeError) as caught:
            rules.parse_delay(text)
        assert caught.value.code == "invalid"

    def test_the_limit_is_discords(self):
        assert MAX_SLOWMODE == 6 * 3600

    @pytest.mark.parametrize("seconds,text", [(0, "0s"), (45, "45s"), (300, "5m"), (5400, "1h 30m"), (21600, "6h"), (3661, "1h 1m 1s")])
    def test_format(self, seconds, text):
        assert rules.format_delay(seconds) == text


# ── the service and the adaptive hand-over ───────────────────────────────────


class TestService:
    async def test_the_slowmode_is_applied_and_zero_removes_it(self):
        w = make_world(watch=False)
        out = await service.set_slowmode(w.bot, w.channel, 30, 11, audit_reason="x")
        assert w.channel.slowmode_delay == 30 and out.changed and out.previous == 0
        assert w.channel.edits[0]["reason"] == "x"
        out = await service.set_slowmode(w.bot, w.channel, 0, 11, audit_reason="x")
        assert w.channel.slowmode_delay == 0 and out.previous == 30

    async def test_an_unchanged_value_does_not_call_discord(self):
        w = make_world(watch=False, delay=30)
        out = await service.set_slowmode(w.bot, w.channel, 30, 11, audit_reason="x")
        assert w.channel.edits == [] and not out.changed

    async def test_a_channel_the_module_does_not_watch_gets_no_hold(self):
        w = make_world(watch=False)
        out = await service.set_slowmode(w.bot, w.channel, 30, 11, audit_reason="x")
        assert out.adaptive == service.ADAPTIVE_NONE and w.bot.db.holds == {}

    async def test_the_module_missing_altogether_is_fine(self):
        w = make_world(watch=False)
        w.bot.module_manager = None
        out = await service.set_slowmode(w.bot, w.channel, 30, 11, audit_reason="x")
        assert out.adaptive == service.ADAPTIVE_NONE

    async def test_a_watched_channel_is_paused_and_the_hold_is_stored(self):
        w = make_world()
        out = await service.set_slowmode(w.bot, w.channel, 60, 11, audit_reason="x")
        assert out.adaptive == service.ADAPTIVE_PAUSED
        assert w.module.held == {900: 60} and w.bot.db.holds == {900: (5, 60, 11)}

    async def test_zero_on_a_held_channel_hands_it_back(self):
        w = make_world()
        await service.set_slowmode(w.bot, w.channel, 60, 11, audit_reason="x")
        out = await service.set_slowmode(w.bot, w.channel, 0, 11, audit_reason="x")
        assert out.adaptive == service.ADAPTIVE_RESUMED
        assert w.module.held == {} and w.bot.db.holds == {}
        assert w.module._channel_states[900].current_level == -1 if 900 in w.module._channel_states else True

    async def test_a_discord_refusal_changes_nothing_and_does_not_pause_the_module(self):
        w = make_world()
        w.channel.refuse = True
        with pytest.raises(discord.Forbidden):
            await service.set_slowmode(w.bot, w.channel, 60, 11, audit_reason="x")
        assert w.module.held == {} and w.bot.db.holds == {}

    async def test_a_refusal_keeps_the_previous_hold(self):
        w = make_world()
        await service.set_slowmode(w.bot, w.channel, 60, 11, audit_reason="x")
        w.channel.refuse = True
        with pytest.raises(discord.Forbidden):
            await service.set_slowmode(w.bot, w.channel, 90, 11, audit_reason="x")
        assert w.module.held == {900: 60}

    async def test_a_database_failure_does_not_undo_the_slowmode(self):
        w = make_world()

        async def boom(*a, **k):
            raise RuntimeError("db down")

        w.bot.db.set_slowmode_hold = boom
        out = await service.set_slowmode(w.bot, w.channel, 60, 11, audit_reason="x")
        assert w.channel.slowmode_delay == 60 and out.adaptive == service.ADAPTIVE_PAUSED
        assert w.module.held == {900: 60}   # still paused in memory


class TestAdaptiveRespectsTheHold:
    async def spike(self, module, channel, n=200):
        state = module._channel_states.setdefault(900, __import__("modules.adaptive_slowmode", fromlist=["ChannelState"]).ChannelState())
        now = time.monotonic()
        for i in range(n):
            state.message_log.append((now, i))
        return now

    async def test_a_burst_of_activity_does_not_override_a_manual_slowmode(self):
        w = make_world(delay=45)
        w.module.hold(900, 45)
        now = await self.spike(w.module, w.channel)
        await w.module._check_all_channels()
        assert w.channel.slowmode_delay == 45 and w.channel.edits == []

    async def test_without_a_hold_the_same_burst_raises_it(self):
        w = make_world(delay=0)
        await self.spike(w.module, w.channel)
        await w.module._check_all_channels()
        assert w.channel.slowmode_delay > 0

    async def test_a_value_changed_by_hand_makes_the_hold_stale(self):
        w = make_world(delay=45)
        await service.set_slowmode(w.bot, w.channel, 45, 11, audit_reason="x")
        w.channel.slowmode_delay = 10          # somebody edits it in Discord
        await self.spike(w.module, w.channel)
        await w.module._check_all_channels()
        assert w.module.held == {} and w.bot.db.holds == {}
        assert w.channel.slowmode_delay != 10   # the module took the channel back

    async def test_after_zero_the_module_applies_its_minimum_again(self):
        w = make_world(delay=0)
        w.module.channels_config[900]["min_delay"] = 5
        await service.set_slowmode(w.bot, w.channel, 60, 11, audit_reason="x")
        await service.set_slowmode(w.bot, w.channel, 0, 11, audit_reason="x")
        await w.module._check_all_channels()
        assert w.channel.slowmode_delay == 5

    async def test_the_hold_survives_a_restart(self):
        w = make_world(delay=45)
        await service.set_slowmode(w.bot, w.channel, 45, 11, audit_reason="x")
        fresh = AdaptiveSlowmodeModule(w.bot, 5)
        await fresh.load_config({"channels": {"900": {"min_delay": 0, "max_delay": 120, "sensitivity": "medium"}}})
        assert fresh.held == {900: 45}

    async def test_a_database_failure_while_loading_keeps_the_module_working(self):
        w = make_world()

        async def boom(guild_id):
            raise RuntimeError("db down")

        w.bot.db.list_slowmode_holds = boom
        fresh = AdaptiveSlowmodeModule(w.bot, 5)
        assert await fresh.load_config({"channels": {"900": {"min_delay": 0, "max_delay": 120}}})


# ── card ─────────────────────────────────────────────────────────────────────


def text_of(view) -> str:
    out = []

    def walk(item):
        if getattr(item, "content", None):
            out.append(item.content)
        for child in getattr(item, "children", []) or []:
            walk(child)

    for item in view.children:
        walk(item)
    return "\n".join(out)


class TestCard:
    @pytest.mark.parametrize("locale", LOCALES)
    def test_every_state_renders_in_every_locale(self, locale):
        for outcome in (
            SlowmodeOutcome(900, 5400, 0), SlowmodeOutcome(900, 30, 30), SlowmodeOutcome(900, 0, 30),
            SlowmodeOutcome(900, 0, 0), SlowmodeOutcome(900, 60, 0, service.ADAPTIVE_PAUSED),
            SlowmodeOutcome(900, 0, 60, service.ADAPTIVE_RESUMED),
        ):
            text = text_of(build_slowmode_card(outcome, locale=locale))
            assert "<#900>" in text and "{" not in text, (locale, outcome)

    def test_the_value_and_the_previous_one_are_shown(self):
        text = text_of(build_slowmode_card(SlowmodeOutcome(900, 5400, 30), locale="en-US"))
        assert "`1h 30m`" in text and "`30s`" in text

    def test_the_adaptive_note_only_appears_when_relevant(self):
        plain = text_of(build_slowmode_card(SlowmodeOutcome(900, 30, 0), locale="en-US"))
        paused = text_of(build_slowmode_card(SlowmodeOutcome(900, 30, 0, service.ADAPTIVE_PAUSED), locale="en-US"))
        assert "Adaptive" not in plain and "paused" in paused

    def test_moddy_blue(self):
        view = build_slowmode_card(SlowmodeOutcome(900, 30, 0), locale="en-US")
        assert view.children[0].accent_colour.value == 0x5865F2


# ── the command ──────────────────────────────────────────────────────────────


class FakeInteraction:
    def __init__(self, channel, *, manage_channels=True):
        self.channel = channel
        self.channel_id = channel.id
        self.guild = channel.guild
        self.guild_id = 5
        self.user = types.SimpleNamespace(id=11, name="mod")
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
def cog(monkeypatch):
    async def fake_locale(bot, guild):
        return "fr"

    monkeypatch.setattr(cog_module, "guild_locale", fake_locale)
    w = make_world()
    c = ChannelModeration(bot=w.bot)
    c.world = w
    return c


class TestCommand:
    async def test_it_sets_the_slowmode_and_answers_privately(self, cog):
        w = cog.world
        interaction = FakeInteraction(w.channel)
        await cog.slowmode.callback(cog, interaction, "5m", None)
        assert w.channel.slowmode_delay == 300
        assert interaction.deferred == [{"ephemeral": True, "thinking": True}]
        assert interaction.sent[0]["ephemeral"] is True
        assert "`5m`" in text_of(interaction.sent[0]["view"])
        assert w.channel.edits[0]["reason"] == "/slowmode par mod (11) : 5m"
        assert w.module.held == {900: 300}

    async def test_zero_removes_it(self, cog):
        w = cog.world
        w.channel.slowmode_delay = 60
        await cog.slowmode.callback(cog, FakeInteraction(w.channel), "0", None)
        assert w.channel.slowmode_delay == 0

    async def test_more_than_six_hours_is_refused_and_nothing_changes(self, cog):
        w = cog.world
        interaction = FakeInteraction(w.channel)
        with pytest.raises(ModdyError) as caught:
            await cog.slowmode.callback(cog, interaction, "7h", None)
        assert "6 hours" in caught.value.description
        assert w.channel.edits == [] and interaction.deferred == []

    async def test_garbage_is_an_expected_error(self, cog):
        with pytest.raises(ModdyError) as caught:
            await cog.slowmode.callback(cog, FakeInteraction(cog.world.channel), "soon", None)
        assert "soon" in caught.value.description

    async def test_the_member_needs_manage_channels(self, cog):
        with pytest.raises(MissingPermissions):
            await cog.slowmode.callback(cog, FakeInteraction(cog.world.channel, manage_channels=False), "5m", None)
        assert cog.world.channel.edits == []

    async def test_moddy_needs_manage_channels_in_the_channel(self, cog):
        w = cog.world
        w.channel._perms = discord.Permissions(view_channel=True)
        with pytest.raises(BotMissingPermissions) as caught:
            await cog.slowmode.callback(cog, FakeInteraction(w.channel), "5m", None)
        assert caught.value.permissions == ["manage_channels"]

    async def test_a_channel_hidden_from_moddy_reports_view_channel(self, cog):
        w = cog.world
        w.channel._perms = discord.Permissions()
        with pytest.raises(BotMissingPermissions) as caught:
            await cog.slowmode.callback(cog, FakeInteraction(w.channel), "5m", None)
        assert "view_channel" in caught.value.permissions

    async def test_a_forum_or_category_is_refused(self, cog):
        interaction = FakeInteraction(types.SimpleNamespace(id=5, guild=cog.world.guild))
        with pytest.raises(ModdyError):
            await cog.slowmode.callback(cog, interaction, "5m", None)

    async def test_a_discord_refusal_is_reported_and_leaves_the_module_running(self, cog):
        w = cog.world
        w.channel.refuse = True
        with pytest.raises(BotMissingPermissions):
            await cog.slowmode.callback(cog, FakeInteraction(w.channel), "5m", None)
        assert w.module.held == {}


# ── i18n ─────────────────────────────────────────────────────────────────────


def flatten(node, prefix=""):
    out = {}
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        out.update(flatten(value, path) if isinstance(value, dict) else {path: value})
    return out


class TestI18n:
    def test_every_locale_has_the_same_keys_and_placeholders(self):
        import re

        def load(locale):
            data = json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
            return flatten(data["commands"]["slowmode"])

        reference = load("en-US")
        for locale in LOCALES:
            other = load(locale)
            assert other.keys() == reference.keys(), locale
            for key, text in reference.items():
                assert sorted(re.findall(r"{(\w+)}", text)) == sorted(re.findall(r"{(\w+)}", other[key])), (locale, key)

    def test_the_command_exists_in_all_32_locales(self):
        files = sorted((ROOT / "locales" / "commands").glob("*.json"))
        assert len(files) == 32
        for path in files:
            entry = json.loads(path.read_text(encoding="utf-8"))["commands"]["slowmode"]
            assert entry["name"] and entry["description"], path.name
            assert set(entry["parameters"]) == {"duration", "channel"}, path.name
