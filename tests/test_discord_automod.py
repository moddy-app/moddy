"""Discord AutoMod module: rule contents, the sync with Discord (never touching
rules Moddy did not create), the escalation, the /config screens and i18n."""

from __future__ import annotations

import asyncio
import copy
import json
import re
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from modules.configs import discord_automod_config as screens
from modules.discord_automod import DiscordAutomodModule
from core.nativeautomod import filters
from core.nativeautomod import rules as core
from services import discord_automod_service as service
from services.discord_automod_service import DiscordAutomodService
from tests.actions.config_fakes import (ADMIN, BOT, GENERAL, GUILD, ROLE_LOW, ctx_for, make_bot,
                                        perms, run_confirmed)

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


def config(**protections):
    return core.normalize_config({"protections": protections})


# --------------------------------------------------------------------------- #
# Rule contents (pure)
# --------------------------------------------------------------------------- #

def test_nothing_is_created_until_switched_on():
    empty = core.normalize_config(None)
    assert all(core.build_spec(pid, empty) is None for pid in core.PROTECTIONS)


def test_an_empty_word_list_creates_no_rule():
    assert core.build_spec("words", config(words={"enabled": True})) is None


def test_words_are_cleaned_and_partial_adds_wildcards():
    cfg = config(words={"enabled": True, "words": "  *Bad*,bad\nTwo  Words ;", "partial": True})
    assert cfg["protections"]["words"]["words"] == ["bad", "two words"]
    assert core.build_spec("words", cfg)["keyword_filter"] == ["*bad*", "*two words*"]


@pytest.mark.parametrize("text", ["merde", "MERDE", "m3rde", "m-e-r-d-e", "meeerde", "m.3.r.d.é"])
def test_anti_bypass_reads_disguised_words(text):
    (pattern,) = core.bypass_patterns(["merde"], partial=False)
    assert re.search(pattern, text)


def test_anti_bypass_keeps_word_boundaries():
    (pattern,) = core.bypass_patterns(["con"], partial=False)
    assert re.search(pattern, "c0n !")
    assert not re.search(pattern, "concours")


def test_anti_bypass_stays_within_discord_limits():
    words = [f"word{i}abcdef" for i in range(400)]
    patterns = core.bypass_patterns(words, partial=False)
    assert len(patterns) == core.MAX_REGEX_PATTERNS
    assert all(len(p) <= core.MAX_REGEX_LENGTH for p in patterns)
    assert core.bypass_pattern("ab") == ""          # too short to be safe


def test_allowed_domains_and_invites():
    cfg = config(links={"enabled": True, "allowed": "https://www.YouTube.com/watch?v=1\nnope"},
                 invites={"enabled": True, "allowed": ["https://discord.gg/Moddy"]})
    links = core.build_spec("links", cfg)
    assert cfg["protections"]["links"]["allowed"] == ["youtube.com"]
    assert "https://www.youtube.com/*" in links["allow_list"]
    assert core.build_spec("invites", cfg)["allow_list"] == [
        "*discord.gg/moddy", "*.com/invite/moddy"]


def test_discord_own_cdn_is_not_a_scam():
    assert "discordapp.net" not in core.SCAM_DOMAINS


def test_one_escalation_step_per_count_sorted_and_bounded():
    steps = core.normalize_steps([
        {"count": 5, "action": "ban"}, {"count": 2, "action": "warn"},
        {"count": 2, "action": "mute", "duration_seconds": 10**9},
        {"count": 0, "action": "warn"}, {"count": 3, "action": "nuke"}])
    assert [(s["count"], s["action"]) for s in steps] == [(2, "mute"), (5, "ban")]
    assert steps[0]["duration_seconds"] == core.TIMEOUT_MAX_SECONDS
    assert steps[1]["duration_seconds"] == 0       # permanent


# --------------------------------------------------------------------------- #
# Sync with Discord
# --------------------------------------------------------------------------- #

