"""Staff team: rules, rights and refusals (docs/features/STAFF_TEAM.md)."""

from datetime import datetime, timezone
from types import SimpleNamespace

import discord
import pytest

from core.staff import rules
from services.staff_service import role_above_actor
from utils.i18n import t

DIR, LEAD, MOD, TRIAL, ANIM = 1, 2, 3, 4, 5


def _config(**extra):
    stored = {"ladders": [
        {"id": "l_direction", "grades": [{"id": "g_dir", "role_id": str(DIR)}]},
        {"id": "l_mod", "manager_grade_id": "g_dir", "grades": [
            {"id": "g_lead", "role_id": LEAD}, {"id": "g_mod", "role_id": MOD},
            {"id": "g_trial", "role_id": TRIAL}]},
        {"id": "l_anim", "manager_grade_id": "g_lead",
         "grades": [{"id": "g_anim", "role_id": ANIM}]},
    ], **extra}
    return rules.normalize_config(stored)


def test_posts_take_the_highest_grade_of_each_ladder():
    posts = rules.posts_of(_config(), [MOD, TRIAL, ANIM])
    assert [(p.ladder["id"], p.grade["id"]) for p in posts] == [("l_mod", "g_mod"),
                                                                ("l_anim", "g_anim")]
    assert list(posts[0].extra_role_ids) == [TRIAL]


def test_managers_are_ancestors_never_peers():
    config = _config()
    lower = rules.ladder_by_id(config, "l_anim")
    mod = rules.ladder_by_id(config, "l_mod")
    assert rules.manages_ladder(config, [LEAD], lower)
    assert rules.manages_ladder(config, [DIR], lower)      # through the chain
    assert not rules.manages_ladder(config, [LEAD], mod)   # never one's own ladder


@pytest.mark.parametrize("roles,kind,kwargs,code", [
    ([TRIAL], rules.PROMOTE, {"ladder_id": "l_mod"}, None),
    ([LEAD], rules.PROMOTE, {"ladder_id": "l_mod"}, "no_higher"),
    ([TRIAL], rules.DEMOTE, {"ladder_id": "l_mod"}, "no_lower"),
    ([LEAD], rules.DEMOTE, {"ladder_id": "l_mod", "grade_id": "g_trial"}, None),
    ([MOD], rules.DEMOTE, {"ladder_id": "l_mod", "grade_id": "g_lead"}, "wrong_direction"),
    ([MOD], rules.ADD_POST, {"grade_id": "g_lead"}, "already_has_post"),
    ([], rules.DISMISS, {}, "not_in_team"),
])
def test_plan(roles, kind, kwargs, code):
    assert rules.plan(_config(), roles, kind, **kwargs).code == code


def test_dismiss_removes_every_post_and_the_staff_role():
    plan = rules.plan(_config(staff_role_ids=[99]), [MOD, ANIM, 99], rules.DISMISS)
    assert plan.code is None and set(plan.remove) == {MOD, ANIM, 99} and not plan.add


def test_reshaping_a_ladder_concerns_its_roles_and_the_ones_below():
    before = _config()
    renamed = _config()
    renamed["ladders"].reverse()
    assert rules.reshaped_role_ids(before, renamed) == set()
    moved = _config()
    moved["ladders"][0]["manager_grade_id"] = "g_anim"
    assert rules.reshaped_role_ids(before, moved) >= {DIR, LEAD, MOD, TRIAL, ANIM}
    reordered = _config()
    reordered["ladders"][2]["grades"].append({"id": "g_new", "role_id": 6})
    assert rules.reshaped_role_ids(before, reordered) == {ANIM, 6}


def test_loops_and_shared_roles_are_refused():
    loop = _config()
    loop["ladders"][0]["manager_grade_id"] = "g_anim"
    assert rules.config_problem(loop) == "staff_cycle"
    twice = _config()
    twice["ladders"][2]["grades"][0]["role_id"] = MOD
    assert rules.config_problem(twice) == "staff_duplicate_role"


class _Role:
    def __init__(self, id, position):
        self.id, self.position = id, position

    def __gt__(self, other):
        return self.position > other.position


def _actor(position, *, manage_roles=True, user_id=10):
    return SimpleNamespace(id=user_id, top_role=_Role(0, position),
                           guild_permissions=SimpleNamespace(manage_roles=manage_roles,
                                                             administrator=False))


def test_nobody_hands_out_a_role_at_or_above_their_own():
    roles = {MOD: _Role(MOD, 5)}
    guild = SimpleNamespace(owner_id=1, get_role=roles.get)
    assert role_above_actor(guild, _actor(5), [MOD])
    assert role_above_actor(guild, _actor(9, manage_roles=False), [MOD])
    assert not role_above_actor(guild, _actor(6), [MOD])
    assert not role_above_actor(guild, _actor(1, user_id=1), [MOD])


def test_absence_dates():
    now = datetime(2026, 12, 26, 15, tzinfo=timezone.utc)
    code, start, end = rules.absence_period("", "28/12/2026", max_days=60, now=now)
    assert code is None and end == datetime(2026, 12, 29, tzinfo=timezone.utc)
    assert rules.absence_period("28/12/2026", "27/12/2026", max_days=0, now=now)[0] \
        == "absence_invalid_dates"
    assert rules.absence_period("", "28/03/2027", max_days=60, now=now)[0] == "absence_too_long"


def _with_common(**kwargs):
    config = _config(staff_role_ids=[99], **kwargs)
    config["poles"] = [{"id": "p1", "name": "A", "color": None, "role_ids": [70, 71]},
                       {"id": "p2", "name": "B", "color": None, "role_ids": [71]}]
    by_id = {l["id"]: l for l in config["ladders"]}
    by_id["l_mod"]["pole_id"], by_id["l_anim"]["pole_id"] = "p1", "p2"
    return config


