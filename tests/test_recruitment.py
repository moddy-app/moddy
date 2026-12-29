"""Recruitment: positions and forms, applying, deciding, the announcement, /config.

See docs/features/RECRUITMENT.md. The database and Discord are stand-ins; the
rules, the module, the service, the actions, the Guard and the cards are real.
"""

from __future__ import annotations

import copy
import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from actions import registry
from actions.spec import Risk
from core.recruitment import requirements as conditions
from core.recruitment import rules
from modules.configs import recruitment_config as panel
from modules.recruitment import RecruitmentModule, may_hand_out
from services.recruitment_service import (
    RecruitmentService, application_url, dashboard_url,
)
from tests.actions.fakes import FakeActionsRepo
from utils import recruitment_views as views
from utils.i18n import t

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
GUILD, CHANNEL, FORUM = 900, 222222222222222222, 111111111111111111
MEMBER, MOD, ADMIN = 20, 10, 11
RECRUITER_ROLE, ADMIN_ROLE, ACCEPTED_ROLE = 444, 555, 666
POSITION = "p_0a1b2c3d"

CONFIG = {
    "channel_id": CHANNEL, "admin_role_ids": [ADMIN_ROLE], "retention_days": 90,
    "positions": [{
        "id": POSITION, "slug": "moderateur", "name": "Modérateur", "open": True,
        "forum_channel_id": FORUM, "reviewer_role_ids": [RECRUITER_ROLE],
        "ping_role_ids": [RECRUITER_ROLE], "accepted_role_id": ACCEPTED_ROLE,
        "sections": [
            {"title": "Vous", "questions": [
                {"label": "Pourquoi vous ?"},
                {"label": "Âge", "type": "number"},
                {"label": "Disponible le soir ?", "type": "yes_no"},
                {"label": "Langues", "type": "multiple", "required": False,
                 "choices": ["FR", "EN"]}]},
        ],
    }],
}
ANSWERS = [["Parce que", "21", "yes", ["FR"]]]


EVERY_REQUIREMENT = [
    {"type": "custom", "text": "x" * 200}, {"type": "level", "min": 10},
    {"type": "balance", "min": 5000}, {"type": "server_days", "min": 90},
    {"type": "account_days", "min": 365}, {"type": "role", "role_ids": [ACCEPTED_ROLE]},
    {"type": "no_sanction", "days": 0}, {"type": "invites", "min": 5},
    {"type": "boosting", "strict": False}, {"type": "cooldown", "days": 30},
]


def with_requirements(entries):
    config = copy.deepcopy(CONFIG)
    config["positions"][0]["requirements"] = [
        {"id": f"r_{i:08x}", **entry} for i, entry in enumerate(entries)]
    return config


def now():
    return datetime.now(timezone.utc)


def forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")


def texts(view) -> str:
    return "\n".join(i.content for i in view.walk_children()
                     if isinstance(i, discord.ui.TextDisplay))


def controls(view, kind):
    """The buttons or menus of a view, unwrapped from their DynamicItem."""
    found = [getattr(i, "item", i) for i in view.walk_children()]
    return [i for i in found if isinstance(i, kind)]


def custom_ids(view):
    return [i.custom_id for i in view.walk_children() if getattr(i, "custom_id", None)]


