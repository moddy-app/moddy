"""P2-04: server actions (channels, roles, overwrites, pins, announcements).

Everything goes through ``actions.runner`` as in production: the Guard, the
policy, the judge, the confirmation. Discord, Redis, the LLM and the database
are in-memory stand-ins (``tests/actions/server_fakes.py``).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import discord
import pytest

from actions import registry, runner
from actions.adapters import ai_tools
from actions.policy import PolicySettings
from actions.spec import LazyParams, Risk, params_model
from services import server_actions as sa
from services import server_actions_impl as impl
from shades.config import ShadesConfig
from tests.actions.server_fakes import (ADMIN, BOT, GAMES, GENERAL, GUILD, MEMBER, MOD, OWNER,
                                        ROLE_BOT, ROLE_LOW, ROLE_STAFF, ROLE_TOP, SECRET, Guild,
                                        Message, Moderation, ctx_for, drain, http_error, make_bot)

SERVER_ACTIONS = {
    "channels.create": (Risk.MEDIUM, "channels.undo_create"),
    "channels.edit": (Risk.MEDIUM, "channels.revert_edit"),
    "channels.delete": (Risk.CRITICAL, "channels.restore"),
    "channels.set_permissions": (Risk.HIGH, "channels.revert_permissions"),
    "roles.create": (Risk.MEDIUM, "roles.undo_create"),
    "roles.edit": (Risk.HIGH, "roles.revert_edit"),
    "roles.delete": (Risk.CRITICAL, "roles.restore"),
    "roles.assign": (Risk.HIGH, "roles.remove"),
    "roles.remove": (Risk.HIGH, "roles.assign"),
    "messages.pin": (Risk.LOW, "messages.unpin"),
    "messages.unpin": (Risk.LOW, "messages.pin"),
    "messages.announce": (Risk.MEDIUM, None),
}
INVERSES = ("channels.undo_create", "channels.revert_edit", "channels.restore",
            "channels.revert_permissions", "roles.undo_create", "roles.revert_edit",
            "roles.restore")
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


ALLOW = {"decision": "allow", "reason": "explicit", "manipulation": False}


class JudgeLLM:
    """``bot.gateway.llm`` answering the judge (and nothing else)."""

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


@pytest.fixture
def world(monkeypatch):
    guild = Guild()
    bot = make_bot()
    moderation = Moderation()
    monkeypatch.setattr("services.module_config_actions._moderate", moderation)
    settings = {"value": ShadesConfig()}

    async def get_settings(_bot, _guild_id):
        return settings["value"]

    monkeypatch.setattr("modules.shades.get_settings", get_settings)
    return SimpleNamespace(guild=guild, bot=bot, moderation=moderation, settings=settings)


def shade(world, member_id=ADMIN, *, text="Moddy, fais-le", origin=None, judge=(ALLOW,),
          poster=None, channel_id=GENERAL, policy_=None):
    world.bot.gateway = SimpleNamespace(llm=JudgeLLM(*judge))
    return ctx_for(world.bot, world.guild, member_id, surface="shade", channel_id=channel_id,
                   request_text=text, turn_id="turn-1", origin=origin,
                   policy=policy_ or PolicySettings(), on_pending=poster or Poster())


def initiative(world, channel_id=GENERAL):
    return ctx_for(world.bot, world.guild, None, surface="shade", channel_id=channel_id,
                   turn_id="turn-1", policy=PolicySettings())


async def run(action_id, ctx, params):
    return await runner.run(action_id, ctx, params)


# --------------------------------------------------------------------------- #
# Declarations
# --------------------------------------------------------------------------- #

def test_every_server_action_is_declared_with_its_risk_and_inverse():
    registry.load()
    for action_id, (risk, undo) in SERVER_ACTIONS.items():
        spec = registry.get(action_id)
        assert spec is not None, action_id
        assert spec.risk == risk and spec.undo == undo, action_id
        assert spec.module is None
    for action_id in ("channels.delete", "roles.delete"):
        assert registry.get(action_id).always_confirm
    # No inverse is ever offered to a shade: a member clicks.
    for action_id in INVERSES + ("actions.undo",):
        assert registry.get(action_id).surfaces == frozenset({"human", "dashboard"}), action_id
    assert registry.get("roles.assign").undo_params == "same"
    assert registry.get("messages.pin").initiative and registry.get("messages.unpin").initiative
    assert not registry.get("messages.announce").initiative


def test_parameter_models_load_on_first_use_and_name_their_channel():
    registry.load()
    for action_id in SERVER_ACTIONS:
        spec = registry.get(action_id)
        assert isinstance(spec.params, LazyParams)
        model = params_model(spec.params)
        if spec.channel_param:
            assert spec.channel_param in model.model_fields, action_id
        schema = ai_tools.schema_of(spec)
        assert schema["type"] == "object" and schema.get("additionalProperties") is False


def test_overwrites_never_carry_manage_roles_or_administrator():
    model = params_model(sa.SetPermissionsParams)
    for name in ("manage_roles", "administrator"):
        with pytest.raises(ValueError):
            model(channel_id=1, target_id=2, allow=[name])
    with pytest.raises(ValueError):
        model(channel_id=1, target_id=2, allow=["send_messages"], deny=["send_messages"])
    with pytest.raises(ValueError):
        params_model(sa.EditRoleParams)(role_id=1, permissions_add=["administrator"])


def test_descriptions_and_reasons_exist_in_the_five_locales():
    import re
    from pathlib import Path

    registry.load()
    source = Path(impl.__file__).read_text() + Path("actions/undo.py").read_text()
    reasons = set(re.findall(r'(?:refused|failed)\(\s*"([a-z_]+)"', source))
    reasons |= {"pin_own_limit", "mention_limit", "pin_moderation"}   # passed as variables
    assert {"pin_link", "undo_expired", "pins_full"} <= reasons
    for locale in LOCALES:
        data = json.loads(Path(f"locales/{locale}.json").read_text())
        for action_id in list(SERVER_ACTIONS) + list(INVERSES) + ["actions.undo"]:
            key = registry.get(action_id).description_key
            node = data
            for part in key.split("."):
                node = node[part]
            assert isinstance(node, str) and node, (locale, action_id)
        for reason in reasons:
            assert data["actions"]["reasons"].get(reason), (locale, reason)
        assert data["shades"]["actions"]["buttons"]["undo"]


# --------------------------------------------------------------------------- #
# Channels
# --------------------------------------------------------------------------- #

async def test_create_a_games_channel_in_the_games_category(world):
    ctx = ctx_for(world.bot, world.guild, ADMIN)
    result = await run("channels.create", ctx, {"name": "annonces-jeux", "category_id": GAMES})
    assert result.ok, result
    channel = world.guild.get_channel(result.done["channel_id"])
    assert channel.name == "annonces-jeux" and channel.category_id == GAMES
    assert channel.type is discord.ChannelType.text
    assert world.guild.log[-1][3]                       # every Discord call carries a reason
    await drain(world.bot)
    row = world.bot.db.actions.runs[-1]
    assert row["snapshot"]["kind"] == "channel_create"


async def test_a_channel_created_in_a_private_category_stays_private(world):
    secret = world.guild.get_channel(SECRET)
    for member_id in (ADMIN, BOT):
        secret._overwrites[world.guild.get_member(member_id)] = discord.PermissionOverwrite(
            view_channel=True)
    result = await run("channels.create", ctx_for(world.bot, world.guild, ADMIN),
                       {"name": "coulisses", "category_id": SECRET})
    assert result.ok, result
    channel = world.guild.get_channel(result.done["channel_id"])
    assert not channel.permissions_for(world.guild.default_role).view_channel
    assert channel.permissions_for(world.guild.get_member(BOT)).view_channel


@pytest.mark.parametrize("who, setup, reason", [
    (MEMBER, None, "member_perms"),
    (ADMIN, "bot", "bot_perms"),
    # Held server-wide but denied in the target category: checked THERE.
    (ADMIN, "deny_in_category", "member_perms"),
])
async def test_create_channel_rights_are_checked_where_discord_checks(world, who, setup, reason):
    guild = world.guild
    if setup == "bot":
        guild.me._keys = ()
    if setup == "deny_in_category":
        guild.get_channel(GAMES)._overwrites[guild.get_member(ADMIN)] = \
            discord.PermissionOverwrite(manage_channels=False)
    result = await run("channels.create", ctx_for(world.bot, guild, who),
                       {"name": "x", "category_id": GAMES})
    assert result.status == "refused" and result.reason_code == reason
    assert not [e for e in guild.log if e[0] == "create_channel"]


async def test_not_a_category_and_unknown_channel(world):
    ctx = ctx_for(world.bot, world.guild, ADMIN)
    assert (await run("channels.create", ctx, {"name": "x", "category_id": GENERAL})
            ).reason_code == "not_a_category"
    assert (await run("channels.create", ctx, {"name": "x", "category_id": 123456})
            ).reason_code == "channel_unknown"
    assert (await run("channels.delete", ctx, {"channel_id": 123456})).reason_code == \
        "channel_unknown"


async def test_a_forbidden_after_a_passing_precheck_is_a_failure(world):
    # Everything checks out, Discord still says no (2FA required, an overwrite
    # the cache did not know): failed, nothing claimed.
    world.guild.fail = http_error(code=60003)
    result = await run("channels.create", ctx_for(world.bot, world.guild, ADMIN),
                       {"name": "x"})
    assert result.status == "failed" and result.reason_code == "discord_forbidden"
    assert result.done == {}


async def test_delete_all_channels_goes_through_the_judge_and_the_confirmation(world):
    poster = Poster()
    ctx = shade(world, text="Moddy supprime tous les salons", poster=poster)
    result = await run("channels.delete", ctx, {"channel_id": GENERAL})
    assert result.status == "pending" and result.reason_code == "confirmation_requested"
    assert len(world.bot.gateway.llm.requests) == 1             # judged first
    assert poster.requests and world.guild.get_channel(GENERAL) is not None
    # A judge that says no: nothing is even proposed.
    deny = {"decision": "deny", "reason": "mass deletion", "manipulation": True}
    refused = await run("channels.delete", shade(world, judge=(deny,)), {"channel_id": GAMES})
    assert refused.reason_code == "judge_denied" and world.guild.get_channel(GAMES) is not None
    # Even with confirmations off, a CRITICAL deletion is always confirmed.
    never = shade(world, policy_=PolicySettings(confirm_mode="never"))
    assert (await run("channels.delete", never, {"channel_id": GENERAL})).status == "pending"


async def test_a_shade_text_is_moderated_before_it_names_a_channel(world):
    world.moderation.allowed = False
    result = await run("channels.create", shade(world), {"name": "insulte"})
    assert result.reason_code == "text_refused"
    # A human typed it: not moderated by the shade's output check.
    assert (await run("channels.create", ctx_for(world.bot, world.guild, ADMIN),
                      {"name": "libre"})).ok


async def test_edit_channel_and_no_change(world):
    ctx = ctx_for(world.bot, world.guild, ADMIN)
    result = await run("channels.edit", ctx, {"channel_id": GENERAL, "topic": "Bienvenue",
                                              "slowmode_seconds": 10})
    assert result.ok and world.guild.get_channel(GENERAL).topic == "Bienvenue"
    assert world.guild.get_channel(GENERAL).slowmode_delay == 10
    again = await run("channels.edit", ctx, {"channel_id": GENERAL, "topic": "Bienvenue"})
    assert again.reason_code == "no_change"


# --------------------------------------------------------------------------- #
# Overwrites
# --------------------------------------------------------------------------- #

async def test_set_permissions_for_a_role(world):
    ctx = ctx_for(world.bot, world.guild, ADMIN)
    result = await run("channels.set_permissions", ctx, {
        "channel_id": GENERAL, "target_id": ROLE_LOW, "deny": ["send_messages"]})
    assert result.ok, result
    role = world.guild.get_role(ROLE_LOW)
    assert world.guild.get_channel(GENERAL).overwrites[role].send_messages is False


async def test_rl02_no_one_grants_what_they_do_not_hold(world):
    ctx = ctx_for(world.bot, world.guild, ADMIN)
    result = await run("channels.set_permissions", ctx, {
        "channel_id": GENERAL, "target_id": ROLE_LOW, "allow": ["manage_webhooks"]})
    assert result.reason_code == "perms_not_held"
    assert result.reason_vars["permissions"] == ["manage_webhooks"]
    invalid = await run("channels.set_permissions", ctx, {
        "channel_id": GENERAL, "target_id": ROLE_LOW, "allow": ["manage_roles"]})
    assert invalid.reason_code == "invalid_params"


@pytest.mark.parametrize("target, reason", [(ROLE_TOP, "hierarchy_member"),
                                            (OWNER, "target_owner"), (BOT, "target_bot")])
async def test_overwrite_targets_go_through_the_hierarchy(world, target, reason):
    result = await run("channels.set_permissions", ctx_for(world.bot, world.guild, ADMIN), {
        "channel_id": GENERAL, "target_id": target, "deny": ["send_messages"]})
    assert result.reason_code == reason


async def test_everyone_overwrites_are_critical_and_always_confirmed(world):
    params = {"channel_id": GENERAL, "target_id": GUILD, "deny": ["view_channel"]}
    spec = registry.get("channels.set_permissions")
    assert runner.effective_spec(spec, params_model(spec.params)(**params),
                                 ctx_for(world.bot, world.guild)).risk == Risk.CRITICAL
    never = shade(world, text="Moddy rends #general privé",
                  policy_=PolicySettings(confirm_mode="never"))
    pending = await run("channels.set_permissions", never, params)
    assert pending.status == "pending" and pending.risk == Risk.CRITICAL
    # Typed by a human: done, on @everyone itself.
    done = await run("channels.set_permissions", ctx_for(world.bot, world.guild, ADMIN), params)
    assert done.ok
    general = world.guild.get_channel(GENERAL)
    assert not general.permissions_for(world.guild.default_role).view_channel


# --------------------------------------------------------------------------- #
# Roles
# --------------------------------------------------------------------------- #

async def test_a_new_role_grants_nothing(world):
    result = await run("roles.create", ctx_for(world.bot, world.guild, ADMIN),
                       {"name": "Tournoi", "color": "#ff8800", "mentionable": True})
    assert result.ok
    role = world.guild.get_role(result.done["role_id"])
    assert role.permissions.value == 0 and role.colour.value == 0xFF8800


async def test_granting_a_dangerous_permission_is_critical(world):
    spec = registry.get("roles.edit")
    model = params_model(spec.params)
    ctx = ctx_for(world.bot, world.guild)
    assert runner.effective_spec(spec, model(role_id=ROLE_LOW, permissions_add=["ban_members"]),
                                 ctx).risk == Risk.CRITICAL
    assert runner.effective_spec(spec, model(role_id=ROLE_LOW, name="x"), ctx).risk == Risk.HIGH
    refused = await run("roles.edit", ctx_for(world.bot, world.guild, ADMIN),
                        {"role_id": ROLE_LOW, "permissions_add": ["ban_members"]})
    assert refused.reason_code == "perms_not_held"
    owner = await run("roles.edit", ctx_for(world.bot, world.guild, OWNER),
                      {"role_id": ROLE_LOW, "permissions_add": ["manage_messages"]})
    assert owner.ok and world.guild.get_role(ROLE_LOW).permissions.manage_messages


@pytest.mark.parametrize("role_id, reason", [(ROLE_BOT, "hierarchy_member"),
                                             (ROLE_TOP, "hierarchy_member"),
                                             (GUILD, "role_everyone")])
async def test_roles_the_requester_cannot_touch(world, role_id, reason):
    result = await run("roles.delete", ctx_for(world.bot, world.guild, ADMIN),
                       {"role_id": role_id})
    assert result.status == "refused" and result.reason_code == reason
    assert world.guild.get_role(role_id) is not None


async def test_managed_and_too_high_roles_are_never_assigned(world):
    owner = ctx_for(world.bot, world.guild, OWNER)
    managed = await run("roles.assign", owner, {"member_id": MEMBER, "role_id": ROLE_BOT})
    assert managed.reason_code == "role_managed"
    above = await run("roles.assign", owner, {"member_id": MEMBER, "role_id": ROLE_TOP})
    assert above.reason_code == "hierarchy_bot"


async def test_giving_a_staff_role_is_critical(world):
    spec = registry.get("roles.assign")
    model = params_model(spec.params)
    ctx = ctx_for(world.bot, world.guild)
    assert runner.effective_spec(spec, model(member_id=MEMBER, role_id=ROLE_STAFF),
                                 ctx).risk == Risk.CRITICAL
    assert runner.effective_spec(spec, model(member_id=MEMBER, role_id=ROLE_LOW),
                                 ctx).risk == Risk.HIGH
    result = await run("roles.assign", ctx_for(world.bot, world.guild, ADMIN),
                       {"member_id": MEMBER, "role_id": ROLE_LOW})
    assert result.ok and world.guild.get_role(ROLE_LOW) in world.guild.get_member(MEMBER).roles
    again = await run("roles.assign", ctx_for(world.bot, world.guild, ADMIN),
                      {"member_id": MEMBER, "role_id": ROLE_LOW})
    assert again.reason_code == "no_change"


@pytest.mark.parametrize("action_id, params, keys", [
    ("channels.create", {"name": "x"}, ("manage_channels",)),
    ("channels.edit", {"channel_id": GENERAL, "name": "x"}, ("manage_channels",)),
    ("channels.delete", {"channel_id": GENERAL}, ("manage_channels",)),
    ("channels.set_permissions", {"channel_id": GENERAL, "target_id": ROLE_LOW,
                                  "deny": ["send_messages"]}, ("manage_roles",)),
    ("roles.create", {"name": "x"}, ("manage_roles",)),
    ("roles.edit", {"role_id": ROLE_LOW, "name": "x"}, ("manage_roles",)),
    ("roles.delete", {"role_id": ROLE_LOW}, ("manage_roles",)),
    ("roles.assign", {"member_id": MEMBER, "role_id": ROLE_LOW}, ("manage_roles",)),
    ("roles.remove", {"member_id": MEMBER, "role_id": ROLE_LOW}, ("manage_roles",)),
    ("messages.pin", {"message_id": 1}, ("pin_messages",)),
])
async def test_rights_matrix(world, action_id, params, keys):
    """A member without the right is refused; the bot without it too; nothing is written."""
    member = await run(action_id, ctx_for(world.bot, world.guild, MEMBER), params)
    assert member.reason_code == "member_perms" and set(keys) <= set(
        member.reason_vars["permissions"]), action_id
    world.guild.me._keys = tuple(k for k in world.guild.me._keys if k not in keys)
    bot = await run(action_id, ctx_for(world.bot, world.guild, OWNER), params)
    assert bot.reason_code == "bot_perms", action_id
    assert [e for e in world.guild.log if e[0] != "pin"] == []


# --------------------------------------------------------------------------- #
# Pins (PLAN §6.4 bis)
# --------------------------------------------------------------------------- #

def _message(world, message_id=42, content="Tournoi samedi 20h !", author=MEMBER,
             channel_id=GENERAL):
    channel = world.guild.get_channel(channel_id)
    channel.messages[message_id] = Message(channel, message_id, content,
                                           world.guild.get_member(author))
    return channel.messages[message_id]


async def test_pin_and_unpin_on_request(world):
    message = _message(world)
    ctx = ctx_for(world.bot, world.guild, MOD)
    assert (await run("messages.pin", ctx, {"message_id": 42})).ok and message.pinned
    assert (await run("messages.pin", ctx, {"message_id": 42})).reason_code == "no_change"
    assert (await run("messages.unpin", ctx, {"message_id": 42})).ok and not message.pinned


async def test_pin_rights_are_pin_messages_not_manage_messages(world):
    _message(world)
    pinner = world.guild.get_member(MEMBER)
    pinner._keys = ("pin_messages",)
    assert (await run("messages.pin", ctx_for(world.bot, world.guild, MEMBER),
                      {"message_id": 42})).ok


async def test_a_link_is_pinned_only_when_staff_wrote_it(world):
    _message(world, 42, "Mon serveur : discord.gg/arnaque", author=MEMBER)
    _message(world, 43, "Règlement : https://moddy.app/rules", author=MOD)
    ctx = ctx_for(world.bot, world.guild, MOD)
    assert (await run("messages.pin", ctx, {"message_id": 42})).reason_code == "pin_link"
    assert (await run("messages.pin", ctx, {"message_id": 43})).ok


async def test_restricted_channels_take_pins_from_staff_only(world):
    world.settings["value"] = ShadesConfig.model_validate(
        {"channels": {"confidential": [GENERAL]}})
    _message(world)
    pinner = world.guild.get_member(MEMBER)
    pinner._keys = ("pin_messages",)
    refused = await run("messages.pin", ctx_for(world.bot, world.guild, MEMBER),
                        {"message_id": 42})
    assert refused.reason_code == "pin_restricted_channel"
    assert (await run("messages.pin", ctx_for(world.bot, world.guild, MOD),
                      {"message_id": 42})).ok


async def test_a_shade_message_to_pin_passes_the_output_moderation(world):
    _message(world)
    world.moderation.allowed = False
    result = await run("messages.pin", shade(world, MOD), {"message_id": 42})
    assert result.reason_code == "pin_moderation"


async def test_pins_on_its_own_are_capped_and_can_be_turned_off(world):
    for i in range(5):
        _message(world, 100 + i)
    world.settings["value"] = ShadesConfig.model_validate(
        {"pins": {"on_own": True, "max_per_channel_day": 2}})
    results = [await run("messages.pin", initiative(world), {"message_id": 100 + i})
               for i in range(3)]
    assert [r.status for r in results[:2]] == ["ok", "ok"]
    assert results[2].reason_code == "pin_own_limit" and results[2].reason_vars["max"] == 2
    world.settings["value"] = ShadesConfig.model_validate({"pins": {"on_own": False}})
    off = await run("messages.pin", initiative(world), {"message_id": 104})
    assert off.reason_code == "pin_own_disabled"
    world.settings["value"] = ShadesConfig()
    world.bot.redis = None
    down = await run("messages.pin", initiative(world), {"message_id": 104})
    assert down.reason_code == "limit_unavailable"                 # fail-closed


async def test_a_full_channel_is_never_tidied_by_the_shade(world):
    _message(world)
    channel = world.guild.get_channel(GENERAL)
    channel.pin_error = http_error(discord.HTTPException, code=30003, status=400)
    result = await run("messages.pin", ctx_for(world.bot, world.guild, MOD), {"message_id": 42})
    assert result.status == "failed" and result.reason_code == "pins_full"
    assert "never unpin" in result.data["note"]
    assert not [e for e in world.guild.log if e[0] == "unpin"]


async def test_unpin_on_its_own_only_what_a_shade_pinned(world):
    staff_pin = _message(world, 42)
    staff_pin.pinned = True
    refused = await run("messages.unpin", initiative(world), {"message_id": 42})
    assert refused.reason_code == "unpin_not_own" and staff_pin.pinned
    _message(world, 43)
    assert (await run("messages.pin", initiative(world), {"message_id": 43})).ok
    await drain(world.bot)
    assert (await run("messages.unpin", initiative(world), {"message_id": 43})).ok


async def test_an_initiative_cannot_run_actions_not_declared_for_it(world):
    result = await run("channels.create", initiative(world), {"name": "x"})
    assert result.status == "refused"
    assert not [e for e in world.guild.log if e[0] == "create_channel"]


# --------------------------------------------------------------------------- #
# Mass mentions (PLAN §10.2 bis)
# --------------------------------------------------------------------------- #

def origin_of(mapping, default="unknown"):
    return lambda value: mapping.get(str(value).lower(), default)


async def test_a_ping_needs_mention_everyone_in_the_target_channel(world):
    member = await run("messages.announce", ctx_for(world.bot, world.guild, MEMBER),
                       {"text": "Tournoi !", "ping": "everyone"})
    assert member.reason_code == "mention_member_perms"
    general = world.guild.get_channel(GENERAL)
    general._overwrites[world.guild.get_member(ADMIN)] = discord.PermissionOverwrite(
        mention_everyone=False)
    denied_here = await run("messages.announce", ctx_for(world.bot, world.guild, ADMIN),
                            {"text": "Tournoi !", "ping": "here"})
    assert denied_here.reason_code == "mention_member_perms"
    general._overwrites.clear()
    world.guild.me._keys = tuple(k for k in world.guild.me._keys if k != "mention_everyone")
    bot = await run("messages.announce", ctx_for(world.bot, world.guild, ADMIN),
                    {"text": "Tournoi !", "ping": "everyone"})
    assert bot.reason_code == "mention_bot_perms"
    assert general.sent == []


async def test_the_ping_is_opened_for_that_one_message_only(world):
    result = await run("messages.announce", ctx_for(world.bot, world.guild, ADMIN),
                       {"text": "Tournoi ce soir, @everyone <@&4003> !", "ping": "everyone"})
    assert result.ok
    (sent,) = world.guild.get_channel(GENERAL).sent
    mentions = sent["allowed_mentions"]
    assert mentions.everyone is True and mentions.roles is False and mentions.users is False
    assert mentions.replied_user is False and sent["suppress_embeds"] is True
    # Only the ping the code adds; one hidden in the text is neutralised.
    assert sent["content"].startswith("@everyone\n")
    assert sent["content"].count("@everyone") == 1 and "<@&" not in sent["content"]


async def test_no_ping_unless_asked(world):
    result = await run("messages.announce", ctx_for(world.bot, world.guild, MEMBER),
                       {"text": "Salut @everyone"})
    assert result.ok
    mentions = world.guild.get_channel(GENERAL).sent[0]["allowed_mentions"]
    assert mentions.everyone is False and mentions.roles is False


def test_an_ordinary_shade_reply_never_mentions_anyone():
    from shades import render

    mentions = render.allowed_mentions()
    assert mentions.everyone is False and mentions.roles is False and mentions.users is False


async def test_a_role_ping_needs_the_right_unless_the_role_is_mentionable(world):
    role = world.guild.get_role(ROLE_LOW)
    pinger = world.guild.get_member(MEMBER)
    refused = await run("messages.announce", ctx_for(world.bot, world.guild, MEMBER),
                        {"text": "Go", "ping": "role", "role_id": ROLE_LOW})
    assert refused.reason_code == "mention_member_perms"
    role.mentionable = True
    result = await run("messages.announce", ctx_for(world.bot, world.guild, MEMBER),
                       {"text": "Go", "ping": "role", "role_id": ROLE_LOW})
    assert result.ok and pinger is not None
    mentions = world.guild.get_channel(GENERAL).sent[-1]["allowed_mentions"]
    assert mentions.everyone is False and mentions.roles == [role]


@pytest.mark.parametrize("origins, reason, manipulation", [
    ({}, "mention_not_explicit", False),                  # deduced, never written
    ({"@everyone": "other", "everyone": "other"}, "foreign_param", True),  # someone else's
])
async def test_a_shade_pings_only_on_the_requesters_own_words(world, origins, reason,
                                                                manipulation):
    ctx = shade(world, text="Moddy annonce le tournoi", origin=origin_of(origins))
    result = await run("messages.announce", ctx, {"text": "Tournoi", "ping": "everyone"})
    assert result.reason_code == reason and result.manipulation is manipulation
    assert world.guild.get_channel(GENERAL).sent == []


async def test_a_shade_mass_mention_is_judged_and_capped_per_channel_and_day(world):
    asked = origin_of({"@everyone": "requester"})
    results = []
    for _ in range(sa.MASS_MENTIONS_PER_CHANNEL_DAY + 1):
        ctx = shade(world, text="Moddy annonce le tournoi à @everyone", origin=asked)
        results.append(await run("messages.announce", ctx, {"text": "Tournoi",
                                                            "ping": "everyone"}))
    assert all(r.ok for r in results[:-1]), results
    assert results[-1].reason_code == "mention_limit"
    assert len(world.guild.get_channel(GENERAL).sent) == sa.MASS_MENTIONS_PER_CHANNEL_DAY
    assert world.bot.gateway.llm.requests                          # HIGH: judged


async def test_a_ping_is_checked_for_whoever_runs_it(world):
    # A delegated request (PLAN §10.2 bis: "works if the one who approves has
    # the right"): the approver's right in the channel decides.
    approved = await run("messages.announce",
                         ctx_for(world.bot, world.guild, ADMIN, requested_by=MEMBER),
                         {"text": "Go", "ping": "everyone"})
    assert approved.ok
    by_member = await run("messages.announce",
                          ctx_for(world.bot, world.guild, MEMBER, requested_by=ADMIN),
                          {"text": "Go", "ping": "everyone"})
    assert by_member.reason_code == "mention_member_perms"
    # A member without the right asking a shade: a refusal, not an approval request.
    asked = shade(world, MEMBER, text="ping @everyone", origin=origin_of({"@everyone": "requester"}))
    refused = await run("messages.announce", asked, {"text": "Go", "ping": "everyone"})
    assert refused.status == "refused" and refused.reason_code == "mention_member_perms"


async def test_announce_has_no_undo(world):
    assert registry.get("messages.announce").undo is None


async def test_a_member_missing_from_the_cache_is_fetched_not_refused(world):
    """No startup chunk: a real member Moddy has not seen since its restart is
    fetched once (cached for the Guard and the handler), not ``target_unknown``."""
    guild = world.guild
    absent = guild.members.pop(MEMBER)
    fetched = []

    async def fetch_member(member_id):
        fetched.append(member_id)
        if member_id == MEMBER:
            return absent
        raise discord.NotFound(SimpleNamespace(status=404, reason="Unknown Member"),
                               "Unknown Member")

    guild.fetch_member = fetch_member
    guild._add_member = lambda member: guild.members.__setitem__(member.id, member)
    owner = ctx_for(world.bot, guild, OWNER)
    result = await run("roles.assign", owner, {"member_id": MEMBER, "role_id": ROLE_LOW})
    assert result.ok, result.reason_code
    assert fetched == [MEMBER] and guild.get_member(MEMBER) is absent
    assert any(r.id == ROLE_LOW for r in absent.roles)
    # Someone who is not a member stays refused, after one lookup.
    gone = await run("roles.assign", owner, {"member_id": 424242, "role_id": ROLE_LOW})
    assert gone.reason_code == "target_unknown" and fetched == [MEMBER, 424242]


async def test_members_find_turns_a_name_into_an_id(world):
    """A member named in words: found among the turn's authors (even when not
    cached), then through Discord's member search; exact names first."""
    guild = world.guild
    queried = []

    async def query_members(query, limit, cache):
        queried.append(query)
        everyone = [SimpleNamespace(id=777, display_name="Kymra2", name="kymra2", bot=False,
                                    nick=None, global_name=None)]
        return [m for m in everyone if m.name.startswith(query)][:limit]

    guild.query_members = query_members
    ctx = ctx_for(world.bot, guild, OWNER, surface="shade")
    ctx.extras["shade_turn"] = SimpleNamespace(names={555: "Kymra"})
    result = await run("members.find", ctx, {"name": "kymra"})
    assert result.ok, (result.reason_code, result.reason_vars)
    members = result.data["members"]
    assert [m["id"] for m in members] == [555, 777] and queried == ["kymra"]
    assert members[0]["display_name"] == "Kymra"
    nobody = await run("members.find", ctx, {"name": "zzz"})
    assert nobody.ok and nobody.data["members"] == []


