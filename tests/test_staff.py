"""Staff team: rules, rights and refusals (docs/features/STAFF_TEAM.md)."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from core.staff import rules
from services.staff_service import role_above_actor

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
    plan = rules.plan(_config(staff_role_id=99), [MOD, ANIM, 99], rules.DISMISS)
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
