"""actions/spec.py + actions/registry.py (PLAN §6.2, §8.4 d, §14.2)."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from actions import registry
from actions.spec import NoParams, Risk, params_model
from tests.actions.fakes import ALICE, Guild, Member, context, make_bot

BASE = {"server.info", "modules.status", "actions.undo", "module_config.restore"}
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


def test_base_actions_are_registered_once_with_unique_ids():
    ids = [s.id for s in registry.all_specs()]
    assert len(ids) == len(set(ids))
    assert BASE <= set(ids)
    assert registry.get("server.info").risk == registry.get("modules.status").risk == Risk.READ


def test_no_shades_action_is_registered():
    """The Shades consumer (its own actions, the AI tools) is not deployed."""
    families = {s.id.split(".", 1)[0] for s in registry.all_specs()}
    assert not families & {"shades", "memory", "triggers", "wakeup", "events", "skills",
                           "channels", "roles", "messages"}
    assert all(not name.startswith("shades") for name in registry.ACTION_MODULES)
    # Moderation exists for people (the "!" commands); a shade cannot call it.
    assert all("shade" not in s.surfaces
               for s in registry.all_specs() if s.id.startswith("moderation."))


def test_a_duplicate_id_is_refused():
    async def other(ctx, p):
        return None

    with pytest.raises(registry.DuplicateAction):
        registry.action("server.info", module=None, params=NoParams, risk=Risk.READ)(other)
    with pytest.raises(ValueError):
        registry.action("noverb", module=None, params=NoParams, risk=Risk.READ)(other)


def test_every_action_has_a_json_schema_and_a_description_in_the_five_locales():
    from utils.i18n import t

    for spec in registry.all_specs():
        schema = params_model(spec.params).model_json_schema()
        assert schema["type"] == "object", spec.id
        for locale in LOCALES:
            text = t(spec.description_key, locale=locale)
            assert text and not text.startswith("["), (spec.id, locale)


def _ids(specs):
    return {s.id for s in specs}


def test_available_for_filters_by_module_risk_and_read_only():
    bot = make_bot(modules={"tickets": "active"})
    guild = Guild(Member(ALICE))
    ctx = context(bot, guild, guild.get_member(ALICE), surface="slash")
    reads = _ids(registry.available_for(ctx, max_risk=Risk.READ))
    assert {"server.info", "modules.status", "reminders.list"} <= reads
    assert "tickets.open" in _ids(registry.available_for(ctx, max_risk=Risk.MEDIUM))

    off = context(make_bot(), guild, guild.get_member(ALICE), surface="slash")
    assert "tickets.open" not in _ids(registry.available_for(off, max_risk=Risk.MEDIUM))

    read_only = context(bot, guild, guild.get_member(ALICE), surface="slash", read_only=True)
    assert all(not s.writes for s in registry.available_for(read_only, max_risk=Risk.CRITICAL))


def test_available_for_follows_the_requester_permissions():
    class Params(BaseModel):
        pass

    @registry.action("tests.mod_only", module=None, params=Params, risk=Risk.READ,
                     member_perms=("moderate_members",),
                     describe_key="actions.server.info.description")
    async def mod_only(ctx, p):
        return None

    try:
        bot = make_bot()
        guild = Guild(Member(ALICE, perms=("moderate_members",)), Member(20))
        assert "tests.mod_only" in _ids(registry.available_for(
            context(bot, guild, guild.get_member(ALICE), surface="slash"), max_risk=Risk.LOW))
        assert "tests.mod_only" not in _ids(registry.available_for(
            context(bot, guild, guild.get_member(20), surface="slash"), max_risk=Risk.LOW))
    finally:
        registry.unregister("tests.mod_only")


def test_select_relevant_keeps_few_actions_keywords_first():
    specs = registry.all_specs()
    picked = registry.select_relevant(specs, "rappelle-moi demain de traduire", 2)
    assert len(picked) == 2
    assert registry.select_relevant(specs, "", len(specs)) == list(specs)