class Repo:
    """``bot.db`` for recruitment."""

    def __init__(self):
        self.rows = {}
        self.panel = None
        self.actions = FakeActionsRepo()

    async def get_user(self, user_id):
        return {"attributes": {}, "data": {}}

    async def create_recruitment_application(self, *, guild_id, user_id, position_id, form):
        if any(r["user_id"] == user_id and r["position_id"] == position_id
               and r["status"] in ("draft", "pending") for r in self.rows.values()):
            return None
        row = {"id": str(uuid.uuid4()), "guild_id": guild_id, "user_id": user_id,
               "position_id": position_id, "status": "draft", "form": copy.deepcopy(form),
               "thread_id": None, "message_id": None, "decided_by": None,
               "decision_reason": None, "decided_at": None, "submitted_at": None,
               "created_at": now()}
        self.rows[row["id"]] = row
        return copy.deepcopy(row)

    async def get_recruitment_application(self, application_id):
        return copy.deepcopy(self.rows.get(str(application_id)))

    async def get_latest_recruitment_application(self, guild_id, user_id, position_id):
        rows = [r for r in self.rows.values()
                if r["user_id"] == user_id and r["position_id"] == position_id]
        return copy.deepcopy(rows[-1]) if rows else None

    async def set_recruitment_status(self, application_id, *, expected, status,
                                     decided_by=None, decision_reason=None):
        row = self.rows.get(str(application_id))
        if row is None or row["status"] != expected:
            return None
        row.update(status=status, decided_by=decided_by, decision_reason=decision_reason,
                   decided_at=now() if status in ("accepted", "refused") else None)
        if status == "pending":
            row["submitted_at"] = row["submitted_at"] or now()
        return copy.deepcopy(row)

    async def delete_recruitment_draft(self, application_id):
        self.rows.pop(str(application_id), None)

    async def set_recruitment_post(self, application_id, *, thread_id, message_id):
        self.rows[str(application_id)].update(thread_id=thread_id, message_id=message_id)

    async def get_recruitment_panel(self, guild_id):
        return dict(self.panel) if self.panel else None

    async def set_recruitment_panel(self, guild_id, channel_id, message_id):
        self.panel = {"channel_id": channel_id, "message_id": message_id}

    async def delete_recruitment_panel(self, guild_id):
        self.panel = None

    async def list_recruitment_guilds_with_pending(self):
        return [GUILD]

    async def list_stale_recruitment_applications(self, guild_id, days):
        return [copy.deepcopy(r) for r in self.rows.values()
                if r["status"] == "pending" and r["submitted_at"] < now() - timedelta(days=days)]

    async def get_pending_recruitment_application(self, guild_id, user_id, slug):
        return next((copy.deepcopy(r) for r in self.rows.values()
                     if r["status"] == "pending" and r["user_id"] == user_id
                     and r["form"]["position"]["slug"] == slug), None)

    async def count_recruitment_accepted(self, guild_id, position_id, since):
        return sum(1 for r in self.rows.values() if r["status"] == "accepted")

    async def last_recruitment_refusal(self, guild_id, user_id, position_id):
        return None

    async def last_recruitment_blocking_sanction(self, guild_id, user_id):
        return None

    async def list_recruitment_guilds_with_decided(self):
        return [GUILD]

    async def purge_recruitment_applications(self, guild_id, days):
        self.purged = (guild_id, days)
        return 2

    async def purge_recruitment_drafts(self):
        self.drafts_purged = True


def role(role_id, position=1):
    out = MagicMock()
    out.id, out.managed, out.position = role_id, False, position
    out.is_default.return_value = False
    out.__ge__ = lambda self, other: self.position >= other.position
    return out


def member(member_id, *, keys=(), roles=()):
    permissions = discord.Permissions.none()
    for key in keys:
        setattr(permissions, key, True)
    return SimpleNamespace(id=member_id, name=f"user{member_id}", global_name="Camille",
                           guild_permissions=permissions,
                           roles=[SimpleNamespace(id=r) for r in roles],
                           public_flags=SimpleNamespace(value=0), display_avatar=None,
                           add_roles=AsyncMock(), premium_since=None,
                           joined_at=now() - timedelta(days=40),
                           created_at=now() - timedelta(days=900),
                           top_role=role(9, 5))


