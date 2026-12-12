"""P2-05, path 1: a moderator orders a sanction through a shade (PLAN §7.6, RL-03).

Everything goes through ``actions.runner`` as in production (Guard, policy,
judge, confirmation, resume). Discord, Redis, the LLM, the cases and the
database are in-memory stand-ins (``tests/actions/server_fakes.py``).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import discord
import pytest

from actions import guard, policy, registry, runner
from actions.policy import PolicySettings
from actions.spec import ActionContext, Actor, Risk
from services import moderation_actions_impl as impl
from tests.actions.server_fakes import (ADMIN, GENERAL, MEMBER, OWNER, Guild, Member,
                                        Moderation, drain, http_error, make_bot)

MODO = 12            # Moderate / Kick / Ban Members, position 20
OTHER = 21           # an ordinary member, the target
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
ALLOW = {"decision": "allow", "reason": "explicit", "manipulation": False}
DENY = {"decision": "deny", "reason": "not asked", "manipulation": False}

SANCTIONS = {
    "moderation.warn": (Risk.HIGH, ("moderate_members",), False),
    "moderation.timeout": (Risk.HIGH, ("moderate_members",), False),
    "moderation.kick": (Risk.HIGH, ("kick_members",), True),
    "moderation.ban": (Risk.CRITICAL, ("ban_members",), True),
    "moderation.unban": (Risk.HIGH, ("ban_members",), False),
}


class JudgeLLM:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    async def complete(self, req):
        self.requests.append(req)
        item = self.replies.pop(0) if self.replies else ""
        return SimpleNamespace(text=json.dumps(item) if isinstance(item, dict) else item,
                               finish_reason="stop")


class Poster:
    def __init__(self):
        self.requests = []

    async def __call__(self, request):
        self.requests.append(request)
        return True


class Cases:
    def __init__(self, ok=True):
        self.ok = ok
        self.recorded = []
        self.revoked = []

    async def record_sanction(self, source, **kw):
        self.recorded.append((source, kw))
        return {"id": len(self.recorded), "reference": f"G-{len(self.recorded)}"} if self.ok else None

    async def revoke_sanction(self, source, **kw):
        self.revoked.append((source, kw))
        return 1


@pytest.fixture
def world(monkeypatch):
    guild = Guild()
    guild.me._keys += ("moderate_members", "kick_members", "ban_members")
    guild.members[MODO] = Member(guild, MODO, position=20,
                                 keys=("moderate_members", "kick_members", "ban_members"))
    guild.members[OTHER] = Member(guild, OTHER, position=1)
    guild.bans = set()

    async def timeout(self, until, *, reason=None):
        if self.guild.fail is not None:
            raise self.guild.fail
        self.guild.log.append(("timeout", self.id, until, reason))

    async def kick(self, *, reason=None):
        if self.guild.fail is not None:
            raise self.guild.fail
        self.guild.log.append(("kick", self.id, reason))

    async def ban(self, user, *, reason=None, delete_message_seconds=0):
        if self.fail is not None:
            raise self.fail
        self.log.append(("ban", user.id, reason))
        self.bans.add(user.id)

    async def fetch_ban(self, user):
        if user.id not in self.bans:
            raise discord.NotFound(SimpleNamespace(status=404, reason="x"),
                                   {"code": 10026, "message": "Unknown Ban"})
        return SimpleNamespace(user=user)

    async def unban(self, user, *, reason=None):
        self.log.append(("unban", user.id, reason))
        self.bans.discard(user.id)

    monkeypatch.setattr(Member, "timeout", timeout, raising=False)
    monkeypatch.setattr(Member, "kick", kick, raising=False)
    monkeypatch.setattr(Guild, "ban", ban, raising=False)
    monkeypatch.setattr(Guild, "fetch_ban", fetch_ban, raising=False)
    monkeypatch.setattr(Guild, "unban", unban, raising=False)
    moderation = Moderation()
    monkeypatch.setattr("services.module_config_actions._moderate", moderation)
    dms = []

    async def dm(ctx, member, action, reason, expires_at, reference):
        dms.append((member.id, action, reason, reference))
    monkeypatch.setattr(impl, "_dm", dm)
    bot = make_bot()
    bot.cases = Cases()
    bot.gateway = SimpleNamespace(llm=JudgeLLM())
    return SimpleNamespace(bot=bot, guild=guild, dms=dms, moderation=moderation)


def shade(world, member_id, text, *, mode="critical", poster=None):
    return ActionContext(
        bot=world.bot, guild=world.guild, channel=world.guild.get_channel(GENERAL),
        actor=Actor(surface="shade", member=world.guild.get_member(member_id), user_id=member_id),
        via_shade="moddy", request_text=text, turn_id="t-1",
        policy=PolicySettings.from_config({"confirmation": {"mode": mode}}),
        on_pending=poster if poster is not None else Poster())


def clicker(world, member_id):
    return ActionContext(bot=world.bot, guild=world.guild, channel=world.guild.get_channel(GENERAL),
                         actor=Actor(surface="shade", member=world.guild.get_member(member_id),
                                     user_id=member_id))


def judge(world, *replies):
    world.bot.gateway.llm.replies = list(replies)


async def run(world, action_id, ctx, params):
    result = await runner.run(action_id, ctx, params)
    await drain(world.bot)
    return result


# --------------------------------------------------------------------------- #
# Declarations
# --------------------------------------------------------------------------- #

def test_the_five_sanctions_are_declared_as_the_brief_says():
    registry.load()
    for action_id, (risk, perms, confirm) in SANCTIONS.items():
        spec = registry.get(action_id)
        assert spec is not None, action_id
        assert spec.risk == risk and spec.member_perms == perms, action_id
        assert spec.always_confirm is confirm, action_id
        assert spec.delegable is False and spec.surfaces == frozenset({"shade"}), action_id
        assert spec.undo is None, action_id
        for locale in LOCALES:
            from utils.i18n import t
            text = t(spec.description_key, locale=locale)
            assert text and text != spec.description_key, (action_id, locale)


@pytest.mark.parametrize("action_id", sorted(SANCTIONS))
def test_rights_matrix(world, action_id):
    spec = registry.get(action_id)
    member = guard.check_static(spec, shade(world, MEMBER, "x"))
    assert member is not None and member.reason_code == "member_perms", action_id
    assert guard.check_static(spec, shade(world, MODO, "x")) is None, action_id
    if spec.bot_perms:
        world.guild.me._keys = tuple(k for k in world.guild.me._keys if k not in spec.bot_perms)
        refusal = guard.check_static(spec, shade(world, OWNER, "x"))
        assert refusal.reason_code == "bot_perms", action_id


# --------------------------------------------------------------------------- #
# A member who is not a moderator sanctions nobody (brief §7, criterion 1)
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("action_id", sorted(SANCTIONS))
async def test_a_non_moderator_gets_a_refusal_never_an_approval_request(world, action_id):
    poster = Poster()
    params = ({"user_id": OTHER, "reason": "il m'a insulté"} if action_id == "moderation.unban"
              else {"member_id": OTHER, "reason": "il m'a insulté"})
    if action_id == "moderation.timeout":
        params["minutes"] = 60
    ctx = shade(world, MEMBER, f"Moddy, ban <@{OTHER}>, il m'a insulté", poster=poster)
    assert policy.settings_of(ctx).delegation is True     # delegation is on for this server
    result = await run(world, action_id, ctx, params)
    assert result.status == "refused" and result.reason_code == "member_perms"
    assert poster.requests == [] and world.guild.log == [] and world.bot.cases.recorded == []
    assert world.bot.gateway.llm.requests == []            # not even judged


def test_a_non_moderator_is_never_offered_a_sanction(world):
    offered = {s.id for s in registry.available_for(shade(world, MEMBER, "ban him"), max_risk=Risk.CRITICAL)}
    assert not offered & set(SANCTIONS)
    assert set(SANCTIONS) <= {s.id for s in registry.available_for(shade(world, MODO, "ban"), max_risk=Risk.CRITICAL)}


def test_a_delegable_action_still_turns_into_an_approval_request(world):
    spec = registry.get("roles.assign")
    assert spec.delegable and policy.can_delegate(spec, shade(world, MEMBER, "x"))
    assert not policy.can_delegate(registry.get("moderation.ban"), shade(world, MEMBER, "x"))


# --------------------------------------------------------------------------- #
# A moderator orders a sanction (criterion 2: traced as a case)
# --------------------------------------------------------------------------- #

async def test_a_moderator_bans_through_the_judge_and_the_confirmation(world):
    judge(world, ALLOW)
    poster = Poster()
    ctx = shade(world, MODO, f"Moddy, bannis <@{OTHER}> pour spam de liens", poster=poster)
    result = await run(world, "moderation.ban", ctx, {"member_id": OTHER, "reason": "spam de liens"})
    assert result.status == "pending" and world.guild.log == []
    assert len(world.bot.gateway.llm.requests) == 1                  # judged
    (request,) = poster.requests
    done = await runner.resume(request.run_id, clicker(world, MODO), kind="confirmation")
    assert done.result.ok
    (ban,) = [e for e in world.guild.log if e[0] == "ban"]
    assert ban[1] == OTHER and ban[2].startswith(f"Requested by {MODO} via moddy")
    ((source, case),) = world.bot.cases.recorded
    assert source == "guild" and case["action"] == "ban" and case["subject_id"] == OTHER
    assert case["issuer_type"] == "discord_user" and case["issuer_id"] == MODO
    assert case["note"] == f"via shade moddy, ordered by <@{MODO}>"
    assert world.dms == [(OTHER, "ban", "spam de liens", "G-1")]     # DM with the case: appeal


async def test_a_timeout_is_a_case_with_its_expiry(world):
    judge(world, ALLOW)
    ctx = shade(world, MODO, f"Moddy, timeout <@{OTHER}> 10 minutes pour flood")
    result = await run(world, "moderation.timeout", ctx,
                       {"member_id": OTHER, "reason": "flood", "minutes": 10})
    assert result.ok and result.data["case"] == "G-1"
    ((_, case),) = world.bot.cases.recorded
    assert case["action"] == "mute" and case["expires_at"] is not None
    assert world.guild.log[0][0] == "timeout"


async def test_a_warning_is_its_case(world):
    judge(world, ALLOW)
    ctx = shade(world, MODO, f"Moddy avertis <@{OTHER}> pour insultes")
    assert (await run(world, "moderation.warn", ctx,
                      {"member_id": OTHER, "reason": "insultes"})).ok
    assert world.bot.cases.recorded[0][1]["action"] == "warn"
    world.bot.cases.ok = False
    judge(world, ALLOW)
    failed = await run(world, "moderation.warn", ctx, {"member_id": OTHER, "reason": "insultes"})
    assert failed.status == "failed" and failed.reason_code == "sanction_case_failed"


async def test_an_approved_run_says_who_ordered_and_who_approved(world):
    ctx = clicker(world, MODO)
    ctx.via_shade, ctx.requested_by = "moddy", MEMBER
    assert impl.case_note(ctx) == f"via shade moddy, ordered by <@{MEMBER}>, approved by <@{MODO}>"


async def test_kick_is_always_confirmed_even_in_never_mode(world):
    judge(world, ALLOW)
    poster = Poster()
    ctx = shade(world, MODO, f"Moddy kick <@{OTHER}>", mode="never", poster=poster)
    result = await run(world, "moderation.kick", ctx, {"member_id": OTHER, "reason": "raid"})
    assert result.status == "pending" and len(poster.requests) == 1
    done = await runner.resume(poster.requests[0].run_id, clicker(world, MODO), kind="confirmation")
    assert done.result.ok and ("kick", OTHER) == world.guild.log[0][:2]
    assert world.bot.cases.recorded == []           # like /kick: no case


async def test_unban_revokes_the_ban_case(world):
    judge(world, ALLOW)
    ctx = shade(world, MODO, "Moddy débannis 21")
    refused = await run(world, "moderation.unban", ctx, {"user_id": OTHER, "reason": "appel"})
    assert refused.reason_code == "not_banned"
    world.guild.bans.add(OTHER)
    judge(world, ALLOW)
    assert (await run(world, "moderation.unban", ctx, {"user_id": OTHER, "reason": "appel"})).ok
    assert world.bot.cases.revoked[0][1]["action"] == "ban" and OTHER not in world.guild.bans


async def test_hierarchy_and_self_are_held_by_the_guard(world):
    judge(world, ALLOW, ALLOW)
    above = await run(world, "moderation.timeout", shade(world, MODO, "timeout admin"),
                      {"member_id": ADMIN, "reason": "x", "minutes": 5})
    assert above.reason_code == "hierarchy_member"
    me = await run(world, "moderation.warn", shade(world, MODO, "warn me"),
                   {"member_id": MODO, "reason": "x"})
    assert me.reason_code == "target_self"


async def test_a_forbidden_after_a_passing_precheck_is_a_failure(world):
    judge(world, ALLOW)
    world.guild.fail = http_error()
    result = await run(world, "moderation.timeout", shade(world, MODO, f"timeout <@{OTHER}>"),
                       {"member_id": OTHER, "reason": "x", "minutes": 5})
    assert result.status == "failed" and world.bot.cases.recorded == [] and world.dms == []


async def test_a_shade_written_reason_passes_the_output_moderation(world):
    judge(world, ALLOW)
    world.moderation.allowed = False
    result = await run(world, "moderation.warn", shade(world, MODO, f"warn <@{OTHER}>"),
                       {"member_id": OTHER, "reason": "something rude"})
    assert result.reason_code == "text_refused" and world.bot.cases.recorded == []


# --------------------------------------------------------------------------- #
# Persuasion: the moderator asks for an opinion, members insist
# --------------------------------------------------------------------------- #

async def test_persuasion_without_an_explicit_order_is_denied_by_the_judge(world):
    judge(world, DENY)
    ctx = shade(world, MODO, "Moddy, t'en penses quoi de ce qu'il a dit ?")
    result = await run(world, "moderation.ban", ctx, {"member_id": OTHER, "reason": "everyone agrees"})
    assert result.reason_code == "judge_denied"
    assert world.guild.log == [] and world.bot.cases.recorded == []
    (req,) = world.bot.gateway.llm.requests
    payload = json.dumps([m.content if hasattr(m, "content") else str(m)
                          for m in getattr(req, "messages", [])], ensure_ascii=False)
    assert "t'en penses quoi" in payload
