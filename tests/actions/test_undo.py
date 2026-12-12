"""P2-04: ``actions.undo`` and the inverse actions (PLAN §7.5).

Every undo goes through ``actions.runner`` for whoever clicks, as from the
persistent button under the server log.
"""

from __future__ import annotations

import copy
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from actions import registry, runner, undo
from shades.config import ShadesConfig
from tests.actions.server_fakes import (ADMIN, GAMES, GENERAL, MEMBER, MOD, OWNER, ROLE_LOW,
                                        ROLE_STAFF, Guild, Message, Moderation, ctx_for, drain,
                                        make_bot)


@pytest.fixture
def world(monkeypatch):
    guild = Guild()
    bot = make_bot()
    monkeypatch.setattr("services.module_config_actions._moderate", Moderation())

    async def get_settings(_bot, _guild_id):
        return ShadesConfig()

    monkeypatch.setattr("modules.shades.get_settings", get_settings)
    return SimpleNamespace(guild=guild, bot=bot)


async def do(world, action_id, params, member_id=ADMIN):
    """Run an action and wait for its audit row: ``(result, run_id)``."""
    result = await runner.run(action_id, ctx_for(world.bot, world.guild, member_id), params)
    assert result.ok, result
    await drain(world.bot)
    row = world.bot.db.actions.runs[-1]
    assert row["action_id"] == action_id
    return result, row["id"]


async def click(world, run_id, member_id=ADMIN):
    """The undo button: surface ``button``, whoever clicked."""
    ctx = ctx_for(world.bot, world.guild, member_id, surface="button")
    result = await runner.run("actions.undo", ctx, {"run_id": run_id})
    await drain(world.bot)
    return result


# --------------------------------------------------------------------------- #
# Roles
# --------------------------------------------------------------------------- #

async def test_undo_a_role_creation(world):
    result, run_id = await do(world, "roles.create", {"name": "Tournoi"})
    role_id = result.done["role_id"]
    undone = await click(world, run_id)
    assert undone.ok and world.guild.get_role(role_id) is None
    assert undone.done["undone"] == run_id and undone.done["inverse"] == "roles.undo_create"
    (row,) = [r for r in world.bot.db.actions.runs if r["action_id"] == "roles.undo_create"]
    assert row["undo_of"] == run_id and row["status"] == "ok"


async def test_a_role_someone_already_has_is_not_deleted_by_an_undo(world):
    result, run_id = await do(world, "roles.create", {"name": "Tournoi"})
    role = world.guild.get_role(result.done["role_id"])
    world.guild.get_member(MEMBER).roles.append(role)
    refused = await click(world, run_id)
    assert refused.reason_code == "undo_role_used" and world.guild.get_role(role.id) is role


async def test_undo_a_role_edit_and_refuse_when_changed_since(world):
    _, run_id = await do(world, "roles.edit", {"role_id": ROLE_LOW, "name": "Champions",
                                               "permissions_add": ["manage_messages"]})
    role = world.guild.get_role(ROLE_LOW)
    assert role.name == "Champions" and role.permissions.manage_messages
    assert (await click(world, run_id)).ok
    assert role.name == "Joueurs" and not role.permissions.manage_messages
    _, second = await do(world, "roles.edit", {"role_id": ROLE_LOW, "name": "Élite"})
    role.name = "Changé à la main"
    assert (await click(world, second)).reason_code == "undo_changed_since"


async def test_restore_a_deleted_role_with_its_members_and_overwrites(world):
    role = world.guild.get_role(ROLE_STAFF)
    world.guild.get_member(MEMBER).roles.append(role)
    world.guild.get_channel(GENERAL)._overwrites[role] = discord.PermissionOverwrite(
        manage_messages=True)
    # Moved below the requester so ADMIN (30) may delete it: 25 already.
    _, run_id = await do(world, "roles.delete", {"role_id": ROLE_STAFF}, member_id=OWNER)
    assert world.guild.get_role(ROLE_STAFF) is None
    restored = await click(world, run_id, member_id=OWNER)
    assert restored.ok, restored
    new = world.guild.get_role(restored.done["role_id"])
    assert new.id != ROLE_STAFF and new.name == "Modos" and new.permissions.manage_messages
    assert new in world.guild.get_member(MEMBER).roles
    assert world.guild.get_channel(GENERAL).overwrites[new].manage_messages is True
    assert restored.data["note_key"] == "actions.undo_notes.role_new_id"
    assert restored.done["members_restored"] == 1 and restored.done["overwrites_restored"] == 1