class World:
    """A server, its module and a bot wired to the fake database."""

    def __init__(self, config=None, *, active=True):
        self.db = Repo()
        self.config = copy.deepcopy(config or CONFIG)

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

        self.announcement = MagicMock()
        self.announcement.edit = AsyncMock()
        self.announcement.delete = AsyncMock()
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id = CHANNEL
        self.channel.send = AsyncMock(return_value=SimpleNamespace(id=7000))
        self.channel.get_partial_message.return_value = self.announcement
        permissions = discord.Permissions.all()
        self.channel.permissions_for.return_value = permissions

        self.people = {MEMBER: member(MEMBER), MOD: member(MOD, roles=[RECRUITER_ROLE]),
                       ADMIN: member(ADMIN, roles=[ADMIN_ROLE])}
        self.roles = {ACCEPTED_ROLE: role(ACCEPTED_ROLE, 1)}
        me = member(99, keys=("manage_roles",))
        me.top_role = role(1, 10)
        self.guild = SimpleNamespace(
            id=GUILD, name="Moddev", me=me, icon=None,
            get_channel=lambda cid: {FORUM: self.forum, CHANNEL: self.channel}.get(cid),
            get_thread=lambda tid: self.thread, get_role=lambda rid: self.roles.get(rid),
            get_member=lambda mid: self.people.get(mid),
            fetch_member=AsyncMock(side_effect=discord.NotFound(
                SimpleNamespace(status=404, reason="Not Found"), "Unknown Member")))

        self.module = RecruitmentModule(None, GUILD)
        self.module.settings = rules.normalize_config(self.config)
        self.module.enabled = active
        manager = SimpleNamespace(
            active_modules={GUILD: {"recruitment": self.module}},
            get_module_config=AsyncMock(side_effect=lambda gid, mid, **k: (
                copy.deepcopy(self.config) if gid == GUILD else None)),
            get_module_instance=AsyncMock(side_effect=lambda gid, mid: (
                self.module if gid == GUILD and mid == "recruitment" else None)),
            save_module_config=AsyncMock(side_effect=self._save))
        self.delivered = True
        self.send_dm = AsyncMock(side_effect=lambda *a, **k: SimpleNamespace(
            delivered=self.delivered, message=None))
        self.bot = SimpleNamespace(
            db=self.db, module_manager=manager,
            notifications=SimpleNamespace(send_dm=self.send_dm),
            get_guild=lambda gid: self.guild if gid == GUILD else None,
            get_user=lambda uid: member(uid), fetch_user=AsyncMock())
        self.service = RecruitmentService(self.bot)
        self.bot.recruitment = self.service

    async def _save(self, guild_id, module_id, config):
        self.config = copy.deepcopy(config)
        return True, None

    async def submit(self, user_id=MEMBER, answers=ANSWERS, version=None, confirmed=()):
        position = rules.normalize_config(self.config)["positions"][0]
        sections = rules.form_sections(position)
        return await self.service.handle_web_task("recruitment_submit", GUILD, {
            "user_id": str(user_id), "slug": "moderateur",
            "version": version or rules.form_version(sections, position["requirements"]),
            "answers": answers, "confirmed": list(confirmed)})

    async def pending(self):
        assert await self.submit() == {"ok": True}
        return next(iter(self.db.rows))

    async def decide(self, application_id, *, user_id=MOD, accept=True, reason=None):
        return await self.service.handle_web_task("recruitment_decide", GUILD, {
            "user_id": str(user_id), "application_id": application_id,
            "accept": accept, "reason": reason})


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #

def test_positions_get_stable_ids_and_unique_slugs():
    config = rules.normalize_config({"positions": [
        {"name": "Modérateur"}, {"name": "Moderateur"}, {"name": "  "}]})
    first, second = config["positions"]
    assert (first["slug"], second["slug"]) == ("moderateur", "moderateur-2")
    assert first["id"] != second["id"]
    # A rename keeps the link working.
    renamed = rules.normalize_config({"positions": [{**first, "name": "Modo"}]})
    assert renamed["positions"][0]["slug"] == "moderateur"
    assert renamed["positions"][0]["id"] == first["id"]


@pytest.mark.parametrize("answers, ok", [
    (ANSWERS, True),
    ([["Parce que", "21", "no", []]], True),              # optional left empty
    ([["", "21", "yes", []]], False),                     # required left empty
    ([["x", "vingt", "yes", []]], False),                 # not a number
    ([["x", "21", "maybe", []]], False),                  # not yes or no
    ([["x", "21", "yes", ["DE"]]], False),                # not a choice
    ([["x" * 1001, "21", "yes", []]], False),             # too long
    ([["x", "21", "yes"]], False),                        # a question missing
    ("nope", False),
])
def test_answers_are_checked_by_type(answers, ok):
    sections = rules.form_sections(rules.normalize_config(CONFIG)["positions"][0])
    assert (rules.clean_answers(sections, answers) is not None) is ok


def test_a_choice_question_without_two_choices_becomes_a_text_question():
    question = rules.normalize_question({"label": "x", "type": "single", "choices": ["a"]})
    assert question["type"] == "text" and question["choices"] == []


def test_the_form_version_follows_what_is_asked():
    sections = rules.form_sections(rules.normalize_config(CONFIG)["positions"][0])
    changed = copy.deepcopy(sections)
    changed[0]["questions"][0]["required"] = False
    assert rules.form_version(sections) != rules.form_version(changed)


def test_who_may_review():
    config = rules.normalize_config(CONFIG)
    can = lambda manage=False, roles=(): rules.can_review(  # noqa: E731
        config, POSITION, manage_guild=manage, role_ids=roles)
    assert can(manage=True) and can(roles=[ADMIN_ROLE]) and can(roles=[RECRUITER_ROLE])
    assert not can() and not can(roles=[999])
    # A deleted position's applications stay with the administrators.
    assert not rules.can_review(config, "p_ffffffff", manage_guild=False,
                                role_ids=[RECRUITER_ROLE])


# --------------------------------------------------------------------------- #
# Applying
# --------------------------------------------------------------------------- #

