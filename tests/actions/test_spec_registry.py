"""actions/spec.py + actions/registry.py (P1-08, PLAN §6.2, §8.4 d, §14.2)."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from actions import registry
from actions.adapters import ai_tools
from actions.spec import NoParams, Risk
from tests.actions.fakes import ALICE, Guild, Member, context, make_bot

PART_1 = {"shades.react", "shades.block_user", "privacy.opt_out", "privacy.erase_my_data",
          "server.info", "modules.status"}


def test_part_1_actions_are_registered_once_with_unique_ids():
    ids = [s.id for s in registry.all_specs()]
    assert len(ids) == len(set(ids))
    assert PART_1 <= set(ids)
    assert all(s.risk <= Risk.LOW for s in registry.all_specs() if s.id in PART_1)


def test_a_duplicate_id_is_refused():
    async def other(ctx, p):
        return None

    with pytest.raises(registry.DuplicateAction):
        registry.action("server.info", module=None, params=NoParams, risk=Risk.READ)(other)
    with pytest.raises(ValueError):
        registry.action("noverb", module=None, params=NoParams, risk=Risk.READ)(other)


def test_every_action_has_a_json_schema_and_an_english_description():
    for spec in registry.all_specs():
        schema = ai_tools.schema_of(spec)
        assert schema["type"] == "object" and "properties" in schema, spec.id
        tool = ai_tools.to_tool(spec)
        assert "." not in tool.name and ai_tools.action_id_of(tool.name) == spec.id
        assert not tool.description.startswith("["), spec.id       # translated
    react = ai_tools.schema_of(registry.get("shades.react"))
    assert react["required"] == ["emoji"] and react["additionalProperties"] is False


def _ids(specs):
    return {s.id for s in specs}


def test_available_for_filters_by_module_risk_read_only_and_initiative():
    bot = make_bot(modules={"shades": "active"})
    guild = Guild(Member(ALICE))
    ctx = context(bot, guild, guild.get_member(ALICE))
    assert PART_1 <= _ids(registry.available_for(ctx, max_risk=Risk.LOW))
    assert _ids(registry.available_for(ctx, max_risk=Risk.READ)) >= {"server.info",
                                                                       "modules.status"}
    assert not _ids(registry.available_for(ctx, max_risk=Risk.READ)) & {"shades.react"}

    off = context(make_bot(), guild, guild.get_member(ALICE))           # module not active
    assert "shades.react" not in _ids(registry.available_for(off, max_risk=Risk.LOW))

    read_only = context(bot, guild, guild.get_member(ALICE), read_only=True)
    assert all(not s.writes for s in registry.available_for(read_only, max_risk=Risk.LOW))

    initiative = context(bot, guild, None)
    writes = {s.id for s in registry.available_for(initiative, max_risk=Risk.LOW) if s.writes}
    assert writes == {"shades.block_user"}                           # §7.2: the only write


def test_available_for_follows_the_requester_permissions():
    class Params(BaseModel):
        pass

    @registry.action("tests.mod_only", module=None, params=Params, risk=Risk.READ,
                     member_perms=("moderate_members",), describe_key="actions.server.info.description")
    async def mod_only(ctx, p):
        return None

    try:
        bot = make_bot()
        guild = Guild(Member(ALICE, perms=("moderate_members",)), Member(20))
        assert "tests.mod_only" in _ids(registry.available_for(
            context(bot, guild, guild.get_member(ALICE)), max_risk=Risk.LOW))
        assert "tests.mod_only" not in _ids(registry.available_for(
            context(bot, guild, guild.get_member(20)), max_risk=Risk.LOW))
        # the model is never shown what it cannot call (§8.4 d)
        tools = ai_tools.tools_for(context(bot, guild, guild.get_member(20)))
        assert "tests__mod_only" not in {t.name for t in tools}
    finally:
        registry._ACTIONS.pop("tests.mod_only")


def test_select_relevant_keeps_few_tools_keywords_first():
    specs = registry.all_specs()
    picked = registry.select_relevant(specs, "réagis avec un emoji", 2)
    assert len(picked) == 2 and "shades.react" in {s.id for s in picked}
    assert registry.select_relevant(specs, "", len(specs)) == list(specs)
