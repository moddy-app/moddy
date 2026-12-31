"""Moderation typed only (``!unban``, ``!note``…) and the moderation.* actions."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import cogs.text_moderation as tm
from actions import guard, registry
from actions.adapters.text import catalogue
from actions.spec import ActionContext, ActionResult, Actor
from core.textcmd import parsing
from tests.actions.fakes import FakeActionsRepo, Role
from tests.text_fakes import (
    BOT, GUILD, FakeBot, load, make_channel, make_click, make_guild, make_member, make_message, run, texts,
)
from utils.sanction_cards import sanction_confirmation
from utils.text_moderation_views import done_card, refusal_card

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
TARGET, ABSENT = 222222222222222222, 444444444444444444
ACTIONS = ("warn", "ban", "kick", "timeout", "unban", "untempban", "untimeout", "unwarn", "cases_view",
           "case_comment", "case_proof_add", "case_proof_remove")
TEXT_ONLY = ("unban", "unmute", "unwarn", "caselist", "note", "proof", "delproof")
MOD = discord.Permissions(
    ban_members=True, kick_members=True, moderate_members=True, manage_messages=True,
    view_channel=True, send_messages=True, read_message_history=True,
    use_application_commands=True)


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    async def locale(bot, guild):
        return "en-US"

    dm = AsyncMock()
    monkeypatch.setattr(tm, "guild_locale", locale)
    monkeypatch.setattr("cogs.moderation_commands._guild_locale", locale)
    monkeypatch.setattr("cogs.moderation_commands._send_sanction_dm", dm)
    return dm


class OrderedRole(Role):
    def __le__(self, other):
        return self.position <= other.position


@pytest.fixture
def world():
    bot = run(load(FakeBot(), "cogs.text_moderation", "cogs.moderation_commands",
                   "cogs.cases_server"))
    guild = make_guild(bot)
    bot.db = SimpleNamespace(
        actions=FakeActionsRepo(), add_event=AsyncMock(), get_user=AsyncMock(return_value=None),
        get_case_by_reference=AsyncMock(return_value=None), get_case_by_id=AsyncMock(),
        search_cases=AsyncMock(return_value=[]), count_cases=AsyncMock(return_value=0),
        revoke_sanction=AsyncMock(return_value=True),
        remove_case_evidence=AsyncMock(return_value=0),
        list_active_bans=AsyncMock(return_value=[]))
    bot.expirations = SimpleNamespace(notify_ban_lifted=AsyncMock(return_value=True))
    bot.cases = SimpleNamespace(
        record_sanction=AsyncMock(return_value={"id": "1", "reference": "ABC234"}),
        revoke_sanction=AsyncMock(return_value=1))
    tasks = []
    bot.spawn = lambda coro, name=None: tasks.append(coro)
    bot.fetch_user = AsyncMock(side_effect=lambda uid: SimpleNamespace(
        id=uid, name="gone", mention=f"<@{uid}>"))
    guild.unban, guild.fetch_ban = AsyncMock(), AsyncMock()
    target = make_member(guild, TARGET, position=1, name="target")
    target.is_timed_out.return_value = False
    mod = make_member(guild, position=10, permissions=MOD, name="mod")
    for member in (target, mod, guild.me):
        member.top_role = OrderedRole(member.id, member.top_role)
    return SimpleNamespace(
        bot=bot, guild=guild, channel=make_channel(guild), target=target, mod=mod, tasks=tasks)


def say(world, line, **kwargs) -> str:
    world.bot.text_commands._recent.clear()
    before = len(world.channel.sent)

    async def go():
        await world.bot.text_commands.handle(
            make_message(world.mod, world.channel, line, **kwargs))
        while world.tasks:  # the audit rows
            await world.tasks.pop(0)

    run(go())
    return "\n".join(texts(s.kwargs["view"]) for s in world.channel.sent[before:])


def _case(*, scope=GUILD, sanctions=()):
    return {"case": {"id": "11111111-1111-1111-1111-111111111111", "reference": "ABC234",
                     "subject_id": str(TARGET), "scope_type": "discord_guild",
                     "scope_id": str(scope)},
            "sanctions": list(sanctions), "events": []}


def test_references_and_links():
    assert parsing.reference("#abc234") == "ABC234" and parsing.reference("nope") is None
    assert parsing.url("<https://x.y/a.png>") == "https://x.y/a.png"
    assert parsing.url("javascript:alert(1)") is None
    assert parsing.split_first(" a  b c ") == ("a", "b c")


@pytest.mark.parametrize("name", ACTIONS)
def test_every_action_needs_its_permissions_from_the_member_and_from_moddy(name, world):
    registry.load()
    spec = registry.get(f"moderation.{name}")
    assert spec.member_perms and "shade" not in spec.surfaces

    def refusal(member_perms, bot_perms):
        member = make_member(world.guild, position=10, permissions=member_perms)
        world.guild.me.guild_permissions = bot_perms
        ctx = ActionContext(bot=world.bot, guild=world.guild, channel=world.channel,
                            actor=Actor(surface="text", member=member, user_id=member.id))
        result = guard.check_static(spec, ctx)
        return None if result is None else result.reason_code

    everything, nothing = discord.Permissions.all(), discord.Permissions.none()
    assert refusal(everything, everything) is None
    assert refusal(nothing, everything) == "member_perms"
    if spec.bot_perms:
        assert refusal(everything, nothing) == "bot_perms"


def test_the_text_only_commands_are_not_published(world):
    published = {c.name for c in world.bot.tree.get_commands()}
    assert not published & set(TEXT_ONLY)
    for name in TEXT_ONLY:
        assert catalogue.resolve(world.bot, [name], "en-US") is not None, name


@pytest.mark.parametrize("alias", ["bannir", "expulser", "exclure", "avertir", "dossier",
                                   "historique", "deban", "untimeout", "preuve", "commenter"])
def test_the_old_aliases_still_answer(world, alias):
    assert catalogue.resolve(world.bot, [alias], "en-US") is not None


def test_a_member_without_permission_is_refused(world):
    world.mod.guild_permissions = discord.Permissions(
        view_channel=True, send_messages=True, use_application_commands=True)
    assert say(world, f"!unban {ABSENT}")
    world.guild.unban.assert_not_called()


def test_unban_lifts_and_closes_the_case(world):
    world.guild.fetch_ban.return_value = SimpleNamespace(user=SimpleNamespace(id=ABSENT))
    assert f"<@{ABSENT}> **unbanned**" in say(world, f"!unban {ABSENT} sorry")
    world.guild.unban.assert_awaited_once()
    assert world.bot.cases.revoke_sanction.call_args.kwargs["action"] == "ban"
    assert (GUILD, ABSENT, "unban") in world.bot._moddy_initiated_sanctions


def test_unban_of_someone_not_banned(world):
    world.guild.fetch_ban.side_effect = discord.NotFound(
        MagicMock(status=404, reason="x"), "unknown ban")
    assert "not banned" in say(world, f"!unban {ABSENT}")
    world.guild.unban.assert_not_called()


def _temp_banned(world, *, expires_at=datetime(2027, 1, 1)):
    """ABSENT is banned on Discord and holds one ban sanction on the server."""
    world.guild.fetch_ban.return_value = SimpleNamespace(user=SimpleNamespace(id=ABSENT))
    world.bot.db.list_active_bans.return_value = [
        {"subject_id": str(ABSENT), "reference": "ABC234", "expires_at": expires_at}]


@pytest.mark.parametrize("name", ["untempban", "detempban"])
def test_untempban_lifts_revokes_and_tells_the_member(world, name):
    _temp_banned(world)
    answer = say(world, f"!{name} {ABSENT} good behaviour")
    assert f"<@{ABSENT}> **unbanned**" in answer and "ABC234" in answer
    assert "direct message" not in answer
    world.guild.unban.assert_awaited_once()
    assert world.bot.cases.revoke_sanction.call_args.kwargs["action"] == "ban"
    assert (GUILD, ABSENT, "unban") in world.bot._moddy_initiated_sanctions
    told = world.bot.expirations.notify_ban_lifted.await_args.kwargs
    assert told == {"reference": "ABC234", "reason": "good behaviour", "moderator_id": world.mod.id}


@pytest.mark.parametrize("banned,bans,expected", [
    (True, [None], "This ban is permanent"),
    (True, [], "no temporary ban"),
    (False, [], "not banned"),
])
def test_untempban_only_lifts_a_temporary_ban(world, banned, bans, expected):
    _temp_banned(world, expires_at=None)
    if not bans:
        world.bot.db.list_active_bans.return_value = []
    if not banned:
        world.guild.fetch_ban.side_effect = discord.NotFound(
            MagicMock(status=404, reason="x"), "unknown ban")
    assert expected in say(world, f"!untempban {ABSENT}")
    world.guild.unban.assert_not_called()
    world.bot.cases.revoke_sanction.assert_not_called()


def test_untempban_says_when_the_member_could_not_be_told(world):
    _temp_banned(world)
    world.bot.expirations.notify_ban_lifted.return_value = False
    answer = say(world, f"!untempban {ABSENT}")
    assert "**unbanned**" in answer and "send them an invite" in answer


def test_untempban_refused_by_discord_changes_nothing(world):
    _temp_banned(world)
    world.guild.unban.side_effect = discord.Forbidden(MagicMock(status=403, reason="x"), "no")
    assert "**unbanned**" not in say(world, f"!untempban {ABSENT}")
    assert world.bot.db.actions.runs[-1]["status"] == "failed"
    world.bot.cases.revoke_sanction.assert_not_called()
    world.bot.expirations.notify_ban_lifted.assert_not_called()


@pytest.mark.parametrize("still_banned", [True, False])
def test_a_temporary_ban_drops_the_sanctions_of_an_unseen_unban(world, still_banned):
    from services.sanction_service import drop_stale_bans

    if not still_banned:
        world.guild.fetch_ban.side_effect = discord.NotFound(
            MagicMock(status=404, reason="x"), "unknown ban")
    run(drop_stale_bans(world.bot, world.guild, ABSENT))
    assert world.bot.cases.revoke_sanction.await_count == (0 if still_banned else 1)


@pytest.mark.parametrize("line,dropped", [("!ban {id} 7d scams", True), ("!ban {id} scams", False)])
def test_only_a_temporary_ban_looks_for_stale_sanctions(world, monkeypatch, line, dropped):
    drop = AsyncMock()
    monkeypatch.setattr("services.sanction_service.drop_stale_bans", drop)
    world.guild.ban = AsyncMock()
    say(world, line.format(id=ABSENT))
    assert drop.await_count == (1 if dropped else 0)


def test_unmute(world):
    assert "not timed out" in say(world, f"!unmute {TARGET}")
    world.target.is_timed_out.return_value = True
    assert f"<@{TARGET}> **unmuted**" in say(world, f"!unmute <@{TARGET}>")
    assert world.target.timeout.call_args.args == (None,)


def test_unwarn_removes_the_latest_warning(world):
    old = {"id": 1, "action": "warn", "status": "active", "created_at": datetime(2026, 1, 1)}
    new = {"id": 2, "action": "warn", "status": "active", "created_at": datetime(2026, 6, 1)}
    world.bot.db.search_cases.return_value = [{"id": "c"}]
    world.bot.db.get_case_by_id.return_value = _case(sanctions=[old, new])
    assert "one warning less" in say(world, f"!unwarn {TARGET} appeal accepted")
    assert world.bot.db.revoke_sanction.call_args.args[0] == 2


def test_note_and_proof(world):
    world.bot.db.get_case_by_reference.return_value = _case()
    assert "**Comment added**" in say(world, "!note #abc234 seen twice")
    assert world.bot.db.add_event.await_args.args[1] == "comment"
    assert "seen twice" not in str(world.bot.db.actions.runs[-1]["params"])
    assert "**added**" in say(world, "!proof ABC234 https://example.com/p.png")
    assert world.bot.db.add_event.await_args.args[1] == "evidence"
    assert "Invalid link" in say(world, "!proof ABC234 ftp://nope")
    world.bot.db.remove_case_evidence.return_value = 2
    assert "**removed**" in say(world, "!delproof ABC234")


def test_a_case_of_another_server_cannot_be_touched(world):
    world.bot.db.get_case_by_reference.return_value = _case(scope=12345)
    for line in ("!note ABC234 hello", "!proof ABC234 https://x.y/z", "!delproof ABC234"):
        assert "does not exist on this server" in say(world, line)
    world.bot.db.add_event.assert_not_called()
    world.bot.db.remove_case_evidence.assert_not_called()


@pytest.mark.parametrize("line", ["!ban {id} 7d scams", "!warn {id} scams"])
def test_someone_who_left_can_be_sanctioned_and_files_are_proofs(world, monkeypatch, line):
    attach = AsyncMock()
    monkeypatch.setattr("services.sanction_service.attach_evidence", attach)
    proof = SimpleNamespace(url="https://x.y/p.png", filename="p.png")
    say(world, line.format(id=ABSENT), attachments=[proof])
    assert world.bot.cases.record_sanction.call_args.kwargs["subject_id"] == ABSENT
    assert attach.await_args.args[3] == [proof]


def test_every_refusal_and_card_has_its_texts():
    for locale in LOCALES:
        someone = SimpleNamespace(id=TARGET)
        views = [sanction_confirmation(a, [{"user": someone, "case": None}], "r", None, locale)
                 for a in ("ban", "kick", "mute", "warn")]
        views += [done_card(k, user_id=TARGET, locale=locale, reason="r", reference="ABC234")
                  for k in ("unban", "unmute", "unwarn")]
        views += [done_card(k, locale=locale, reference="ABC234", count=1)
                  for k in ("note", "proof", "delproof")]
        for code in ("member_perms", "bot_perms"):
            views.append(refusal_card(ActionResult.refused(code, permissions=["ban_members"]),
                                      "moderation.ban", locale))
        for code in ("target_owner", "target_self", "target_bot", "target_unknown",
                     "hierarchy_member", "hierarchy_bot", "not_banned", "not_timed_out",
                     "no_warning", "no_proof"):
            views.append(refusal_card(ActionResult.refused(code, param="user_id"),
                                      "moderation.ban", locale))
        for view in views:
            for text in texts(view):
                assert "[commands." not in text and "[actions." not in text, (locale, text)


# "Edit case", under a sanction typed without one

def _click(world, member, view):
    click = make_click(world.bot, member, world.channel)
    click.message = SimpleNamespace(
        components=[discord.components._component_factory(c) for c in view.to_components()])
    return click


def _edit(world, action="ban", reference="ABC234", dm=77, reason="line 1\nline 2", duration="",
          files=()):
    from utils.sanction_edit_views import EditSanctionButton, EditSanctionModal

    button = EditSanctionButton(action, TARGET, reference, dm)
    case = {"reference": reference} if reference else None
    view = sanction_confirmation(action, [{"user": SimpleNamespace(id=TARGET), "case": case}],
                                 "No reason specified", None, "en-US", button=button)
    click = _click(world, world.mod, view)

    async def go():
        modal = EditSanctionModal(button, "No reason specified", "en-US")
        modal.reason.component._value = reason
        if modal.duration:
            modal.duration.component._value = duration
        if modal.proofs:
            modal.proofs.component._values = list(files)
        await modal.on_submit(click)
        while world.tasks:
            await world.tasks.pop(0)

    run(go())
    return click


def test_editing_the_reason_changes_the_case_the_dm_and_the_card(world):
    from cogs.error_handler import BaseView
    from discord import ui

    dm_view = BaseView()
    dm_view.add_item(ui.Container(ui.TextDisplay(
        "### T\n> **Raison :** No reason specified\n> **By:** x\n> **Ends:** y\n> **Case:** z\n-# sent")))
    dm_view.add_item(ui.ActionRow(ui.Button(label="Appeal", url="https://x.y")))
    message = SimpleNamespace(edit=AsyncMock(), components=[
        discord.components._component_factory(c) for c in dm_view.to_components()])
    channel = SimpleNamespace(fetch_message=AsyncMock(return_value=message))
    world.bot.fetch_user = AsyncMock(return_value=SimpleNamespace(id=TARGET, dm_channel=channel))
    world.bot.get_user = lambda uid: None
    world.bot.notifications = SimpleNamespace(
        record=AsyncMock(return_value={"id": 1}), mark_delivered=AsyncMock(), mark_failed=AsyncMock())
    world.bot.db.get_case_by_reference.return_value = _case()
    world.bot.db.update_case_reason = AsyncMock(return_value=True)

    click = _edit(world)
    assert world.bot.db.update_case_reason.await_args.args[1] == "line 1\nline 2"
    card = click.edit_original_response.await_args.kwargs["view"]
    assert "**Reason:** line 1\nline 2\n> **Duration" in texts(card) and "ABC234" in texts(card)
    assert any(getattr(i, "custom_id", None) for i in card.walk_children())  # still editable
    sent = message.edit.await_args.kwargs["view"]
    assert texts(sent) == ("### T\n> **Raison :** line 1\nline 2\n> **By:** x\n> **Ends:** y\n"
                           "> **Case:** z\n-# sent")
    assert any(getattr(i, "url", None) for i in sent.walk_children())
    recorded = world.bot.notifications.record.await_args.kwargs["content"]
    assert "line 2" in recorded.body and recorded.title == "T"
    world.bot.notifications.mark_delivered.assert_awaited_once()

    # Edited again from the edited card: a reason of several lines leaves nothing behind.
    from utils.sanction_cards import edited, reason_of
    assert reason_of(texts(card), 2) == "line 1\nline 2"
    assert "line" not in edited(texts(card), 2, reason="short")


def test_a_kick_has_no_case_and_a_lost_dm_does_not_stop_the_edit(world):
    world.bot.get_user = lambda uid: None
    world.bot.fetch_user = AsyncMock(side_effect=RuntimeError("down"))
    click = _edit(world, "kick", None, reason="pub")
    assert "**Reason:** pub" in texts(click.edit_original_response.await_args.kwargs["view"])


@pytest.mark.parametrize("action, missing", [
    ("ban", "ban_members"), ("kick", "kick_members"),
    ("mute", "moderate_members"), ("warn", "moderate_members")])
def test_editing_a_reason_needs_the_permission_of_the_sanction(world, action, missing):
    rights = discord.Permissions(MOD.value)
    setattr(rights, missing, False)
    world.mod.guild_permissions = rights
    world.bot.db.get_case_by_reference.return_value = _case()
    world.bot.db.update_case_reason = AsyncMock()
    click = _edit(world, action)
    world.bot.db.update_case_reason.assert_not_awaited()
    click.edit_original_response.assert_not_awaited()
    click.followup.send.assert_awaited_once()


def test_the_reason_of_another_servers_case_cannot_be_edited(world):
    world.bot.db.get_case_by_reference.return_value = _case(scope=12345)
    world.bot.db.update_case_reason = AsyncMock()
    click = _edit(world)
    world.bot.db.update_case_reason.assert_not_awaited()
    click.edit_original_response.assert_not_awaited()


def _active(action):
    return _case(sanctions=[{"id": "s1", "action": action, "status": "active"}])


@pytest.fixture
def editable(world, monkeypatch):
    async def locale(bot, guild):
        return "en-US"

    monkeypatch.setattr("utils.guild_language.guild_locale", locale)
    world.bot.db.update_case_reason = AsyncMock(return_value=True)
    world.bot.db.set_sanction_expiry = AsyncMock(return_value=True)
    monkeypatch.setattr("services.sanction_service.update_dm", AsyncMock(return_value=True))
    return world


@pytest.mark.parametrize("action", ["ban", "mute"])
def test_editing_the_duration_and_the_proofs(editable, monkeypatch, action):
    from services import sanction_service

    world, attach = editable, AsyncMock(return_value=1)
    monkeypatch.setattr(sanction_service, "attach_evidence", attach)
    world.bot.db.get_case_by_reference.return_value = _active(action)
    click = _edit(world, action, reason="", duration="2h", files=["proof"])
    sanction, end = world.bot.db.set_sanction_expiry.await_args.args
    assert sanction == "s1" and 7100 < (end - discord.utils.utcnow()).total_seconds() <= 7200
    assert world.target.timeout.await_count == (action == "mute")
    world.bot.db.update_case_reason.assert_not_awaited()  # left empty: kept
    assert attach.await_args.args[3] == ["proof"]
    card = texts(click.edit_original_response.await_args.kwargs["view"])
    assert f"<t:{int(end.timestamp())}:R>" in card and "No reason specified" in card
    assert sanction_service.update_dm.await_args.kwargs["expiry"] == f"<t:{int(end.timestamp())}:R>"

    click = _edit(world, action, reason="", duration="permanent")
    assert world.bot.db.set_sanction_expiry.await_args.args == ("s1", None)
    assert "Permanent" in texts(click.edit_original_response.await_args.kwargs["view"])


def test_a_duration_that_cannot_change_changes_nothing(editable):
    world = editable
    world.bot.db.get_case_by_reference.return_value = _case()  # already lifted
    over = _edit(world, duration="2h")
    assert "already over" in texts(over.followup.send.await_args.kwargs["view"])
    bad = _edit(world, duration="soon")
    assert "Invalid duration" in texts(bad.followup.send.await_args.kwargs["view"])
    world.bot.db.get_case_by_reference.return_value = _active("mute")
    world.target.timeout = AsyncMock(
        side_effect=discord.Forbidden(SimpleNamespace(status=403, reason=""), "no"))
    refused = _edit(world, "mute", duration="2h")
    world.target.top_role = OrderedRole(TARGET, 50)
    above = _edit(world, "ban", duration="2h")
    for click in (over, bad, refused, above):
        click.followup.send.assert_awaited_once()
        click.edit_original_response.assert_not_awaited()
    world.bot.db.set_sanction_expiry.assert_not_awaited()
    world.bot.db.update_case_reason.assert_not_awaited()