async def test_an_application_opens_one_post_with_the_answers():
    world = World()
    application_id = await world.pending()
    assert world.db.rows[application_id]["status"] == "pending"
    world.forum.create_thread.assert_awaited_once()
    post = world.forum.create_thread.await_args.kwargs
    assert "Modérateur" in post["name"]
    assert post["allowed_mentions"].roles[0].id == RECRUITER_ROLE
    answers = "\n".join(texts(c.kwargs["view"]) for c in world.thread.send.await_args_list)
    assert "Parce que" in answers and "Langues" in answers
    assert f"moddy:recruitment:accept:{application_id}" in custom_ids(post["view"])

    # Sent twice: no second application, no second post.
    assert await world.submit() == {"ok": False, "error": "already_pending"}
    world.forum.create_thread.assert_awaited_once()


@pytest.mark.parametrize("change, error", [
    (lambda w: w.config["positions"][0].update(open=False), "closed"),
    (lambda w: w.config["positions"][0].update(forum_channel_id=1), "forum_unavailable"),
    (lambda w: w.people.pop(MEMBER), "not_member"),
])
async def test_an_application_is_refused(change, error):
    world = World()
    change(world)
    assert await world.submit() == {"ok": False, "error": error}
    world.forum.create_thread.assert_not_awaited()


async def test_answers_to_an_older_form_are_refused():
    world = World()
    assert await world.submit(version="old") == {"ok": False, "error": "form_changed"}


async def test_a_paused_module_takes_no_application():
    world = World(active=False)
    result = await world.submit()
    assert result["ok"] is False
    world.forum.create_thread.assert_not_awaited()


async def test_a_refused_post_leaves_nothing_behind():
    world = World()
    world.forum.create_thread.side_effect = forbidden()
    assert await world.submit() == {"ok": False, "error": "post_failed"}
    assert world.db.rows == {}


async def test_the_page_shows_the_position_to_members_only():
    world = World()
    state = await world.service.page_state(GUILD, MEMBER, "moderateur")
    assert state["state"] == "open" and state["position"]["name"] == "Modérateur"
    assert len(state["form"]["sections"][0]["questions"]) == 4
    stranger = await world.service.page_state(GUILD, 12345, "moderateur")
    assert stranger["state"] == "not_member" and stranger["guild"] is None
    assert (await world.service.page_state(GUILD, MEMBER, "nope"))["state"] == "not_found"
    await world.pending()
    state = await world.service.page_state(GUILD, MEMBER, "moderateur")
    assert state["state"] == "pending" and state["form"] is None


# --------------------------------------------------------------------------- #
# Deciding
# --------------------------------------------------------------------------- #

async def test_accepting_gives_the_role_and_tells_the_candidate():
    world = World()
    application_id = await world.pending()
    assert await world.decide(application_id, reason="Bienvenue") == {"ok": True}
    row = world.db.rows[application_id]
    assert row["status"] == "accepted" and row["decided_by"] == MOD
    world.people[MEMBER].add_roles.assert_awaited_once()
    world.post.edit.assert_awaited_once()
    dm = world.send_dm.await_args.kwargs
    assert dm["variables"]["reason"] == "Bienvenue"
    body = dm["content"].body
    assert "[modules." not in body and "{position}" in body and "{server}" in body
    assert [p.value for p in dm["platforms"]] == ["discord", "email"]
    assert dm["content"].links[0]["url"].endswith(f"/job/{GUILD}/moderateur/{MEMBER}")
    assert "Bienvenue" in texts(dm["view"]) and "Modérateur" in texts(dm["view"])

    again = await world.decide(application_id, accept=False)
    assert again == {"ok": False, "error": "already_decided"}


async def test_refusing_gives_no_role():
    world = World()
    application_id = await world.pending()
    assert await world.decide(application_id, accept=False) == {"ok": True}
    assert world.db.rows[application_id]["status"] == "refused"
    world.people[MEMBER].add_roles.assert_not_awaited()


@pytest.mark.parametrize("user_id, allowed", [(MOD, True), (ADMIN, True), (30, False)])
async def test_only_recruiters_and_administrators_decide(user_id, allowed):
    world = World()
    world.people[30] = member(30)
    application_id = await world.pending()
    result = await world.decide(application_id, user_id=user_id, accept=False)
    assert result == ({"ok": True} if allowed else {"ok": False, "error": "not_reviewer"})


async def test_a_role_discord_refuses_leaves_the_application_pending():
    world = World()
    application_id = await world.pending()
    world.people[MEMBER].add_roles.side_effect = forbidden()
    assert await world.decide(application_id) == {"ok": False, "error": "role_refused"}
    assert world.db.rows[application_id]["status"] == "pending"
    world.send_dm.assert_not_awaited()