class FakeRule:
    def __init__(self, guild, rule_id, creator_id, **data):
        self.guild, self.id, self.creator_id = guild, rule_id, creator_id
        self.edits = []
        self._apply(data)

    def _apply(self, data):
        self.name = data.get("name", getattr(self, "name", "rule"))
        self.trigger = data.get("trigger", getattr(self, "trigger", None))
        self.actions = data.get("actions", getattr(self, "actions", []))
        self.enabled = data.get("enabled", getattr(self, "enabled", True))
        if "exempt_roles" in data or not hasattr(self, "exempt_role_ids"):
            self.exempt_role_ids = {o.id for o in data.get("exempt_roles", [])}
        if "exempt_channels" in data or not hasattr(self, "exempt_channel_ids"):
            self.exempt_channel_ids = {o.id for o in data.get("exempt_channels", [])}

    async def edit(self, **data):
        self.edits.append(data)
        self._apply(data)

    async def delete(self, **kwargs):
        self.guild.rules.remove(self)


class AutomodDiscord:
    """The AutoMod half of a guild."""

    def __init__(self, guild):
        self.guild = guild
        self.rules = []
        self.next_id = 1000
        self.refuse = None
        guild.rules = self.rules
        guild.fetch_automod_rules = self.fetch
        guild.create_automod_rule = self.create

    async def fetch(self):
        return list(self.rules)

    async def create(self, **data):
        if self.refuse:
            raise self.refuse
        self.next_id += 1
        rule = FakeRule(self.guild, self.next_id, BOT, **data)
        self.rules.append(rule)
        return rule

    def foreign(self, kind="keyword", creator_id=ADMIN):
        self.next_id += 1
        rule = FakeRule(self.guild, self.next_id, creator_id, name="Theirs",
                        trigger=discord.AutoModTrigger(
                            type=discord.AutoModRuleTriggerType[kind], keyword_filter=["x"]))
        self.rules.append(rule)
        return rule


class DB:
    def __init__(self):
        self.data = {"settings": {"language": "en-US"}}

    async def get_guild(self, guild_id):
        return {"data": copy.deepcopy(self.data)}

    async def update_guild_data(self, guild_id, path, value):
        node = self.data
        *parents, leaf = path.split(".")
        for key in parents:
            node = node.setdefault(key, {})
        node[leaf] = value


def setup():
    bot = make_bot()
    bot.db = DB()
    discord_side = AutomodDiscord(bot.guild)
    return bot, bot.guild, discord_side, DiscordAutomodService(bot)


def forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")


async def test_creates_records_and_leaves_an_unchanged_rule_alone():
    bot, guild, side, svc = setup()
    cfg = config(invites={"enabled": True}, spam={"enabled": True})
    assert (await svc.reconcile(guild, cfg))["invites"] == service.ACTIVE
    assert len(side.rules) == 2 and set(await svc.owned(GUILD)) == {"invites", "spam"}
    await svc.reconcile(guild, cfg)
    assert len(side.rules) == 2 and all(not r.edits for r in side.rules)


async def test_a_changed_setting_edits_the_same_rule():
    bot, guild, side, svc = setup()
    await svc.reconcile(guild, config(mentions={"enabled": True, "limit": 5}))
    (rule,) = side.rules
    await svc.reconcile(guild, config(mentions={"enabled": True, "limit": 9,
                                                "message": "Too many"}))
    assert side.rules == [rule] and rule.trigger.mention_limit == 9
    assert [(a.type.name, a.custom_message) for a in rule.actions] == [
        ("block_message", "Too many")]


async def test_rules_of_others_are_never_edited_or_deleted():
    bot, guild, side, svc = setup()
    theirs = [side.foreign("keyword"), side.foreign("spam")]
    await svc.reconcile(guild, config(invites={"enabled": True}, spam={"enabled": True}))
    await svc.reconcile(guild, config())
    await svc.remove_all(guild)
    assert side.rules == theirs and all(not r.edits for r in theirs)