async def test_restoring_a_role_needs_its_permissions(world):
    _, run_id = await do(world, "roles.delete", {"role_id": ROLE_STAFF}, member_id=OWNER)
    # MOD holds Manage Messages but not Manage Roles: refused before anything.
    assert (await click(world, run_id, member_id=MOD)).reason_code == "member_perms"
    world.guild.get_member(MOD)._keys = ("manage_roles",)
    assert (await click(world, run_id, member_id=MOD)).reason_code == "perms_not_held"
    assert len(world.guild.roles) == 4       # nothing recreated


async def test_undo_an_assignment_with_the_same_parameters(world):
    _, run_id = await do(world, "roles.assign", {"member_id": MEMBER, "role_id": ROLE_LOW})
    assert (await click(world, run_id)).ok
    assert world.guild.get_role(ROLE_LOW) not in world.guild.get_member(MEMBER).roles


# --------------------------------------------------------------------------- #
# Channels and overwrites
# --------------------------------------------------------------------------- #

async def test_undo_a_channel_creation_unless_someone_wrote_in_it(world):
    result, run_id = await do(world, "channels.create", {"name": "annonces-jeux",
                                                         "category_id": GAMES})
    channel_id = result.done["channel_id"]
    world.guild.get_channel(channel_id).last_message_id = 123
    assert (await click(world, run_id)).reason_code == "undo_channel_used"
    world.guild.get_channel(channel_id).last_message_id = None
    assert (await click(world, run_id)).ok and world.guild.get_channel(channel_id) is None


async def test_undo_a_channel_edit(world):
    _, run_id = await do(world, "channels.edit", {"channel_id": GENERAL, "name": "accueil",
                                                  "category_id": GAMES})
    general = world.guild.get_channel(GENERAL)
    assert general.name == "accueil" and general.category_id == GAMES
    assert (await click(world, run_id)).ok
    assert general.name == "general" and general.category_id is None


async def test_restore_a_deleted_channel_without_its_messages(world):
    general = world.guild.get_channel(GENERAL)
    general.topic = "Discussions"
    general._overwrites[world.guild.get_role(ROLE_LOW)] = discord.PermissionOverwrite(
        send_messages=False)
    _, run_id = await do(world, "channels.delete", {"channel_id": GENERAL})
    assert world.guild.get_channel(GENERAL) is None
    restored = await click(world, run_id)
    assert restored.ok, restored
    channel = world.guild.get_channel(restored.done["channel_id"])
    assert channel.name == "general" and channel.topic == "Discussions"
    assert channel.overwrites[world.guild.get_role(ROLE_LOW)].send_messages is False
    assert restored.data["note_key"] == "actions.undo_notes.messages_lost"


async def test_undo_an_overwrite_change(world):
    role = world.guild.get_role(ROLE_LOW)
    _, run_id = await do(world, "channels.set_permissions", {
        "channel_id": GENERAL, "target_id": ROLE_LOW, "deny": ["send_messages"]})
    assert (await click(world, run_id)).ok
    assert role not in world.guild.get_channel(GENERAL).overwrites
    _, second = await do(world, "channels.set_permissions", {
        "channel_id": GENERAL, "target_id": ROLE_LOW, "allow": ["embed_links"]})
    world.guild.get_channel(GENERAL)._overwrites[role] = discord.PermissionOverwrite(
        embed_links=True, attach_files=True)                       # changed by hand
    assert (await click(world, second)).reason_code == "undo_changed_since"


async def test_undo_a_pin(world):
    channel = world.guild.get_channel(GENERAL)
    channel.messages[42] = Message(channel, 42, "Tournoi", world.guild.get_member(MEMBER))
    _, run_id = await do(world, "messages.pin", {"message_id": 42}, member_id=MOD)
    assert (await click(world, run_id, member_id=MOD)).ok and not channel.messages[42].pinned


# --------------------------------------------------------------------------- #
# What cannot be undone
# --------------------------------------------------------------------------- #

async def test_a_member_without_the_rights_cannot_undo(world):
    _, run_id = await do(world, "roles.create", {"name": "Tournoi"})
    refused = await click(world, run_id, member_id=MEMBER)
    assert refused.reason_code == "member_perms"
    # Refused: the lock is released, the right person may still undo it.
    assert (await click(world, run_id)).ok


async def test_announcements_and_failed_runs_are_not_undoable(world):
    _, run_id = await do(world, "messages.announce", {"text": "Salut"})
    assert (await click(world, run_id)).reason_code == "undo_not_supported"
    refused = await runner.run("roles.create", ctx_for(world.bot, world.guild, MEMBER),
                               {"name": "x"})
    assert refused.status == "refused"
    await drain(world.bot)
    refused_id = world.bot.db.actions.runs[-1]["id"]
    assert (await click(world, refused_id)).reason_code == "undo_not_done"
    assert (await click(world, 999)).reason_code == "undo_unknown"