@pytest.mark.parametrize("change, error", [
    (lambda w: w.roles.pop(ACCEPTED_ROLE), "role_unavailable"),
    (lambda w: w.roles.update({ACCEPTED_ROLE: role(ACCEPTED_ROLE, 20)}), "role_unavailable"),
    (lambda w: w.people.pop(MEMBER), "member_left"),
])
async def test_an_acceptance_that_cannot_give_the_role(change, error):
    world = World()
    application_id = await world.pending()
    change(world)
    assert await world.decide(application_id) == {"ok": False, "error": error}
    assert world.db.rows[application_id]["status"] == "pending"


async def test_the_post_says_when_the_dm_did_not_arrive():
    world = World()
    application_id = await world.pending()
    world.thread.send.reset_mock()
    world.delivered = False
    await world.decide(application_id, accept=False)
    assert "message privé" in texts(world.thread.send.await_args.kwargs["view"]).lower() \
        or "direct message" in texts(world.thread.send.await_args.kwargs["view"]).lower()


async def test_access_says_what_an_account_may_see():
    world = World()
    admin = await world.service.access(GUILD, ADMIN)
    assert admin["admin"] and admin["positions"] == [POSITION]
    recruiter = await world.service.access(GUILD, MOD)
    assert not recruiter["admin"] and recruiter["positions"] == [POSITION]
    nobody = await world.service.access(GUILD, MEMBER)
    assert nobody["positions"] == [] and nobody["guild"] is None


def test_the_actions_are_declared():
    assert registry.get("recruitment.apply").risk == Risk.LOW
    decide = registry.get("recruitment.decide")
    assert decide.risk == Risk.HIGH and decide.module == "recruitment"


# --------------------------------------------------------------------------- #
# The announcement
# --------------------------------------------------------------------------- #

async def test_the_announcement_is_posted_then_edited():
    world = World()
    assert await world.service.publish_announcement(GUILD) == "posted"
    view = world.channel.send.await_args.kwargs["view"]
    assert f"moddy:recruitment:apply:{POSITION}" in custom_ids(view)
    assert await world.service.publish_announcement(GUILD) == "updated"
    world.channel.send.assert_awaited_once()


def test_the_first_forms_keep_their_meaning():
    old = {"short": ("text", "short"), "long": ("text", "long"),
           "single": ("choice", "single"), "multiple": ("choice", "multiple")}
    for kind, expected in old.items():
        question = rules.normalize_question({"label": "x", "type": kind, "choices": ["a", "b"]})
        assert (question["type"], question["format"]) == expected
    assert rules.normalize_question({"label": "x", "type": "scale"})["max"] == 5


@pytest.mark.parametrize("question, good, bad", [
    ({"type": "text", "min": 5}, ["hello"], ["hey"]),
    ({"type": "text", "format": "short"}, ["a"], ["a" * 201]),
    ({"type": "number", "min": 13, "max": 99}, ["13", "15,5", "99"], ["12", "100", "x"]),
    ({"type": "choice", "choices": ["a", "b"]}, ["a"], ["c", ["a"]]),
    ({"type": "choice", "format": "multiple", "choices": ["a", "b", "c"], "min": 2, "max": 2},
     [["a", "b"]], [["a"], ["a", "b", "c"], ["a", "d"], []]),
    ({"type": "date"}, ["2027-01-31"], ["2027-02-30", "31/01/2027", "2027-1-3"]),
    ({"type": "date", "format": "time"}, ["18:30"], ["25:00", "2027-01-31"]),
    ({"type": "date", "format": "datetime"}, ["2027-01-31T18:30"], ["2027-01-31"]),
    ({"type": "scale", "max": 10}, ["1", "10"], ["0", "11", "a", "²"]),
    ({"type": "link"}, ["https://moddy.app/a"], ["moddy.app", "javascript:alert(1)"]),
])
def test_what_each_type_accepts(question, good, bad):
    clean = rules.normalize_question({"label": "x", **question})
    for answer in good:
        assert rules.clean_answers([{"questions": [clean]}], [[answer]]) == [[answer]]
    for answer in [*bad, ""]:
        assert rules.clean_answers([{"questions": [clean]}], [[answer]]) is None


async def test_closing_every_position_removes_the_buttons():
    world = World()
    await world.service.publish_announcement(GUILD)
    world.config["positions"][0]["open"] = False
    assert await world.service.publish_announcement(GUILD) == "updated"
    view = world.announcement.edit.await_args.kwargs["view"]
    buttons = controls(view, discord.ui.Button)
    assert not buttons