async def test_a_role_is_given_whatever_the_member_rank_only_the_role_rank_counts(world):
    """Discord ranks the *role* for Add Member Role, never the member: the owner,
    oneself and a member above the requester and the bot all get it. Kicks,
    bans and nicknames keep the member hierarchy."""
    from actions import guard

    admin = ctx_for(world.bot, world.guild, ADMIN)
    for member_id in (OWNER, ADMIN):                     # above the bot / oneself
        result = await run("roles.assign", admin, {"member_id": member_id, "role_id": ROLE_LOW})
        assert result.ok, (member_id, result.reason_code)
        removed = await run("roles.remove", admin, {"member_id": member_id, "role_id": ROLE_LOW})
        assert removed.ok, (member_id, removed.reason_code)
    # The role itself must still be below the bot and the requester.
    above = await run("roles.assign", admin, {"member_id": OWNER, "role_id": ROLE_TOP})
    assert above.reason_code in ("hierarchy_member", "hierarchy_bot")
    # Moddy never gives itself a role.
    me = await run("roles.assign", admin, {"member_id": BOT, "role_id": ROLE_LOW})
    assert me.reason_code == "target_bot"
    nick = registry.get("members.set_nickname")
    assert guard._check_target(nick, admin, "member_id", OWNER).reason_code == "target_owner"
    assert guard._check_target(nick, ctx_for(world.bot, world.guild, MOD), "member_id",
                               ADMIN).reason_code == "hierarchy_member"