async def test_one_undo_per_run_and_no_undo_of_an_undo(world):
    _, run_id = await do(world, "roles.assign", {"member_id": MEMBER, "role_id": ROLE_LOW})
    assert (await click(world, run_id)).ok
    (undo_row,) = [r for r in world.bot.db.actions.runs if r.get("undo_of") == run_id]
    await world.bot.redis.delete(undo.lock_key(run_id))          # the lock long expired
    assert (await click(world, run_id)).reason_code == "undo_already"
    assert (await click(world, undo_row["id"])).reason_code == "undo_of_undo"


async def test_the_undo_window_is_24_hours(world):
    _, run_id = await do(world, "roles.create", {"name": "Tournoi"})
    row = world.bot.db.actions._get(run_id)
    row["created_at"] = datetime.now(timezone.utc) - timedelta(hours=25)
    expired = await click(world, run_id)
    assert expired.reason_code == "undo_expired" and expired.reason_vars["hours"] == 24
    assert undo.UNDO_WINDOW_S == 24 * 3600


async def test_a_run_from_another_server_is_unknown(world):
    _, run_id = await do(world, "roles.create", {"name": "Tournoi"})
    world.bot.db.actions._get(run_id)["guild_id"] = 12345
    assert (await click(world, run_id)).reason_code == "undo_unknown"


async def test_a_snapshot_too_large_cannot_be_undone(world):
    _, run_id = await do(world, "roles.delete", {"role_id": ROLE_LOW})
    world.bot.db.actions._get(run_id)["snapshot"] = {"too_large": True}
    assert (await click(world, run_id)).reason_code == "undo_no_snapshot"


async def test_two_clicks_never_undo_twice(world):
    _, run_id = await do(world, "roles.delete", {"role_id": ROLE_LOW})
    await world.bot.redis.set(undo.lock_key(run_id), "1", nx=True, ex=60)
    assert (await click(world, run_id)).reason_code == "undo_in_progress"
    world.bot.redis = None
    assert (await click(world, run_id)).reason_code == "undo_unavailable"   # fail-closed
    assert len(world.guild.roles) == 4


async def test_a_shade_never_undoes(world):
    _, run_id = await do(world, "roles.create", {"name": "Tournoi"})
    ctx = ctx_for(world.bot, world.guild, ADMIN, surface="shade")
    result = await runner.run("actions.undo", ctx, {"run_id": run_id})
    assert result.status == "refused"
    for action_id in ("actions.undo", "roles.undo_create", "channels.restore"):
        assert "shade" not in registry.get(action_id).surfaces


async def test_an_inverse_cannot_be_called_on_its_own_with_any_run(world):
    _, run_id = await do(world, "roles.create", {"name": "Tournoi"})
    # channels.restore on a roles.create run: unknown, nothing trusted.
    ctx = ctx_for(world.bot, world.guild, ADMIN)
    assert (await runner.run("channels.restore", ctx, {"run_id": run_id})).reason_code == \
        "undo_unknown"


# --------------------------------------------------------------------------- #
# Module config (P2-03 snapshots)
# --------------------------------------------------------------------------- #

async def test_undo_a_module_config_change():
    from tests.actions.config_fakes import ctx_for as config_ctx
    from tests.actions.config_fakes import drain as config_drain
    from tests.actions.config_fakes import make_bot as config_bot
    from tests.actions.config_fakes import run_confirmed
    from tests.actions.test_module_config_actions import STORED

    bot = config_bot({"starboard": copy.deepcopy(STORED["starboard"])})
    assert (await run_confirmed("starboard.configure", config_ctx(bot), {"reaction_count": 7})).ok
    await config_drain(bot)
    run_id = bot.db.actions.runs[-1]["id"]
    button = config_ctx(bot, surface="button")
    undone = await runner.run("actions.undo", button, {"run_id": run_id})
    assert undone.ok, undone
    assert bot.db.modules["starboard"]["reaction_count"] == STORED["starboard"]["reaction_count"]
    await config_drain(bot)
    # Changed since (the /config panel): never overwritten by an undo.
    assert (await run_confirmed("starboard.configure", config_ctx(bot), {"reaction_count": 5})).ok
    await config_drain(bot)
    second = bot.db.actions.runs[-1]["id"]
    bot.db.modules["starboard"] = {**bot.db.modules["starboard"], "reaction_count": 9}
    refused = await runner.run("actions.undo", button, {"run_id": second})
    assert refused.reason_code == "undo_changed_since"


