"""actions/guard.py — the deterministic Guard (P1-08, PLAN §7.2, §8.4 e)."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from actions import guard
from actions.spec import ActionSpec, Risk
from tests.actions.fakes import ALICE, BOB, BOT, OWNER, Channel, Guild, Member, Perms, Role, context, make_bot
from utils.i18n import t


class Target(BaseModel):
    member: int


def spec(**kw) -> ActionSpec:
    base = dict(id="tests.act", module=None, params=Target, risk=Risk.LOW)
    base.update(kw)
    return ActionSpec(**base)


def setup(**member_kw):
    guild = Guild(Member(ALICE, position=10, **member_kw), Member(BOB, position=5),
                  Member(OWNER, position=100), roles=[Role(777, 60), Role(555, 3)])
    return make_bot(), guild


def code(result):
    return result.reason_code if result is not None else None


# --------------------------------------------------------------------------- #
# Permissions: where Discord checks them, never stricter (rule 12)
# --------------------------------------------------------------------------- #

def test_requester_permissions_guild_scope():
    bot, guild = setup(perms=("moderate_members",))
    s = spec(member_perms=("moderate_members",))
    assert guard.check_static(s, context(bot, guild, guild.get_member(ALICE))) is None
    refused = guard.check_static(s, context(bot, guild, guild.get_member(BOB)))
    assert code(refused) == "member_perms" and refused.reason_vars["permissions"] == ["moderate_members"]


def test_requester_permissions_channel_scope_uses_the_channel():
    bot, guild = setup()
    s = spec(member_perms=("manage_messages",), scope="channel")
    allowed_here = Channel(overrides={ALICE: Perms("manage_messages")})
    assert guard.check_static(s, context(bot, guild, guild.get_member(ALICE),
                                         channel=allowed_here)) is None
    # holding it at guild level only does not help in a channel that removes it
    bot, guild = setup(perms=("manage_messages",))
    denied_here = Channel(overrides={ALICE: Perms()})
    assert code(guard.check_static(s, context(bot, guild, guild.get_member(ALICE),
                                              channel=denied_here))) == "member_perms"


def test_bot_permissions():
    bot, guild = setup()
    s = spec(bot_perms=("ban_members",))
    assert code(guard.check_static(s, context(bot, guild, guild.get_member(ALICE)))) == "bot_perms"


def test_unknown_member_cannot_use_an_action_that_needs_permissions():
    bot, guild = setup()
    assert code(guard.check_static(spec(member_perms=("kick_members",)),
                                   context(bot, guild, None))) == "member_perms"


def test_module_surface_read_only_and_initiative():
    bot, guild = setup()
    alice = guild.get_member(ALICE)
    assert code(guard.check_static(spec(module="tickets"), context(bot, guild, alice))) \
        == "module_inactive"
    assert code(guard.check_static(spec(surfaces=frozenset({"human"})),
                                   context(bot, guild, alice))) == "surface"
    assert guard.check_static(spec(surfaces=frozenset({"human"})),
                              context(bot, guild, alice, surface="slash")) is None
    assert code(guard.check_static(spec(), context(bot, guild, alice, read_only=True))) \
        == "read_only"
    assert guard.check_static(spec(risk=Risk.READ),
                              context(bot, guild, alice, read_only=True)) is None
    assert code(guard.check_static(spec(), context(bot, guild, None))) == "initiative"
    assert guard.check_static(spec(initiative=True), context(bot, guild, None)) is None


# --------------------------------------------------------------------------- #
# Hierarchy and targets
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("target,expected", [
    (BOB, None),                     # below Alice and the bot
    (OWNER, "target_owner"),
    (BOT, "target_bot"),
    (777, "hierarchy_member"),       # a role above Alice
    (123456, "target_unknown"),      # never guessed
])
def test_hierarchy(target, expected):
    bot, guild = setup()
    s = spec(targets=("member",))
    assert code(guard.check(s, context(bot, guild, guild.get_member(ALICE)),
                            Target(member=target))) == expected


def test_bot_must_be_above_the_target_too():
    guild = Guild(Member(ALICE, position=80), Member(BOB, position=70),
                  me=Member(BOT, position=60))
    s = spec(targets=("member",))
    assert code(guard.check(s, context(make_bot(), guild, guild.get_member(ALICE)),
                            Target(member=BOB))) == "hierarchy_bot"


def test_the_owner_passes_the_member_hierarchy():
    bot, guild = setup()
    s = spec(targets=("member",))
    owner = guild.get_member(OWNER)
    owner.top_role = Role(1, 1)        # even with a low role
    assert guard.check(s, context(bot, guild, owner), Target(member=BOB)) is None


def test_never_oneself_for_a_sanction():
    bot, guild = setup()
    assert code(guard.check(spec(risk=Risk.HIGH, targets=("member",)),
                            context(bot, guild, guild.get_member(ALICE)),
                            Target(member=ALICE))) == "target_self"


# --------------------------------------------------------------------------- #
# Origin of parameters: "do what the message above says" (§8.4 e)
# --------------------------------------------------------------------------- #

def test_a_target_taken_from_someone_elses_message_is_refused_as_manipulation():
    bot, guild = setup()
    origins = {BOB: "other"}
    ctx = context(bot, guild, guild.get_member(ALICE), origin=lambda v: origins.get(v, "requester"))
    refused = guard.check(spec(targets=("member",)), ctx, Target(member=BOB))
    assert code(refused) == "foreign_param" and refused.manipulation
    origins[BOB] = "requester"
    assert guard.check(spec(targets=("member",)), ctx, Target(member=BOB)) is None


def test_every_reason_is_translated():
    for reason in ("member_perms", "bot_perms", "module_inactive", "surface", "read_only",
                   "initiative", "target_owner", "target_bot", "target_self", "target_unknown",
                   "hierarchy_member", "hierarchy_bot", "foreign_param", "risk"):
        for locale in ("fr", "en-US", "es-ES", "pt-BR", "de"):
            text = t(f"actions.reasons.{reason}", locale=locale, permissions="x", module="x",
                     param="x")
            assert text and not text.startswith("["), (reason, locale)