async def test_a_recorded_rule_that_is_not_moddys_is_left_alone():
    bot, guild, side, svc = setup()
    theirs = side.foreign()
    await bot.db.update_guild_data(GUILD, "discord_automod.rules", {"invites": theirs.id})
    await svc.reconcile(guild, config())
    assert side.rules == [theirs]


async def test_no_free_slot_is_reported_not_forced():
    bot, guild, side, svc = setup()
    side.foreign("spam")
    cfg = config(spam={"enabled": True})
    assert (await svc.reconcile(guild, cfg))["spam"] == service.LIMIT
    assert (await svc.status(guild, cfg))["spam"] == service.LIMIT
    assert len(side.rules) == 1


async def test_keyword_rules_share_six_slots():
    bot, guild, side, svc = setup()
    for _ in range(5):
        side.foreign("keyword")
    result = await svc.reconcile(guild, config(invites={"enabled": True},
                                               links={"enabled": True}))
    assert [result["invites"], result["links"]] == [service.ACTIVE, service.LIMIT]


async def test_switching_off_deletes_and_pausing_disables():
    bot, guild, side, svc = setup()
    cfg = config(invites={"enabled": True})
    await svc.reconcile(guild, cfg)
    assert (await svc.reconcile(guild, cfg, paused=True))["invites"] == service.PAUSED
    assert side.rules[0].enabled is False
    await svc.reconcile(guild, cfg)
    assert side.rules[0].enabled is True
    await svc.reconcile(guild, config())
    assert side.rules == [] and await svc.owned(GUILD) == {}


async def test_a_refusal_is_never_reported_as_active():
    bot, guild, side, svc = setup()
    side.refuse = forbidden()
    cfg = config(invites={"enabled": True})
    assert (await svc.reconcile(guild, cfg))["invites"] == service.FORBIDDEN
    assert (await svc.status(guild, cfg))["invites"] == service.FORBIDDEN


async def test_unreadable_rules_write_nothing():
    bot, guild, side, svc = setup()
    guild.fetch_automod_rules = AsyncMock(side_effect=forbidden())
    result = await svc.reconcile(guild, config(invites={"enabled": True}))
    assert set(result.values()) == {service.FORBIDDEN} and side.rules == []


async def test_names_and_block_messages_follow_the_server_language():
    bot, guild, side, svc = setup()
    bot.db.data["settings"]["language"] = "fr"
    from utils.guild_language import invalidate_guild_language
    invalidate_guild_language(GUILD)
    await svc.reconcile(guild, config(invites={"enabled": True}))
    invalidate_guild_language(GUILD)
    assert side.rules[0].name == "Moddy · Invitations"
    assert "invitations" in side.rules[0].actions[0].custom_message.lower()


# --------------------------------------------------------------------------- #
# Escalation
# --------------------------------------------------------------------------- #

def escalation(*steps, window=60):
    return core.normalize_config({"protections": {"invites": {"enabled": True}},
                                  "escalation": {"window_minutes": window, "steps": list(steps)}})


def execution(guild, rule_id, *, kind="block_message", position=1, user_id=55):
    member = SimpleNamespace(id=user_id, bot=False, top_role=position)
    guild.me.top_role = 50
    return SimpleNamespace(
        guild=guild, guild_id=GUILD, user_id=user_id, rule_id=rule_id, member=member,
        action=SimpleNamespace(type=discord.AutoModRuleActionType[kind]))


@pytest.fixture
def sanctions(monkeypatch):
    from services import sanction_service

    applied = AsyncMock(return_value=SimpleNamespace(discord_ok=True))
    monkeypatch.setattr(sanction_service, "apply_sanction", applied)
    return applied


async def ready(cfg):
    bot, guild, side, svc = setup()
    await svc.reconcile(guild, cfg)
    return bot, guild, side.rules[0], svc


