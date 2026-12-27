"""Staff hierarchy: editing rules of /config and the chart picture.

    pytest tests/test_staff_chart.py -q
"""

import asyncio
import io
import types

import discord
import pytest
from PIL import Image

from core.staff import chart, rules
from modules.configs import staff_config as sc


def _config():
    def ladder(lid, grades, manager=None, pole=None):
        return {"id": lid, "pole_id": pole, "manager_grade_id": manager,
                "grades": [{"id": f"g_{g}", "role_id": g} for g in grades]}
    return rules.normalize_config({
        "poles": [{"id": "pl_a", "name": "Modération", "color": None}],
        "ladders": [ladder("l_1", [1, 2]), ladder("l_2", [3, 4, 5], "g_2", "pl_a"),
                    ladder("l_3", [6], "g_3", "pl_a")]})


def _shape(config):
    return [([g["role_id"] for g in l["grades"]], l["manager_grade_id"]) for l in config["ladders"]]


def test_several_roles_make_one_ladder_and_used_ones_are_skipped():
    config = _config()
    assert len(rules.add_grades(config, [9, 8, 1])) == 2
    assert _shape(config)[-1] == ([9, 8], None)
    assert rules.add_grades(config, [1]) == []


def test_next_promotion_moves_one_grade_or_the_whole_ladder():
    config = _config()
    rules.set_next(config, "g_5", "g_3")
    assert _shape(config)[1] == ([3, 5, 4], "g_2")
    rules.set_next(config, "g_3", "g_1")               # top grade: everything follows
    assert _shape(config) == [([1, 3, 5, 4, 2], None), ([6], "g_3")]
    rules.set_next(config, "g_5", None)                # alone again
    assert _shape(config)[1] == ([5], None)
    assert rules.config_problem(config) is None


@pytest.mark.parametrize("grade", ["g_1", "g_2", "g_3", "g_4", "g_5", "g_6"])
def test_no_offered_choice_makes_a_loop(grade):
    for choice in [*rules.next_options(_config(), grade), None]:
        config = _config()
        rules.set_next(config, grade, choice)
        assert rules.config_problem(config) is None
        assert rules.grade_role_ids(config) == {1, 2, 3, 4, 5, 6}
    for choice in rules.manager_options(_config(), rules.find_grade(_config(), grade)[0]):
        config = _config()
        rules.set_manager(config, rules.find_grade(config, grade)[0], choice)
        assert rules.config_problem(config) is None


def test_a_removed_grade_leaves_what_it_managed_to_its_neighbour():
    config = _config()
    rules.remove_grade(config, "g_2")
    assert _shape(config)[1][1] == "g_1"
    rules.remove_grade(config, "g_6")
    assert len(config["ladders"]) == 2
    assert rules.config_problem(config) is None


def test_layout_matches_the_dashboard():
    plan = chart.layout(_config())
    # Three columns; the pole box spans the two ladders it holds.
    assert sorted({x for _, x, _ in plan.cards}) == [0, 316, 632]
    assert plan.poles == [("pl_a", 296, 0, 628, 240, False)]
    assert (plan.width, plan.height, len(plan.wires)) == (924, 240, 2)


def test_cards_put_by_hand_stay_there_and_new_ones_find_a_place():
    config = _config()
    config["ladders"][0] |= {"x": -300, "y": 40}
    config["ladders"][1] |= {"x": -300, "y": 400}
    config = rules.normalize_config(config)
    rules.add_grades(config, [9])
    plan = chart.layout(config)
    assert plan.cards[:2] == [(2, -300, 40), (3, -300, 400)]
    assert plan.cards[2] == (1, 16, 400)              # next to its manager
    assert plan.cards[3][1] == -300 and plan.cards[3][2] >= 568
    assert (plan.x, plan.y) == (-336, 40)    # room for the line going around
    assert plan.poles == [("pl_a", -320, 348, 628, 240, False)]
    Image.open(io.BytesIO(chart.render(config, {}))).load()


def test_a_card_that_grows_pushes_the_ones_below():
    config = _config()
    config["ladders"][0] |= {"x": 0, "y": 0}
    config["ladders"][1] |= {"x": 0, "y": 120}
    config = rules.normalize_config(config)
    moved = config["ladders"][1]["grades"][2]["id"]
    rules.set_next(config, moved, config["ladders"][0]["grades"][1]["id"])
    plan = chart.layout(config)
    assert plan.cards[0] == (3, 0, 0)
    pole = plan.poles[0]
    assert pole[2] == 3 * 56 + 16            # the whole pole went down, title included
    assert plan.cards[1][2] == pole[2] + 52