async def test_nothing_is_announced_before_a_position_opens():
    world = World()
    world.config["positions"][0]["open"] = False
    assert await world.service.publish_announcement(GUILD) == "none"
    world.channel.send.assert_not_awaited()


async def test_the_menu_style_offers_only_open_positions():
    world = World()
    world.config["panel"] = {"style": "select"}
    second = copy.deepcopy(world.config["positions"][0])
    second.update(id="p_11111111", slug="support", name="Support", open=False)
    world.config["positions"].append(second)
    view = views.build_announcement(rules.normalize_config(world.config), locale="fr")
    select = controls(view, discord.ui.Select)[0]
    assert [o.value for o in select.options] == [POSITION]
    assert "Support" in texts(view)


def test_ten_long_positions_fit_in_one_message():
    config = rules.normalize_config({
        "channel_id": CHANNEL, "panel": {"title": "x" * 100, "description": "y" * 800},
        "positions": [{**CONFIG["positions"][0], "id": f"p_0000000{i}",
                       "slug": f"s{i}", "name": "n" * 45, "description": "d" * 200,
                       "places": 999} for i in range(rules.MAX_POSITIONS)]})
    view = views.build_announcement(config, locale="fr")
    assert view.content_length() <= 4000
    assert view.total_children_count <= 40


@pytest.mark.parametrize("change, code", [
    (lambda w: None, None),
    (lambda w: w.config["positions"][0].update(open=False), "closed"),
    (lambda w: setattr(w.module, "enabled", False), "inactive"),
])
async def test_a_click_gives_the_member_their_own_link(change, code):
    world = World()
    change(world)
    got, position, url = await world.service.prepare_application(
        world.guild, world.people[MEMBER], POSITION)
    assert got == code
    if code is None:
        assert url == application_url(GUILD, "moderateur", MEMBER)
        assert url.endswith(f"/job/{GUILD}/moderateur/{MEMBER}")


async def test_the_purge_follows_each_server_retention():
    world = World()
    assert await world.service.purge() == 2
    assert world.db.purged == (GUILD, 90) and world.db.drafts_purged


# --------------------------------------------------------------------------- #
# The module
# --------------------------------------------------------------------------- #

async def test_an_open_position_needs_a_forum_and_a_question():
    module = RecruitmentModule(None, GUILD)

    async def locale():
        return "en-US"

    module._locale = locale
    ok, _ = await module.validate_config(CONFIG)
    assert ok
    for key, value in (("forum_channel_id", None), ("sections", [])):
        broken = copy.deepcopy(CONFIG)
        broken["positions"][0][key] = value
        ok, error = await module.validate_config(broken)
        assert not ok and "Modérateur" in error


# --------------------------------------------------------------------------- #
# /config
# --------------------------------------------------------------------------- #

SCREENS = [("home", panel.Target()), ("settings", panel.Target()),
           ("position", panel.Target(POSITION)), ("presentation", panel.Target(POSITION)),
           ("conditions", panel.Target(POSITION)), ("condition", panel.Target(POSITION, None, 0)),
           ("applications", panel.Target(POSITION)),
           ("delete_position", panel.Target(POSITION)), ("form", panel.Target(POSITION)),
           ("section", panel.Target(POSITION, 0)), ("question", panel.Target(POSITION, 0, 3))]


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("screen, target", SCREENS)
def test_every_screen_builds_and_fits(screen, target, locale):
    config = rules.normalize_config(with_requirements(EVERY_REQUIREMENT))
    view = panel.build_screen(screen, target, config, stored=CONFIG, locale=locale)
    ids = custom_ids(view)
    assert len(ids) == len(set(ids)), ids
    assert all(len(i) <= 100 for i in ids)
    assert view.content_length() <= 4000 and view.total_children_count <= 40
    assert "modules." not in texts(view)
    for custom_id in ids:
        if custom_id.startswith("moddy:recruitment:cfg:"):
            kind, action = custom_id.split(":")[3:5]
            assert action in (panel.BUTTONS if kind in ("btn", "menu")
                              else panel.SELECTS), custom_id


@pytest.mark.parametrize("locale", LOCALES)
def test_the_home_screen_fits_with_every_position(locale):
    """Ten positions stay under Discord's limits."""
    full = rules.normalize_config({**CONFIG, "positions": [
        {**CONFIG["positions"][0], "id": f"p_{i:08x}", "name": "x" * rules.MAX_NAME,
         "places": rules.MAX_PLACES, "listed": False}
        for i in range(rules.MAX_POSITIONS)]})
    assert len(full["positions"]) == rules.MAX_POSITIONS
    view = panel.build_screen("home", panel.Target(), full, stored=full, locale=locale)
    assert view.content_length() <= 4000 and view.total_children_count <= 40


