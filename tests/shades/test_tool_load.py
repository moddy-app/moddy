"""tools.load and the tool catalogue: the shade sees every tool it may use
here (one line each) and loads by exact name what the keywords did not
preload. It loads only what this turn could have offered; what it loads is
offered from the model's next step and kept for the conversation."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import config
from actions import registry, runner
from actions.adapters import ai_tools
from actions.registry import all_specs
from shades import native_actions, prompt as prompt_mod
from tests.actions.fakes import ALICE as ALICE_ID, Guild, Member, context, make_bot

ALICE = Member(ALICE_ID)


@pytest.fixture(autouse=True)
def shades_on(monkeypatch):
    monkeypatch.setattr(config, "SHADES_ENABLED", True)


def _shade_specs():
    return [s for s in all_specs() if "shade" in (s.surfaces or ("shade",))]


# --------------------------------------------------------------------------- #
# The catalogue
# --------------------------------------------------------------------------- #

def test_the_catalogue_lists_every_tool_once_in_a_few_tokens():
    specs = _shade_specs()
    text = ai_tools.catalog(specs)
    listed = {name for line in text.splitlines()
              for name in line[2:].split(":", 1)[0].split(", ")}
    expected = {ai_tools.tool_name(s.id) for s in specs if s.id not in ai_tools.EXTRA_TOOLS}
    assert listed == expected
    assert "tools__load" not in text and "skills__read" not in text     # always offered
    # One line per module for its three configuration tools.
    assert sum(1 for line in text.splitlines() if "welcome_dm__" in line) == 1
    assert all(len(line) <= 260 for line in text.splitlines())
    assert len(text) < 14_000                                           # ~3 500 tokens at most
    assert ai_tools.catalog(specs) == text                              # stable (cached prefix)


def test_the_catalogue_follows_the_requesters_rights():
    # Alice has no Manage Roles: the role writes are not in what she may use.
    bot = make_bot(modules={"shades": "active"})
    ctx = context(bot, Guild(ALICE), ALICE)
    from actions import policy

    allowed = registry.available_for(ctx, max_risk=policy.max_risk_for(ctx.actor.group))
    text = ai_tools.catalog(allowed)
    assert "roles__assign" not in text and "reminders__create" in text


# --------------------------------------------------------------------------- #
# tools.load
# --------------------------------------------------------------------------- #

def test_load_is_always_offered_outside_the_budget():
    assert "tools.load" in ai_tools.EXTRA_TOOLS and "tools.search" not in ai_tools.EXTRA_TOOLS
    assert registry.get("tools.search") is None
    spec = registry.get("tools.load")
    assert set(spec.surfaces) == {"shade"} and spec.risk.name == "READ"
    assert not spec.writes


def _ctx(state=None, member=ALICE, **kwargs):
    bot = make_bot(modules={"shades": "active"})
    ctx = context(bot, Guild(member), member, **kwargs)
    if state is not None:
        ctx.extras[native_actions.TURN_STATE] = state
    return ctx


def _load(ctx, *names):
    return asyncio.run(runner.run("tools.load", ctx, {"names": list(names)}))


def _loaded(result):
    return [item["tool"] for item in result.data["found"]]


def test_load_by_exact_name_skips_offered_tools_and_says_so():
    state = native_actions.TurnState(offered={"reminders.create"})
    result = _load(_ctx(state), "reminders__create", "reminders__list")
    assert result.ok
    assert _loaded(result) == ["reminders__list"]
    assert result.data["already_offered"] == ["reminders__create"]
    # The dotted id works too.
    assert _loaded(_load(_ctx(native_actions.TurnState()), "reminders.list")) == ["reminders__list"]


def test_a_name_not_in_the_catalogue_is_reported_never_loaded():
    result = _load(_ctx(native_actions.TurnState()), "make_me__a_sandwich")
    assert result.ok and _loaded(result) == []
    assert result.data["unknown"] == ["make_me__a_sandwich"]
    assert "cannot do this from here" in result.data["note"]


def test_load_never_gives_a_tool_the_member_has_no_right_to():
    # Alice has no Manage Roles: the Guard removes the role writes, as for the
    # catalogue and the tools offered at the start of the turn.
    result = _load(_ctx(native_actions.TurnState()), "roles__assign", "roles__create")
    assert _loaded(result) == [] and set(result.data["unknown"]) == {"roles__assign",
                                                                      "roles__create"}


def test_load_never_gives_what_the_turn_would_not_offer():
    # The turn's own filter (restricted mode, initiative) is applied.
    state = native_actions.TurnState(
        tool_filter=lambda spec: not spec.id.startswith("reminders."))
    assert _loaded(_load(_ctx(state), "reminders__list")) == []


def test_load_never_gives_a_write_to_a_read_only_turn():
    result = _load(_ctx(native_actions.TurnState(), read_only=True),
                   "reminders__list", "reminders__create")
    assert _loaded(result) == ["reminders__list"]


def test_load_stops_past_the_turn_cap():
    state = native_actions.TurnState(found=ai_tools.LOAD_TURN_MAX)
    result = _load(_ctx(state), "reminders__list")
    assert _loaded(result) == [] and result.data["not_loaded_too_many"] == ["reminders__list"]


def test_loaded_tools_are_offered_from_the_next_step():
    from services.shades_service import _Tooling

    state = native_actions.TurnState()
    ctx = _ctx(state)
    tools = [ai_tools.to_tool(registry.get("shades.react")),
             ai_tools.to_tool(registry.get("tools.load"))]
    state.offered = {"shades.react", "tools.load"}
    tooling = _Tooling(ctx, tools, channel=ctx.channel, member=ALICE)
    handle = tooling.handler()

    from gateway.llm.types import ToolCall

    # Before the load, a tool that was not offered is refused without running.
    early = asyncio.run(handle([ToolCall(id="0", name="reminders__list", arguments={})]))
    assert '"unknown_action"' in early[0].content

    asyncio.run(handle([ToolCall(id="1", name="tools__load",
                                 arguments={"names": ["reminders__list"]})]))
    names = [t.name for t in tooling.tools]
    assert "reminders__list" in names and tooling.found == ["reminders__list"]
    assert tooling.tools is tools          # the brain's own list, changed in place
    assert "reminders.list" in state.offered and state.found == 1

    later = asyncio.run(handle([ToolCall(id="2", name="reminders__list", arguments={})]))
    assert '"unknown_action"' not in later[0].content


def test_the_private_turn_never_gets_a_write_from_a_load():
    from services.shades_service import _Tooling

    state = native_actions.TurnState()
    ctx = _ctx(state)
    tooling = _Tooling(ctx, [ai_tools.to_tool(registry.get("tools.load"))],
                       channel=ctx.channel, member=ALICE, private=True)
    result = SimpleNamespace(ok=True, action_id="tools.load", manipulation=False, done={},
                             data={"found": [{"tool": "roles__assign"},
                                             {"tool": "reminders__list"}]})
    asyncio.run(tooling._on_result(result))
    names = [t.name for t in tooling.tools]
    assert "roles__assign" not in names and "reminders__list" in names


def test_the_prompt_tells_the_shade_to_load_before_refusing():
    assert "tools__load" in prompt_mod.CODE_RULES and "TOOL CATALOGUE" in prompt_mod.CODE_RULES
    assert "before saying you cannot" in prompt_mod.CODE_RULES
    assert "does exactly what was asked" in prompt_mod.CODE_RULES
    assert "tools__search" not in prompt_mod.CODE_RULES
    assert prompt_mod.catalog_message("- x__y: z").startswith("TOOL CATALOGUE")