def test_nothing_overlaps_wherever_the_cards_were_put():
    config = _config()
    for index, ladder in enumerate(config["ladders"]):
        ladder |= {"x": 30 * index, "y": 10 * index}
    plan = chart.layout(rules.normalize_config(config))
    boxes = sorted((y, y + count * 56, x) for count, x, y in plan.cards)
    assert all(a[1] + 16 <= b[0] for a, b in zip(boxes, boxes[1:]))


def test_the_picture_is_drawn_whatever_the_names_and_the_size():
    config = _config()
    grades = {"g_1": chart.GradeInfo("👑 | 𝓕𝓸𝓷𝓭𝓪𝓽𝓮𝓾𝓻", 0xFF0000, 1), "g_2": chart.GradeInfo("🔥"),
              "g_3": chart.GradeInfo("x" * 100, 0, 12345, "Above Moddy")}
    assert chart.writable("👑 | 𝓕𝓸𝓷𝓭𝓪𝓽𝓮𝓾𝓻") == "Fondateur"
    assert Image.open(io.BytesIO(chart.render(config, grades, selected="g_3"))).width == 1944
    big = rules.normalize_config({"ladders": [
        {"id": f"l{i}", "manager_grade_id": f"g{i - 1}" if i % 8 else None,
         "grades": [{"id": f"g{i}", "role_id": i + 1}]} for i in range(50)]})
    size = Image.open(io.BytesIO(chart.render(big, {}))).size
    assert size[0] * size[1] <= 6_100_000


class _Guild:
    id = 42

    def get_role(self, role_id):
        return types.SimpleNamespace(id=role_id, name=f"Role {role_id}", position=role_id,
                                     colour=types.SimpleNamespace(value=0),
                                     is_assignable=lambda: True)

    async def role_member_counts(self):
        return {discord.Object(id=1): 3}


def _interaction(stored):
    edits = []

    async def get_config(guild_id, module_id, **_):
        return stored.get("config")

    async def save_config(guild_id, module_id, config, **_):
        stored["config"] = config
        return True, None

    async def edit(**kwargs):
        edits.append(kwargs)

    async def defer(**_):
        pass
    guild = _Guild()
    manager = types.SimpleNamespace(get_module_config=get_config, save_module_config=save_config)
    return types.SimpleNamespace(
        guild=guild, guild_id=42, locale="fr", user=types.SimpleNamespace(id=1), edits=edits,
        client=types.SimpleNamespace(module_manager=manager, get_guild=lambda _: guild),
        response=types.SimpleNamespace(is_done=lambda: True, defer=defer),
        edit_original_response=edit)


def test_the_chart_follows_every_screen_of_the_hierarchy():
    stored = {"config": None}
    interaction = _interaction(stored)

    async def play():
        await sc._role(interaction, "add_grades", "-", ["1", "3", "2"])
        config = rules.normalize_config(stored["config"])
        assert _shape(config) == [([3, 2, 1], None)]    # the order of the server
        grade_id = config["ladders"][0]["grades"][1]["id"]
        await sc._select(interaction, "next", grade_id, ["none"])
        await sc._button(interaction, "remove_grade", "grade", grade_id)
        await sc._button(interaction, "open", "home", "-")
    asyncio.run(play())
    assert _shape(rules.normalize_config(stored["config"])) == [([3, 1], None)]
    assert [len(e["attachments"]) for e in interaction.edits] == [1, 1, 1, 0]


def test_an_empty_pole_of_the_dashboard_survives_a_change():
    config = _config()
    config["poles"].append({"id": "pl_b", "name": "Animation", "color": None})
    stored = {"config": config}
    interaction = _interaction(stored)
    asyncio.run(sc._select(interaction, "pole", "g_3", ["none"]))
    assert [p["id"] for p in stored["config"]["poles"]] == ["pl_b"]


def test_a_branch_with_its_own_pole_keeps_it():
    config = rules.normalize_config(_config())
    top, branch = config["ladders"][:2]
    config["poles"].append({"id": "pl_b", "name": "B", "color": None})
    own = branch["pole_id"]
    rules.set_pole(config, top, "pl_b")
    assert (top["pole_id"], branch["pole_id"]) == ("pl_b", own)
    rules.set_pole(config, branch, "pl_b")
    rules.set_pole(config, top, None)
    assert (top["pole_id"], branch["pole_id"]) == (None, None)