def test_a_screen_about_something_deleted_goes_back_home():
    config = rules.normalize_config(CONFIG)
    view = panel.build_screen("question", panel.Target("p_ffffffff", 0, 0), config,
                              stored=CONFIG, locale="en-US")
    assert t("modules.recruitment.config.title", locale="en-US") in texts(view)


def test_only_manage_server_sees_the_administrator_roles():
    config = rules.normalize_config(CONFIG)
    view = panel.build_screen("settings", panel.Target(), config, stored=CONFIG,
                              locale="en-US", manage_guild=False)
    assert not any("admin_roles" in i for i in custom_ids(view))


def test_texts_exist_in_every_locale():
    keys = [f"modules.recruitment.errors.{code}" for code in (
        "unavailable", "inactive", "closed", "already_pending", "form_changed",
        "invalid_answers", "forum_unavailable", "not_member", "application_not_found",
        "not_reviewer", "already_decided", "role_unavailable", "member_left",
        "self", "grade_unavailable", "requirements_unmet", "confirmation_missing",
        "not_pending", "staff_role_above_you", "role_too_high",
        "role_refused", "not_admin", "open_forum_missing", "open_form_missing")]
    keys += [f"modules.recruitment.config.types.{k}" for k in rules.QUESTION_TYPES]
    # The decision's words: the DM card draws its own, the e-mail reads these.
    keys += [f"modules.recruitment.dm.{status}_{part}"
             for status in ("accepted", "refused") for part in ("title", "body")]
    keys += ["modules.recruitment.name", "notifications.services.recruitment",
             "actions.recruitment.decide.human"]
    for locale in LOCALES:
        for key in keys:
            text = t(key, locale=locale)
            assert text and not text.startswith("["), (key, locale)


def test_the_dashboard_link_names_the_application():
    assert dashboard_url(GUILD, "abc").endswith(f"/recruitment/{GUILD}/abc")


# --------------------------------------------------------------------------- #
# Conditions
# --------------------------------------------------------------------------- #

def test_the_old_conditions_text_becomes_custom_conditions_with_the_backend_ids():
    position = rules.normalize_config({**CONFIG, "positions": [
        {**CONFIG["positions"][0], "conditions": "- Calme\n\n* Disponible"}]})["positions"][0]
    assert [r["text"] for r in position["requirements"]] == ["Calme", "Disponible"]
    expected = hashlib.sha256(f"{POSITION}:1:Disponible".encode()).hexdigest()[:8]
    assert position["requirements"][1]["id"] == f"r_{expected}"


def test_an_unknown_fact_never_blocks():
    entries = conditions.report(
        conditions.normalize_requirements([{"id": "r_00000001", "type": "level", "min": 3}]), {})
    assert entries[0]["status"] == "unknown" and conditions.blocking(entries) is None


async def test_a_strict_condition_refuses_the_application():
    world = World(with_requirements([{"type": "server_days", "min": 90}]))
    assert await world.submit() == {"ok": False, "error": "requirements_unmet"}
    state = await world.service.handle_web_task("recruitment_state", GUILD, {
        "user_id": str(MEMBER), "slug": "moderateur"})
    assert state["can_apply"] is False
    assert state["requirements"][0]["current"] == 40


async def test_a_custom_condition_must_be_ticked_and_is_kept():
    world = World(with_requirements([{"type": "custom", "text": "Calme"},
                                     {"type": "level", "min": 3, "strict": False}]))
    assert await world.submit() == {"ok": False, "error": "confirmation_missing"}
    assert await world.submit(confirmed=["r_00000000"]) == {"ok": True}
    kept = next(iter(world.db.rows.values()))["form"]["requirements"]
    assert [(e["status"], e.get("label")) for e in kept] == [("confirm", "Calme"),
                                                             ("unknown", None)]


# --------------------------------------------------------------------------- #
# Decisions, withdrawal, closing
# --------------------------------------------------------------------------- #

GRADE = "g_0a1b2c3d"


def staff(code=None, *, manages=True):
    return SimpleNamespace(grade=AsyncMock(return_value={"role_id": ACCEPTED_ROLE}),
                           can_manage_grade=AsyncMock(return_value=manages),
                           hire=AsyncMock(return_value=code))


def with_grade():
    config = copy.deepcopy(CONFIG)
    config["positions"][0]["grade_id"] = GRADE
    return config