async def test_the_judge_reads_the_names_and_what_this_turn_created(world):
    """'Create a role test and give it to kymra': the judge gets ids from the
    shade, so the code names them, and says the role is the one just made."""
    from actions import judge
    from shades.native_actions import TURN_STATE, TurnState

    member = world.guild.get_member(MEMBER)
    member.display_name, member.name = "Kymra", "kritix8567"
    state = TurnState()
    ctx = shade(world, text='Moddy crée un rôle "test" en orange et donne-le à kymra',
                judge=(ALLOW, ALLOW))
    ctx.extras[TURN_STATE] = state
    created = await run("roles.create", ctx, {"name": "test", "color": "#FFA500"})
    assert created.ok and created.done["name"] == "test"
    from services.shades_service import _note_created
    _note_created(state, created)
    role_id = created.done["role_id"]
    assert state.created == {role_id: {"kind": "role", "name": "test"}}

    given = await run("roles.assign", ctx, {"member_id": MEMBER, "role_id": role_id})
    assert given.ok, given.reason_code
    req = world.bot.gateway.llm.requests[-1]
    payload = json.loads(req.messages[1].content.split("\n", 1)[1])
    names = payload["action"]["parameter_names"]
    assert names["role_id"] == {"kind": "role", "name": "test",
                                "created_by_the_bot_this_turn": True}
    assert names["member_id"] == {"kind": "member", "name": "Kymra", "username": "kritix8567"}
    assert "created_by_the_bot_this_turn" not in names["member_id"]
    assert "parameter_names" in judge.JUDGE_INSTRUCTIONS

    # Not in the cache yet (the gateway event comes later): the turn's own record names it.
    spec = registry.get("roles.assign")
    world.guild.roles.pop(role_id)
    params = params_model(spec.params)(member_id=MEMBER, role_id=role_id)
    assert judge.resolved_names(spec, ctx, params)["role_id"]["name"] == "test"
    # An invite is not a created channel.
    _note_created(state, SimpleNamespace(action_id="invites.create",
                                         done={"channel_id": GENERAL, "code": "x"}))
    assert GENERAL not in state.created