async def test_the_step_applies_on_its_count_then_the_count_restarts(sanctions):
    cfg = escalation({"count": 2, "action": "mute", "duration_seconds": 600})
    bot, guild, rule, svc = await ready(cfg)
    for _ in range(4):
        await svc.handle_execution(execution(guild, rule.id), cfg)
    assert sanctions.await_count == 2
    call = sanctions.await_args
    assert call.args[4] == "mute" and call.kwargs["duration"] == timedelta(seconds=600)
    assert "2" in call.kwargs["reason"]


async def test_other_rules_and_other_actions_do_not_count(sanctions):
    cfg = escalation({"count": 1, "action": "warn"})
    bot, guild, rule, svc = await ready(cfg)
    await svc.handle_execution(execution(guild, 424242), cfg)
    await svc.handle_execution(execution(guild, rule.id, kind="send_alert_message"), cfg)
    sanctions.assert_not_awaited()


async def test_a_member_above_moddy_is_not_sanctioned(sanctions):
    cfg = escalation({"count": 1, "action": "ban"})
    bot, guild, rule, svc = await ready(cfg)
    await svc.handle_execution(execution(guild, rule.id, position=60), cfg)
    sanctions.assert_not_awaited()


def test_old_blocks_leave_the_window():
    svc = DiscordAutomodService(SimpleNamespace())
    assert svc.record_block(1, 2, 10, now=0) == 1
    assert svc.record_block(1, 2, 10, now=300) == 2
    assert svc.record_block(1, 2, 10, now=1000) == 1


# --------------------------------------------------------------------------- #
# Module and actions
# --------------------------------------------------------------------------- #

async def test_a_configure_action_writes_the_rules_into_discord():
    bot = make_bot()
    side = AutomodDiscord(bot.guild)
    bot.guild.me.guild_permissions = perms("manage_guild", "moderate_members")
    original = bot.db.update_guild_data
    stored = {}

    async def update(guild_id, path, value):
        if path.startswith("discord_automod."):
            stored[path] = value
        else:
            await original(guild_id, path, value)

    bot.db.update_guild_data = update
    result = await run_confirmed("discord_automod.configure", ctx_for(bot), {
        "protections": {"invites": {"enabled": True}}})
    assert result.ok, result.reason
    assert [r.name for r in side.rules] == ["Moddy · Invites"]
    assert stored["discord_automod.rules"] == {"invites": side.rules[0].id}


async def test_escalation_needs_the_matching_permission():
    bot = make_bot()
    bot.guild.me.guild_permissions = perms("manage_guild", "moderate_members")
    bot.guild.get_channel = bot.guild.channel_map.get
    module = DiscordAutomodModule(bot, GUILD)
    ok, _ = await module.validate_config(escalation({"count": 3, "action": "mute"}))
    assert ok
    ok, error = await module.validate_config(escalation({"count": 3, "action": "ban"}))
    assert not ok and "ban members" in error.lower()


async def test_the_module_runs_only_with_a_protection_on():
    module = DiscordAutomodModule(SimpleNamespace(), GUILD)
    await module.load_config({})
    assert module.enabled is False
    await module.load_config({"protections": {"spam": {"enabled": True}}})
    assert module.enabled is True


async def test_a_server_language_change_rewrites_the_rules():
    bot = make_bot({"discord_automod": {"protections": {"invites": {"enabled": True}}}})
    side = AutomodDiscord(bot.guild)
    owned = {}
    original = bot.db.update_guild_data

    async def update(guild_id, path, value):
        if path.startswith("discord_automod."):
            owned.update(value)
        else:
            await original(guild_id, path, value)

    bot.db.update_guild_data = update
    recaps = await bot.module_manager.apply_language_change(GUILD)
    assert recaps["discord_automod"]["ok"], recaps
    assert [r.id for r in side.rules] == list(owned.values()) and len(side.rules) == 1


# --------------------------------------------------------------------------- #
# Screens and i18n
# --------------------------------------------------------------------------- #