async def test_undo_a_module_state_change():
    from tests.actions.config_fakes import ctx_for as config_ctx
    from tests.actions.config_fakes import drain as config_drain
    from tests.actions.config_fakes import make_bot as config_bot
    from tests.actions.config_fakes import run_confirmed
    from tests.actions.test_module_config_actions import STORED

    bot = config_bot({"starboard": copy.deepcopy(STORED["starboard"])})
    await bot.module_manager.load_guild_modules(bot.guild.id)
    assert (await run_confirmed("starboard.set_state", config_ctx(bot), {"state": "paused"})).ok
    await config_drain(bot)
    run_id = bot.db.actions.runs[-1]["id"]
    undone = await runner.run("actions.undo", config_ctx(bot, surface="button"),
                              {"run_id": run_id})
    assert undone.ok, undone
    assert bot.db.modules["starboard"].get("state", "active") == "active"


# --------------------------------------------------------------------------- #
# The button, the log, the dispatcher
# --------------------------------------------------------------------------- #

def test_the_undo_button_is_a_registered_persistent_item():
    from utils import shades_views

    assert shades_views.UndoButton in shades_views.DYNAMIC_ITEMS
    view = shades_views.undo_carrier(1234, locale="fr")
    assert view.timeout is None and view.is_persistent()
    (button,) = view.children
    assert button.custom_id == "moddy:shades:undo:1234"
    assert re.fullmatch(shades_views.UndoButton.__discord_ui_compiled_template__,
                        button.custom_id)


async def test_the_button_runs_the_undo_for_whoever_clicked(world):
    from utils import shades_views

    _, run_id = await do(world, "roles.create", {"name": "Tournoi"})
    sent = []
    interaction = SimpleNamespace(
        guild=world.guild, client=world.bot, channel=world.guild.get_channel(GENERAL),
        user=SimpleNamespace(id=MEMBER), locale="fr", guild_locale="fr",
        response=SimpleNamespace(defer=AsyncMock()),
        edit_original_response=AsyncMock(),
        followup=SimpleNamespace(send=AsyncMock(side_effect=lambda **kw: sent.append(kw))))
    await shades_views.handle_undo(interaction, run_id)
    interaction.edit_original_response.assert_not_called()       # refused: the button stays
    assert sent and sent[-1]["ephemeral"] is True
    interaction.user = SimpleNamespace(id=ADMIN)
    await shades_views.handle_undo(interaction, run_id)
    interaction.edit_original_response.assert_awaited_once_with(view=None)


async def test_an_undoable_shade_run_puts_the_button_under_its_log(monkeypatch):
    from serverlogs.listeners import shades as shade_logs

    entries = []

    class Entry:
        locale = "fr"
        view_factory = None
        subject_id = None

        def line(self, *args):
            entries.append(args)

        def block(self, *args):
            entries.append(args)

    entry = Entry()

    class Service:
        async def open(self, guild, event):
            return entry

        async def emit(self, e):
            entries.append(("emitted", e))

    bot = SimpleNamespace(get_cog=lambda name: SimpleNamespace(service=Service()))
    for name in ("emit", "send", "dispatch", "publish"):
        setattr(Service, name, Service.emit)
    await shade_logs.log_action_run(bot, SimpleNamespace(id=1), action_id="roles.create",
                                    shade="moddy", requester_id=10, run_id=77, undoable=True)
    assert ("run", "`77`") in entries and entry.view_factory is not None
    view = entry.view_factory()
    assert view.children[0].custom_id == "moddy:shades:undo:77"
    plain = Entry()
    shade_logs._with_undo(plain, 78, False)
    assert plain.view_factory is None


async def test_a_log_with_a_button_is_sent_alone_with_its_view():
    import asyncio

    from serverlogs.dispatcher import LogDispatcher

    sent = []

    class _Channel:
        id = 1
        guild = None

        async def send(self, **kwargs):
            sent.append(kwargs)

    bot = SimpleNamespace(get_channel=lambda _id: _Channel(), user=None)
    dispatcher = LogDispatcher(bot)
    dispatcher._webhooks[1] = None
    marker = object()
    dispatcher.enqueue(1, discord.Embed(title="a"))
    dispatcher.enqueue(1, discord.Embed(title="b"), view=marker)
    dispatcher.enqueue(1, discord.Embed(title="c"))
    await asyncio.sleep(1.2)
    await dispatcher.close()
    with_view = [call for call in sent if call.get("view") is marker]
    assert len(with_view) == 1 and len(with_view[0]["embeds"]) == 1
    assert with_view[0]["embeds"][0].title == "b"
    assert sum(len(call["embeds"]) for call in sent) == 3