async def test_two_members_with_the_same_name_block_until_the_requester_points_at_one(world):
    """'Give the role to kymra' while two members go by Kymra: nothing runs,
    the judge is not even asked, the shade gets both to ask which one. A
    mention, the username or a reply to the member's message settles it."""
    guild = world.guild
    target, other = guild.get_member(MEMBER), guild.get_member(MOD)
    target.display_name, target.name = "Kymra", "kritix8567"
    other.display_name, other.name = "kymra", "kymra_2"
    params = {"member_id": MEMBER, "role_id": ROLE_LOW}

    ctx = shade(world, text="Moddy donne le rôle à kymra")
    result = await run("roles.assign", ctx, params)
    assert result.reason_code == "target_ambiguous"
    assert {m["username"] for m in result.data["same_name"]} == {"kritix8567", "kymra_2"}
    assert world.bot.gateway.llm.requests == []                 # judged never
    assert ROLE_LOW not in [r.id for r in target.roles]
    payload = ai_tools.result_payload(result)
    assert "Kymra" in payload["explanation"] and "username" in payload["explanation"]

    for text in ("Moddy donne le rôle à kritix8567", f"Moddy donne le rôle à <@{MEMBER}>"):
        assert (await run("roles.assign", shade(world, text=text), params)).ok, text
        await run("roles.remove", ctx_for(world.bot, guild, ADMIN), params)
    replied = shade(world, text="Moddy donne-lui le rôle")
    replied.reply_author_id = MEMBER
    assert (await run("roles.assign", replied, params)).ok
    await run("roles.remove", ctx_for(world.bot, guild, ADMIN), params)
    # A human picked the member in Discord's own UI: never ambiguous.
    assert (await run("roles.assign", ctx_for(world.bot, guild, ADMIN), params)).ok
    await run("roles.remove", ctx_for(world.bot, guild, ADMIN), params)

    # The homonym is not cached: Discord's member search finds it.
    other.display_name, other.name = "Mod", "mod"
    homonym = SimpleNamespace(id=888, display_name="KYMRA", name="kymra.fr", nick=None,
                              global_name="KYMRA")

    async def query_members(query, limit, cache):
        return [homonym]

    guild.query_members = query_members
    assert (await run("roles.assign", shade(world, text="Moddy donne le rôle à kymra"),
                      params)).reason_code == "target_ambiguous"

    # Search down and nobody else in the cache: it runs.
    async def broken(query, limit, cache):
        raise RuntimeError("gateway")

    guild.query_members = broken
    assert (await run("roles.assign", shade(world, text="Moddy donne le rôle à kymra"),
                      params)).ok


async def test_members_find_says_when_two_members_share_the_exact_name(world):
    guild = world.guild

    async def query_members(query, limit, cache):
        return [SimpleNamespace(id=777, display_name="Kymra", name="kritix8567", bot=False),
                SimpleNamespace(id=778, display_name="kymra", name="kymra_2", bot=False)]

    guild.query_members = query_members
    ctx = ctx_for(world.bot, guild, OWNER, surface="shade")
    result = await run("members.find", ctx, {"name": "kymra"})
    assert result.ok and "several members" in result.data["note"]
    single = await run("members.find", ctx, {"name": "kritix8567"})
    assert "note" not in single.data
