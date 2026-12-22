"""Sanction appeals: who may appeal, the appeal page, the decision, the DMs.

See docs/features/SANCTION_APPEALS.md. The database and Discord are stand-ins;
the module, the service, the actions, the Guard and the cards are real.
"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from actions import guard, registry, runner
from actions.spec import ActionContext, Actor, Risk
from modules.sanction_appeals import COOLDOWN, SanctionAppealsModule, normalize_sections
from services import sanction_service
from services.sanction_appeal_service import (
    SanctionAppealService, active_sanction, appeal_url, clean_answers, form_version,
)
from tests.actions.fakes import FakeActionsRepo
from utils import sanction_appeal_views as views
from utils.i18n import t

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
GUILD, FORUM, MEMBER, MOD, ROLE = 900, 111111111111111111, 20, 10, 444
CASE = uuid.uuid4()

CONFIG = {
    "forum_channel_id": FORUM,
    "sections": [{"title": "Your sanction", "questions": ["What happened?", "Why?"]},
                 {"title": "Next", "questions": ["Why lift it?"]}],
    "reviewer_role_ids": [ROLE], "ping_role_ids": [ROLE], "sanction_types": ["ban", "warn"],
}


ANSWERS = [["I spammed", "No reason"], ["Never again"]]


def now():
    return datetime.now(timezone.utc)


def forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")


def not_found():
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Ban")


def texts(view) -> str:
    return "\n".join(i.content for i in view.walk_children()
                     if isinstance(i, discord.ui.TextDisplay))


def custom_ids(view):
    return [i.custom_id for i in view.walk_children() if getattr(i, "custom_id", None)]


class Repo:
    """``bot.db`` for the appeals, one case and its sanctions."""

    def __init__(self, action="ban", subject=MEMBER):
        self.appeals = {}
        self.events = []
        self.revoked_ids = []
        self.actions = FakeActionsRepo()
        self.case = {
            "case": {"id": CASE, "type": "guild", "scope_id": str(GUILD),
                     "subject_id": str(subject), "reference": "A1B2C3", "reason": "Spam"},
            "sanctions": [{"id": uuid.uuid4(), "action": action, "status": "active",
                           "expires_at": None, "issued_by_type": "discord_user",
                           "issued_by_id": str(MOD), "created_at": now()}],
        }

    async def get_case_by_reference(self, ref):
        return copy.deepcopy(self.case) if ref == "A1B2C3" else None

    async def get_case_by_id(self, case_id):
        return copy.deepcopy(self.case)

    async def list_subject_cases(self, subject_type, subject_id, limit=25, **_):
        row = self.case["case"]
        return [copy.deepcopy(row)] if str(subject_id) == row["subject_id"] else []

    async def set_sanction_appeal_invite(self, appeal_id, invite_url):
        self.appeals[str(appeal_id)]["form"]["invite_url"] = invite_url

    async def get_user(self, user_id):
        return {"attributes": {}, "data": {}}

    async def add_event(self, case_id, kind, **kwargs):
        self.events.append((case_id, kind, kwargs))

    async def revoke_sanction(self, sanction_id, by_type, by_id):
        self.revoked_ids.append(sanction_id)

    async def create_sanction_appeal(self, *, case_id, sanction_id, guild_id, user_id, form):
        if any(a["case_id"] == case_id and a["status"] in ("draft", "pending")
               for a in self.appeals.values()):
            return None
        row = {"id": str(uuid.uuid4()), "case_id": case_id, "sanction_id": sanction_id,
               "guild_id": guild_id, "user_id": user_id, "status": "draft",
               "form": copy.deepcopy(form), "thread_id": None, "message_id": None,
               "decided_by": None, "decision_reason": None, "next_appeal_at": None,
               "decided_at": None, "reminder_sent": False, "created_at": now()}
        self.appeals[row["id"]] = row
        return copy.deepcopy(row)

    async def get_sanction_appeal(self, appeal_id):
        return copy.deepcopy(self.appeals.get(str(appeal_id)))

    async def get_latest_sanction_appeal(self, case_id):
        rows = [a for a in self.appeals.values() if a["case_id"] == case_id]
        return copy.deepcopy(rows[-1]) if rows else None

    async def delete_sanction_appeal_draft(self, appeal_id):
        self.appeals.pop(str(appeal_id), None)

    async def set_sanction_appeal_status(self, appeal_id, *, expected, status, decided_by=None,
                                         decision_reason=None, next_appeal_at=None):
        row = self.appeals.get(str(appeal_id))
        if row is None or row["status"] != expected:
            return None
        row.update(status=status, decided_by=decided_by, decision_reason=decision_reason,
                   next_appeal_at=next_appeal_at,
                   decided_at=now() if status in ("accepted", "refused") else None)
        return copy.deepcopy(row)

    async def set_sanction_appeal_post(self, appeal_id, *, thread_id, message_id):
        self.appeals[str(appeal_id)].update(thread_id=thread_id, message_id=message_id)

    async def list_due_appeal_reminders(self, limit=50):
        return [copy.deepcopy(a) for a in self.appeals.values()
                if a["status"] == "refused" and not a["reminder_sent"]
                and a["next_appeal_at"] <= now()]

    async def mark_appeal_reminder_sent(self, appeal_id):
        self.appeals[str(appeal_id)]["reminder_sent"] = True


def member(member_id, *, keys=(), roles=()):
    permissions = discord.Permissions.none()
    for key in keys:
        setattr(permissions, key, True)
    return SimpleNamespace(id=member_id, name=f"user{member_id}", global_name="Camille",
                           guild_permissions=permissions,
                           roles=[SimpleNamespace(id=r) for r in roles],
                           public_flags=SimpleNamespace(value=0))


class World:
    """A server, its module and a bot wired to the fake database."""

    def __init__(self, action="ban", config=None):
        self.db = Repo(action)
        self.thread = MagicMock(id=5000, archived=False)
        self.thread.send = AsyncMock()
        self.post = MagicMock()
        self.post.edit = AsyncMock()
        self.thread.get_partial_message.return_value = self.post

        self.forum = MagicMock(spec=discord.ForumChannel)
        self.forum.flags = SimpleNamespace(require_tag=False)
        self.forum.available_tags = []
        self.forum.create_thread = AsyncMock(return_value=SimpleNamespace(
            thread=self.thread, message=SimpleNamespace(id=6000)))

        self.guild = SimpleNamespace(
            id=GUILD, name="Moddev", me=member(99, keys=("ban_members", "moderate_members")),
            get_channel=lambda cid: self.forum if cid == FORUM else None,
            get_thread=lambda tid: self.thread, get_member=lambda mid: None,
            unban=AsyncMock())

        self.module = SanctionAppealsModule(None, GUILD)
        self.config = copy.deepcopy(config or CONFIG)

        self.delivered = True
        self.send_dm = AsyncMock(side_effect=lambda *a, **k: SimpleNamespace(
            delivered=self.delivered, message=None))
        self.cases = SimpleNamespace(revoke_sanction=AsyncMock())
        manager = SimpleNamespace(
            active_modules={GUILD: {"sanction_appeals": self.module}},
            get_module_instance=AsyncMock(
                side_effect=lambda gid, mid: self.module if gid == GUILD else None))
        self.bot = SimpleNamespace(
            db=self.db, module_manager=manager, cases=self.cases,
            notifications=SimpleNamespace(send_dm=self.send_dm),
            get_guild=lambda gid: self.guild if gid == GUILD else None,
            get_user=lambda uid: member(uid), fetch_user=AsyncMock(), spawn=None)
        self.tasks = []
        self.bot.spawn = lambda coro, name=None: self.tasks.append(coro)
        self.service = SanctionAppealService(self.bot)
        self.bot.sanction_appeals = self.service
        self.moderator = member(MOD, keys=("ban_members",))
        self.user = member(MEMBER)

    async def load(self):
        await self.module.load_config(self.config)
        return self

    def ctx(self, who, *, guild=True):
        return ActionContext(bot=self.bot, guild=self.guild if guild else None, channel=None,
                             actor=Actor(surface="button", member=who, user_id=who.id),
                             extras={"service": self.service})

    async def send(self, who=None, **changes):
        """The appeal page sends its form."""
        params = {"reference": "A1B2C3", "answers": copy.deepcopy(ANSWERS),
                  "version": form_version(self.module.sections), **changes}
        return await self.service.run_submit(GUILD, who or self.user, **params)

    async def submitted(self):
        """A pending appeal, posted in the forum."""
        result = await self.send()
        assert result == {"ok": True}, result
        return [a for a in self.db.appeals.values() if a["status"] == "pending"][-1]["id"]

    async def state(self, user_id=MEMBER):
        return await self.service.page_state(GUILD, user_id)

    async def decide(self, appeal_id, *, who=None, **params):
        return await runner.run("sanction_appeals.decide", self.ctx(who or self.moderator),
                                {"appeal_id": appeal_id, **params})

    def row(self, appeal_id):
        return self.db.appeals[appeal_id]


@pytest.fixture
async def world(monkeypatch):
    monkeypatch.setattr("services.sanction_appeal_service.create_guild_invite",
                        AsyncMock(return_value="https://discord.gg/abc"))
    monkeypatch.setattr("services.sanction_appeal_service.guild_locale",
                        AsyncMock(return_value="en-US"))
    return await World().load()


# --------------------------------------------------------------------------- #
# Module
# --------------------------------------------------------------------------- #

def test_questions_are_capped_at_five_sections_of_five():
    sections = normalize_sections(
        [{"title": "x" * 80, "questions": [f"q{i}" for i in range(9)]}] * 9)
    assert len(sections) == 5 and len(sections[0]["questions"]) == 5
    assert len(sections[0]["title"]) == 45
    assert normalize_sections([{"title": "empty", "questions": []}]) == []


async def test_the_module_needs_a_forum_and_a_question():
    for config, enabled in ((CONFIG, True), ({**CONFIG, "forum_channel_id": None}, False),
                            ({**CONFIG, "sections": []}, False)):
        module = SanctionAppealsModule(None, GUILD)
        await module.load_config(config)
        assert module.enabled is enabled


async def test_who_may_decide(world):
    assert world.module.can_decide(member(1, keys=("ban_members",)))
    assert world.module.can_decide(member(2, roles=(ROLE,)))
    assert not world.module.can_decide(member(3, keys=("manage_messages",)))


# --------------------------------------------------------------------------- #
# What the appeal page shows
# --------------------------------------------------------------------------- #

def test_the_link_names_the_server_and_the_member():
    assert appeal_url(GUILD, MEMBER) == f"https://moddy.app/appels/{GUILD}/{MEMBER}"


async def test_the_page_offers_the_form(world):
    state = await world.state()
    assert state["guild"]["name"] == "Moddev"
    (item,) = state["items"]
    assert item["state"] == "open" and item["type"] == "ban" and item["reason"] == "Spam"
    assert [s["title"] for s in state["form"]["sections"]] == ["Your sanction", "Next"]
    assert state["form"]["version"] == form_version(world.module.sections)
    json.dumps(state)  # it crosses Redis as is


async def test_someone_with_nothing_here_learns_nothing(world):
    assert await world.state(777) == {"ok": True, "guild": None, "items": [], "form": None}


async def test_no_form_without_the_module(world):
    world.module.enabled = False
    assert (await world.state())["items"] == []
    assert not await world.service.offers(GUILD, "ban")


async def test_the_button_follows_the_chosen_sanctions(world):
    assert await world.service.offers(GUILD, "ban")
    assert not await world.service.offers(GUILD, "mute")
    assert not await world.service.offers(GUILD, "kick")


async def test_a_lifted_sanction_cannot_be_appealed(world):
    world.db.case["sanctions"][0]["status"] = "revoked"
    assert (await world.state())["items"] == []
    assert (await world.send())["error"] == "sanction_over"
    assert active_sanction(world.db.case, ("ban",)) is None


async def test_a_second_appeal_waits_for_the_first(world):
    await world.submitted()
    state = await world.state()
    assert state["items"][0]["state"] == "pending" and state["form"] is None
    assert (await world.send())["error"] == "already_pending"


async def test_a_refusal_opens_again_after_a_month(world):
    appeal_id = await world.submitted()
    await world.decide(appeal_id, accept=False, reason="Too soon")
    state = await world.state()
    item = state["items"][0]
    assert item["state"] == "refused" and item["decision_reason"] == "Too soon"
    assert item["next_appeal_at"] and state["form"] is None
    assert (await world.send())["error"] == "too_soon"
    world.row(appeal_id)["next_appeal_at"] = now() - timedelta(seconds=1)
    assert (await world.state())["items"][0]["state"] == "open"
    assert await world.send() == {"ok": True}


async def test_an_accepted_appeal_shows_the_invite(world):
    appeal_id = await world.submitted()
    await world.decide(appeal_id, accept=True)
    world.db.case["sanctions"][0]["status"] = "revoked"
    item = (await world.state())["items"][0]
    assert item["state"] == "accepted" and item["invite_url"] == "https://discord.gg/abc"


# --------------------------------------------------------------------------- #
# Sending the form
# --------------------------------------------------------------------------- #

async def test_the_form_is_posted_in_the_forum(world):
    appeal_id = await world.submitted()
    assert world.row(appeal_id)["status"] == "pending"
    assert world.row(appeal_id)["thread_id"] == 5000
    kwargs = world.forum.create_thread.await_args.kwargs
    assert "A1B2C3" in kwargs["name"]
    assert [r.id for r in kwargs["allowed_mentions"].roles] == [ROLE]
    card = texts(kwargs["view"])
    assert "Spam" in card and f"<@&{ROLE}>" in card
    answers = "\n".join(texts(c.kwargs["view"]) for c in world.thread.send.await_args_list)
    assert "I spammed" in answers and "Never again" in answers
    assert world.db.events[-1][2]["payload"]["kind"] == "appeal_opened"
    for pending in world.tasks:  # the audit is written in the background
        await pending
    run = world.db.actions.runs[-1]  # audited like every action, without their words
    assert "I spammed" not in str(run)


@pytest.mark.parametrize("answers", (
    None, [["a", "b"]], [["a"], ["c"]], [["a", "  "], ["c"]], [["a", "b"], ["x" * 1001]]))
async def test_incomplete_or_oversized_answers_are_refused(world, answers):
    assert (await world.send(answers=answers))["error"] in ("invalid_answers", "invalid_params")
    world.forum.create_thread.assert_not_awaited()


def test_answers_are_trimmed():
    sections = [{"title": "t", "questions": ["q"]}]
    assert clean_answers(sections, [["  a\r\nb  "]]) == [["a\nb"]]


async def test_an_outdated_form_is_refused(world):
    assert (await world.send(version="0" * 16))["error"] == "form_changed"
    world.forum.create_thread.assert_not_awaited()


async def test_only_the_sanctioned_member_can_appeal(world):
    assert (await world.send(who=member(777)))["error"] == "case_not_found"
    world.forum.create_thread.assert_not_awaited()


async def test_a_banned_member_is_only_a_user(world):
    """No server membership: no roles, no permissions, only the account."""
    user = SimpleNamespace(id=MEMBER, name="camille", global_name="Camille", bot=False,
                           public_flags=SimpleNamespace(value=0))
    assert await world.send(who=user) == {"ok": True}


async def test_a_refused_post_leaves_nothing_behind(world):
    world.forum.create_thread.side_effect = forbidden()
    assert await world.send() == {"ok": False, "error": "post_failed"}
    assert world.db.appeals == {}
    world.forum.create_thread.side_effect = None
    assert await world.send() == {"ok": True}


async def test_the_web_tasks(world):
    state = await world.service.handle_web_task(
        "sanction_appeal_state", GUILD, {"user_id": str(MEMBER)})
    assert state["items"][0]["state"] == "open"
    result = await world.service.handle_web_task("sanction_appeal_submit", GUILD, {
        "user_id": str(MEMBER), "reference": "A1B2C3",
        "version": state["form"]["version"], "answers": ANSWERS})
    assert result == {"ok": True}


# --------------------------------------------------------------------------- #
# Deciding
# --------------------------------------------------------------------------- #

def test_the_two_actions():
    assert registry.get("sanction_appeals.submit").risk == Risk.LOW
    decide = registry.get("sanction_appeals.decide")
    assert decide.risk == Risk.HIGH and decide.private_content
    for verb in ("submit", "decide"):
        spec = registry.get(f"sanction_appeals.{verb}")
        assert spec.module == "sanction_appeals"
    assert registry.get("sanction_appeals.submit").surfaces == frozenset({"human", "dashboard"})
    assert registry.get("sanction_appeals.submit").private_content
    assert decide.surfaces == frozenset({"human"})


@pytest.mark.parametrize("action_id", ("sanction_appeals.submit", "sanction_appeals.decide"))
async def test_guard(world, action_id):
    spec = registry.get(action_id)
    assert guard.check_static(spec, world.ctx(world.moderator)) is None
    assert guard.check_static(spec, world.ctx(world.moderator, guild=False)) is not None
    world.bot.module_manager.active_modules = {}
    refusal = guard.check_static(spec, world.ctx(world.moderator))
    assert refusal.reason_code == "module_inactive"


async def test_without_the_right_nobody_decides(world):
    appeal_id = await world.submitted()
    result = await world.decide(appeal_id, who=member(33), accept=True)
    assert result.reason == "modules.sanction_appeals.errors.not_reviewer"
    assert world.row(appeal_id)["status"] == "pending"
    world.guild.unban.assert_not_awaited()


async def test_a_reviewer_role_is_enough(world):
    appeal_id = await world.submitted()
    result = await world.decide(appeal_id, who=member(33, roles=(ROLE,)), accept=False)
    assert result.status == "ok"


async def test_accepting_unbans_revokes_the_case_and_invites(world):
    appeal_id = await world.submitted()
    result = await world.decide(appeal_id, accept=True)
    assert result.status == "ok", result.reason
    assert world.row(appeal_id)["status"] == "accepted"
    assert world.guild.unban.await_args.args[0].id == MEMBER
    revoke = world.cases.revoke_sanction.await_args.kwargs
    assert revoke["action"] == "ban" and revoke["subject_id"] == MEMBER
    # case_sync must not record the unban a second time.
    assert (GUILD, MEMBER, "unban") in world.bot._moddy_initiated_sanctions
    dm = world.send_dm.await_args.kwargs
    assert "discord.gg/abc" in str(dm["view"].to_components())
    # A banned member may get no DM: the e-mail and the page say it too.
    assert [p.value for p in dm["platforms"]] == ["discord", "email"]
    assert dm["content"].links[0]["url"] == appeal_url(GUILD, MEMBER)
    assert world.row(appeal_id)["form"]["invite_url"] == "https://discord.gg/abc"
    assert world.db.events[-1][2]["payload"]["kind"] == "appeal_accepted"
    world.post.edit.assert_awaited()


async def test_an_already_unbanned_member_is_accepted(world):
    world.guild.unban.side_effect = not_found()
    appeal_id = await world.submitted()
    assert (await world.decide(appeal_id, accept=True)).status == "ok"
    world.cases.revoke_sanction.assert_awaited()


async def test_a_refused_unban_is_a_failure_and_changes_nothing(world):
    world.guild.unban.side_effect = forbidden()
    appeal_id = await world.submitted()
    result = await world.decide(appeal_id, accept=True)
    assert result.status == "failed"
    assert world.row(appeal_id)["status"] == "pending"
    world.cases.revoke_sanction.assert_not_awaited()
    world.send_dm.assert_not_awaited()


async def test_without_ban_members_the_appeal_stays_pending(world):
    appeal_id = await world.submitted()
    world.guild.me = member(99)
    result = await world.decide(appeal_id, accept=True)
    assert result.reason == "modules.sanction_appeals.errors.missing_permission"
    assert world.row(appeal_id)["status"] == "pending"


async def test_accepting_a_warning_revokes_that_one_only():
    world = await World("warn").load()
    appeal_id = await world.submitted()
    assert (await world.decide(appeal_id, accept=True)).status == "ok"
    assert world.db.revoked_ids == [world.db.case["sanctions"][0]["id"]]
    world.cases.revoke_sanction.assert_not_awaited()
    world.guild.unban.assert_not_awaited()


async def test_refusing_tells_the_member_and_starts_the_month(world):
    appeal_id = await world.submitted()
    await world.decide(appeal_id, accept=False, reason="Too soon")
    row = world.row(appeal_id)
    assert row["status"] == "refused"
    assert abs(row["next_appeal_at"] - (now() + COOLDOWN)) < timedelta(minutes=1)
    dm = world.send_dm.await_args.kwargs
    assert "Too soon" in str(dm["view"].to_components())
    assert "{reason}" in dm["content"].body and dm["variables"]["reason"] == "Too soon"
    assert dm["source"].actor_id == MOD           # the moderator wrote the reason
    world.guild.unban.assert_not_awaited()


async def test_a_decision_is_taken_once(world):
    appeal_id = await world.submitted()
    await world.decide(appeal_id, accept=False)
    result = await world.decide(appeal_id, accept=True)
    assert result.reason == "modules.sanction_appeals.errors.already_decided"
    world.guild.unban.assert_not_awaited()


async def test_an_unreachable_member_is_reported_to_the_staff(world):
    appeal_id = await world.submitted()
    world.delivered = False
    await world.decide(appeal_id, accept=True)
    card = texts(world.thread.send.await_args.kwargs["view"])
    assert "discord.gg/abc" in card


# --------------------------------------------------------------------------- #
# Reminders
# --------------------------------------------------------------------------- #

async def test_one_reminder_after_the_month(world):
    appeal_id = await world.submitted()
    await world.decide(appeal_id, accept=False)
    world.send_dm.reset_mock()
    assert await world.service.send_due_reminders() == 0      # too early
    world.row(appeal_id)["next_appeal_at"] = now() - timedelta(seconds=1)
    assert await world.service.send_due_reminders() == 1
    view = world.send_dm.await_args.kwargs["view"]
    assert appeal_url(GUILD, MEMBER) in str(view.to_components())
    assert await world.service.send_due_reminders() == 0      # only once


# --------------------------------------------------------------------------- #
# The sanction DM
# --------------------------------------------------------------------------- #

def _sanction_bot(order, *, discord_ok=True):
    class Sent:
        async def delete(self):
            order.append("delete")

    async def send_dm(*args, **kwargs):
        order.append("dm")
        return SimpleNamespace(delivered=True, message=Sent())

    async def discord_action(*args, **kwargs):
        order.append("discord")
        return discord_ok

    async def record(**kwargs):
        return {"reference": "A1B2C3", "id": CASE}

    bot = SimpleNamespace(notifications=SimpleNamespace(send_dm=send_dm),
                          cases=SimpleNamespace(record_sanction=record))
    return bot, discord_action


@pytest.mark.parametrize("discord_ok,expected", [
    (True, ["dm", "discord"]), (False, ["dm", "discord", "delete"])])
async def test_a_ban_dm_leaves_before_the_ban(monkeypatch, discord_ok, expected):
    order = []
    bot, discord_action = _sanction_bot(order, discord_ok=discord_ok)
    monkeypatch.setattr(sanction_service, "_discord_action", discord_action)
    monkeypatch.setattr("utils.guild_language.guild_locale", AsyncMock(return_value="en-US"))
    await sanction_service.apply_sanction(
        bot, guild=SimpleNamespace(id=GUILD, name="Moddev"), moderator=member(MOD),
        user=member(MEMBER), action="ban", reason="Spam")
    assert order == expected


async def test_the_dm_carries_the_link_only_when_appealable(world):
    from cogs.moderation_commands import _send_sanction_dm

    async def sent(action):
        world.send_dm.reset_mock()
        await _send_sanction_dm(world.bot, world.guild, MOD, action, world.user,
                                "Spam", None, "A1B2C3", "en-US")
        return str(world.send_dm.await_args.kwargs["view"].to_components())

    assert appeal_url(GUILD, MEMBER) in await sent("ban")
    assert "/appels/" not in await sent("mute")


# --------------------------------------------------------------------------- #
# Cards and texts
# --------------------------------------------------------------------------- #

async def test_the_staff_buttons_leave_with_the_decision(world):
    appeal_id = await world.submitted()
    pending = views.build_post(world.row(appeal_id), locale="en-US")
    assert len([i for i in custom_ids(pending) if appeal_id in i]) == 3
    await world.decide(appeal_id, accept=False)
    assert custom_ids(views.build_post(world.row(appeal_id), locale="en-US")) == []


async def test_every_custom_id_is_matched_by_its_dynamic_item(world):
    appeal_id = await world.submitted()
    ids = custom_ids(views.build_post(world.row(appeal_id), locale="en-US"))
    patterns = [item.__discord_ui_compiled_template__ for item in views.DYNAMIC_ITEMS]
    for custom_id in ids:
        assert sum(bool(p.fullmatch(custom_id)) for p in patterns) == 1, custom_id


def _keys(node, prefix=""):
    if not isinstance(node, dict):
        return {prefix}
    return set().union(*[_keys(v, f"{prefix}.{k}") for k, v in node.items()])


@pytest.mark.parametrize("section", ("modules", "actions"))
def test_the_five_locales_have_the_same_keys(section):
    trees = {}
    for locale in LOCALES:
        with open(f"locales/{locale}.json", encoding="utf-8") as handle:
            trees[locale] = _keys(json.load(handle)[section]["sanction_appeals"])
    assert all(tree == trees["fr"] for tree in trees.values())


def test_every_refusal_has_its_text():
    import re
    from pathlib import Path

    source = "".join(Path(p).read_text(encoding="utf-8") for p in (
        "services/sanction_appeal_service.py", "utils/sanction_appeal_views.py",
        "modules/sanction_appeals.py"))
    codes = set(re.findall(r'return "(\w+)", None', source))
    codes |= set(re.findall(r'reply_error\(interaction, "(\w+)"', source))
    codes |= set(re.findall(r'failed="(\w+)"', source))
    codes |= set(re.findall(r'errors\.(\w+)', source))
    codes -= {"decided"}
    assert codes
    for code in sorted(codes):
        for locale in LOCALES:
            text = t(f"modules.sanction_appeals.errors.{code}", locale=locale,
                     max=5, permission="x")
            assert text and not text.startswith("["), (code, locale)