FULL = {"alert_channel_id": GENERAL, "exempt_role_ids": [ROLE_LOW],
        "protections": {pid: {"enabled": True, "words": ["badword"], "allowed": ["ok.com"]}
                        for pid in core.PROTECTIONS},
        "escalation": {"steps": [{"count": 3, "action": "mute"}, {"count": 5, "action": "ban"}]},
        "filters": {rule: {"enabled": True, "action": "mute"} for rule in filters.FILTERS}}


def all_screens(locale):
    statuses = {pid: service.ACTIVE for pid in core.PROTECTIONS}
    statuses.update(words=service.LIMIT, links=service.REJECTED)
    bot = SimpleNamespace(get_channel=lambda cid: None)
    yield screens.DiscordAutomodConfigView(bot, GUILD, ADMIN, locale, FULL, statuses, "active")
    for pid in core.PROTECTIONS:
        yield screens.ProtectionView(bot, GUILD, locale, pid, FULL, statuses[pid])
    yield screens.ExemptionsView(bot, None, locale, FULL)
    for rule in (*core.PROTECTIONS, *filters.FILTERS):
        yield screens.ExemptionsView(bot, None, locale, FULL, rule)
    yield screens.FiltersView(bot, None, locale, FULL, "active")
    for rule in filters.FILTERS:
        yield screens.FilterView(bot, None, locale, rule, FULL, "active")
    yield screens.EscalationView(bot, locale, FULL)
    yield screens.EscalationView(bot, locale, {})


def texts(view):
    for item in view.walk_children():
        if isinstance(item, discord.ui.TextDisplay):
            yield item.content


def modals(locale):
    for pid in core.PROTECTIONS:
        protection = core.normalize_config(FULL)["protections"][pid]
        if pid not in ("scams", "spam"):
            yield screens.ProtectionModal(pid, locale, protection)
        if pid in core.MESSAGE_PROTECTIONS:
            yield screens.BlockMessageModal(pid, locale, protection)
    yield screens.StepModal(locale)
    for rule in filters.FILTERS:
        if filters.THRESHOLDS[rule]:
            settings = core.normalize_config(FULL)["filters"][rule]
            yield screens.FilterModal(rule, locale, settings)


@pytest.mark.parametrize("locale", LOCALES)
async def test_every_screen_and_modal_is_translated(locale):
    for view in all_screens(locale):
        content = "\n".join(texts(view))
        dumped = json.dumps(view.to_components(), ensure_ascii=False)
        assert "[modules." not in content + dumped, content
        assert view.total_children_count <= 40
    for modal in modals(locale):
        payload = modal.to_dict()
        assert "[modules." not in json.dumps(payload), payload
        assert len(payload["components"]) <= 5


async def test_custom_ids_are_unique_across_the_module():
    seen = []
    for view in [screens.DiscordAutomodConfigView(), screens.ExemptionsView(),
                 screens.EscalationView(), screens.FiltersView(),
                 *[screens.ProtectionView(pid=pid) for pid in core.PROTECTIONS],
                 *[screens.FilterView(rule=rule) for rule in filters.FILTERS],
                 *[screens.ExemptionsView(rule=rule)
                   for rule in (*core.PROTECTIONS, *filters.FILTERS)]]:
        seen += [i.custom_id for i in view.walk_children()
                 if str(getattr(i, "custom_id", "") or "").startswith("moddy:discord_automod")]
    assert len(seen) == len(set(seen)) and len(seen) > 30


async def test_a_long_word_list_is_not_lost_by_the_modal():
    words = [f"word-number-{i:04d}" for i in range(600)]
    protection = core.normalize_protection("words", {"words": words})
    modal = screens.ProtectionModal("words", "fr", protection)
    assert not modal.words.default
    modal.words._value = ""
    modal.allowed._value = ""
    modal.options._values = []
    assert modal.values()["words"] == words


async def test_the_step_modal_reads_durations():
    modal = screens.StepModal("fr")
    modal.count._value, modal.duration._value = "3", "1j2h"
    modal.action._values = ["mute"]
    assert modal.step() == {"count": 3, "action": "mute", "duration_seconds": 93600}
    modal.duration._value = "soon"
    assert modal.step() is None