@pytest.mark.parametrize("fake, result", [
    (staff(), {"ok": True}),
    (staff("already_has_post"), {"ok": True}),
    (staff("grade_not_found"), {"ok": False, "error": "grade_unavailable"}),
    (staff("role_too_high"), {"ok": False, "error": "role_too_high"}),
    (None, {"ok": False, "error": "grade_unavailable"}),
])
async def test_accepting_into_a_grade(fake, result):
    world = World(with_grade())
    world.service.staff_service = lambda: fake
    application_id = await world.pending()
    assert await world.decide(application_id) == result
    assert world.db.rows[application_id]["status"] == (
        "accepted" if result["ok"] else "pending")
    world.people[MEMBER].add_roles.assert_not_awaited()


async def test_who_manages_the_grade_handles_the_position_but_never_their_own():
    world = World(with_grade())
    world.people[30] = member(30)
    world.service.staff_service = lambda: staff()
    application_id = await world.pending()
    assert await world.decide(application_id, user_id=MEMBER) == {"ok": False, "error": "self"}
    assert await world.decide(application_id, user_id=30) == {"ok": True}


async def test_a_candidate_withdraws_their_pending_application():
    world = World()
    application_id = await world.pending()
    payload = {"user_id": str(MEMBER), "slug": "moderateur"}
    assert await world.service.handle_web_task("recruitment_withdraw", GUILD, payload) == {
        "ok": True}
    assert world.db.rows[application_id]["status"] == "withdrawn"
    assert await world.service.handle_web_task("recruitment_withdraw", GUILD, payload) == {
        "ok": False, "error": "not_pending"}


async def test_an_unanswered_application_expires_and_the_candidate_is_told():
    world = World()
    application_id = await world.pending()
    world.db.rows[application_id]["submitted_at"] = now() - timedelta(days=91)
    assert await world.service.expire_pending() == 1
    assert world.db.rows[application_id]["status"] == "expired"
    world.send_dm.assert_awaited_once()


async def test_a_position_closes_when_full_or_past_its_date():
    config = copy.deepcopy(CONFIG)
    config["positions"][0].update(places=1, auto_close=True)
    world = World(config)
    assert await world.decide(await world.pending()) == {"ok": True}
    assert world.config["positions"][0]["open"] is False

    past = copy.deepcopy(CONFIG)
    past["positions"][0]["closes_at"] = (now() - timedelta(minutes=1)).isoformat()
    world = World(past)
    await world.service.close_due()
    assert world.config["positions"][0]["open"] is False


@pytest.mark.parametrize("owner, keys, top, allowed", [
    (True, (), 1, True), (False, ("manage_roles",), 5, True),
    (False, ("manage_roles",), 1, False), (False, (), 5, False),
])
def test_only_a_role_below_yours_can_be_handed_out(owner, keys, top, allowed):
    actor = member(MOD, keys=keys)
    actor.top_role = role(9, top)
    actor.top_role.__gt__ = lambda self, other: self.position > other.position
    guild = SimpleNamespace(owner_id=MOD if owner else ADMIN,
                            get_role=lambda rid: role(rid, 3))
    assert may_hand_out(guild, actor, ACCEPTED_ROLE) is allowed


# --------------------------------------------------------------------------- #
# Messages
# --------------------------------------------------------------------------- #

def test_a_long_form_is_grouped_and_stays_within_discord_limits():
    question = {"label": "Q" * 100, "type": "long", "help": "", "choices": []}
    application = {"id": str(uuid.uuid4()), "user_id": MEMBER, "guild_id": GUILD,
                   "form": {"sections": [
                       {"title": f"Étape {i}", "questions": [question] * 10,
                        "answers": ["réponse " * 60] * 10} for i in range(10)]}}
    out = views.answer_views(application, locale="fr")
    assert all(v.content_length() <= 4000 and v.total_children_count <= 40 for v in out)
    short = copy.deepcopy(application)
    for section in short["form"]["sections"]:
        section["answers"] = ["oui"] * 10
        section["questions"] = [{**question, "label": "Q"}] * 10
    assert len(views.answer_views(short, locale="fr")) < 10


async def test_saving_a_role_above_you_is_refused_on_every_surface():
    world = World()
    actor = member(30)
    actor.top_role.__gt__ = lambda self, other: self.position > other.position
    world.people[30] = actor
    world.guild.owner_id = ADMIN
    module = RecruitmentModule(world.bot, GUILD)
    bare = copy.deepcopy(CONFIG)
    bare["positions"][0]["accepted_role_id"] = None
    assert await module.authorize_change(bare, CONFIG, 30, "en-US")
    assert await module.authorize_change(CONFIG, CONFIG, 30, "en-US") is None
    assert await module.authorize_change(bare, CONFIG, ADMIN, "en-US") is None