def test_common_roles_follow_the_team_and_the_poles():
    config = _with_common()
    hired = rules.plan(config, [], rules.ADD_POST, ladder_id="l_mod", grade_id="g_trial")
    assert hired.add == [TRIAL, 99, 70, 71] and hired.common == [99, 70, 71]
    # Leaving one pole keeps the role the other one shares, and the team's.
    left = rules.plan(config, [MOD, ANIM, 99, 70, 71], rules.REMOVE_POST, ladder_id="l_mod")
    assert set(left.remove) == {MOD, 70}
    # A promotion gives back what is missing, and takes nothing common away.
    up = rules.plan(config, [TRIAL, 99], rules.PROMOTE, ladder_id="l_mod")
    assert set(up.add) == {MOD, 70, 71} and up.remove == [TRIAL]


def test_common_roles_cannot_be_grades_but_two_poles_can_share_one():
    assert rules.config_problem(_with_common()) is None
    for role in (MOD, 99):
        config = _with_common()
        config["poles"][0]["role_ids"] = [role]
        assert rules.config_problem(config) == "staff_duplicate_role"


def test_joining_a_pole_concerns_the_roles_it_brings():
    after = _with_common()
    before = _with_common()
    next(l for l in before["ladders"] if l["id"] == "l_anim")["pole_id"] = None
    assert rules.reshaped_role_ids(before, after) == {71}


def test_the_single_role_of_the_first_version_is_read():
    assert rules.normalize_config({"staff_role_id": "5"})["staff_role_ids"] == [5]


def test_a_new_common_role_is_given_to_the_current_team():
    import asyncio
    import types
    from services.staff_service import StaffService

    given, spawned = [], []

    class Person:
        bot, display_name, id = False, "a", 7
        roles = [types.SimpleNamespace(id=MOD)]

        async def add_roles(self, *roles, reason):
            given.extend(r.id for r in roles)

    guild = types.SimpleNamespace(
        me=types.SimpleNamespace(guild_permissions=types.SimpleNamespace(manage_roles=True)),
        # 71 was deleted on Discord: skipped.
        get_role=lambda r: None if r == 71 else types.SimpleNamespace(id=r, is_assignable=lambda: True))
    config = _with_common()
    bot = types.SimpleNamespace(get_guild=lambda _: guild,
                                spawn=lambda coro, name=None: spawned.append(coro))
    service = StaffService(bot)

    async def read(_):
        return config, False

    async def team(_guild, _config):
        return [(Person(), rules.posts_of(config, [MOD]))]
    service.config, service.team_members = read, team

    before = _with_common()
    before["poles"][0]["role_ids"] = []
    service.config_loaded(1, before)
    service.config_loaded(1, before)
    assert not spawned                       # start-up and unrelated saves do nothing
    service.config_loaded(1, config)
    asyncio.run(spawned[0])
    assert given == [99, 70]


def test_a_grade_joining_a_pole_follows_the_discord_order():
    config = _with_common()
    for role in (8, 9):
        rules.add_grades(config, [role])
    heights = {LEAD: 30, MOD: 20, TRIAL: 10, 8: 15, 9: 5}
    for role in (8, 9):
        ladder = next(l for l in config["ladders"] if l["grades"][0]["role_id"] == role)
        rules.join_pole(config, ladder, "p1", heights.get)
    mod = rules.ladder_by_id(config, "l_mod")
    assert [g["role_id"] for g in mod["grades"]] == [LEAD, MOD, 8, TRIAL, 9]


def test_a_picked_role_says_what_it_means():
    config = rules.normalize_config({"ladders": [
        {"id": "l_00000001", "grades": [{"id": "g_00000001", "role_id": 3},
                                        {"id": "g_00000002", "role_id": 2},
                                        {"id": "g_00000003", "role_id": 1}]},
        {"id": "l_00000002", "grades": [{"id": "g_00000004", "role_id": 9}]}]})
    kind = lambda role: (rules.deduce(config, [2], role) or [None])[0]  # noqa: E731
    assert kind(3) == rules.PROMOTE and kind(1) == rules.DEMOTE
    assert kind(2) == rules.REMOVE_POST and kind(9) == rules.ADD_POST
    assert kind(42) is None


def test_the_rank_message_names_the_server_nowhere():
    """The attribution line already does: it was written twice."""
    for locale in ("fr", "en-US", "es-ES", "pt-BR", "de"):
        for kind in ("hired", "post_added", "promoted", "demoted", "post_removed", "dismissed"):
            assert "{server}" not in t(f"modules.staff.dm.{kind}", locale=locale)


@pytest.mark.parametrize("status, buttons", [("pending", 2), ("approved", 0)])
def test_the_absence_card_keeps_its_buttons_outside(status, buttons):
    from datetime import datetime, timedelta, timezone
    from utils.staff_views import absence_card

    now = datetime(2027, 1, 4, tzinfo=timezone.utc)
    view = absence_card({"id": "0" * 8 + "-0000-0000-0000-" + "0" * 12, "user_id": 10,
                         "starts_at": now, "ends_at": now + timedelta(days=8),
                         "status": status, "reason": "Vacances"}, "fr", [300])
    container = next(c for c in view.children if isinstance(c, discord.ui.Container))
    text = container.children[1].content
    assert "**Staff :** <@10>" in text and "**Raison :** Vacances" in text
    assert not any(isinstance(c, discord.ui.ActionRow) for c in container.children)
    rows = [c for c in view.children if isinstance(c, discord.ui.ActionRow)]
    assert sum(len(r.children) for r in rows) == buttons
