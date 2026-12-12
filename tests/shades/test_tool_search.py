"""tools.search: the shade looks for a tool it was not offered this turn. It
finds only what this turn could have offered, and what it finds is offered
from the model's next step."""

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
    return [s for s in all_specs() if "shade" in (s.surfaces or ("shade",))
            and s.id not in ai_tools.EXTRA_TOOLS]


@pytest.mark.parametrize("query, expected", [
    ("give a role to the member attribue", "roles.assign"),
    ("remove the slowmode of this channel enlève", "channels.edit"),
    ("set a reminder rappel", "reminders.create"),
    ("pin this message épingle", "messages.pin"),
    ("open a ticket", "tickets.open"),
])
def test_search_finds_the_tool_that_does_it(query, expected):
    found = [s.id for s in ai_tools.search(_shade_specs(), query)]
    assert expected in found[:2], found


def test_search_returns_nothing_when_nothing_matches():
    assert ai_tools.search(_shade_specs(), "make me a sandwich") == []
    assert ai_tools.search(_shade_specs(), "   ") == []


def test_search_is_always_offered_outside_the_budget():
    assert "tools.search" in ai_tools.EXTRA_TOOLS
    spec = registry.get("tools.search")
    assert set(spec.surfaces) == {"shade"} and spec.risk.name == "READ"
    assert not spec.writes


def _ctx(state=None, member=ALICE, **kwargs):
    bot = make_bot(modules={"shades": "active"})
    ctx = context(bot, Guild(member), member, **kwargs)
    if state is not None:
        ctx.extras[native_actions.TURN_STATE] = state
    return ctx


def _search(ctx, query):
    return asyncio.run(runner.run("tools.search", ctx, {"query": query}))


def test_the_action_skips_offered_tools_and_says_so():
    state = native_actions.TurnState(offered={"reminders.create"})
    result = _search(_ctx(state), "set a reminder rappel")
    assert result.ok
    found = [item["tool"] for item in result.data["found"]]
    assert "reminders__create" not in found and "reminders__list" in found
    assert "reminders__create" in result.data["already_offered"]


def test_the_action_never_finds_a_tool_the_member_has_no_right_to():
    # Alice has no Manage Roles: the Guard removes the role writes, as for the
    # tools offered at the start of the turn.
    result = _search(_ctx(native_actions.TurnState()), "give a role to a member attribue")
    found = [item["tool"] for item in result.data["found"]]
    assert "roles__assign" not in found and "roles__create" not in found


def test_the_action_never_finds_what_the_turn_would_not_offer():
    # The turn's own filter (restricted mode, initiative) is applied.
    assert _search(_ctx(native_actions.TurnState()), "set a reminder rappel").data["found"]
    state = native_actions.TurnState(
        tool_filter=lambda spec: not spec.id.startswith("reminders."))
    result = _search(_ctx(state), "set a reminder rappel")
    assert not any(item["tool"].startswith("reminders__") for item in result.data["found"])


def test_the_action_never_finds_what_the_requester_may_not_ask():
    # A read-only turn: the Guard refuses every write, the search finds none.
    result = _search(_ctx(native_actions.TurnState(), read_only=True),
                     "list or set a reminder rappel")
    found = [item["tool"] for item in result.data["found"]]
    assert "reminders__list" in found and "reminders__create" not in found
    for name in found:
        assert not registry.get(ai_tools.action_id_of(name)).writes


def test_the_action_stops_adding_tools_past_the_turn_cap():
    state = native_actions.TurnState(found=ai_tools.SEARCH_TURN_MAX)
    result = _search(_ctx(state), "set a reminder rappel")
    assert result.data["found"] == []


def test_found_tools_are_offered_from_the_next_step(monkeypatch):
    from services.shades_service import _Tooling

    state = native_actions.TurnState()
    ctx = _ctx(state)
    tools = [ai_tools.to_tool(registry.get("shades.react")),
             ai_tools.to_tool(registry.get("tools.search"))]
    state.offered = {"shades.react", "tools.search"}
    tooling = _Tooling(ctx, tools, channel=ctx.channel, member=ALICE)
    handle = tooling.handler()

    from gateway.llm.types import ToolCall

    # Before the search, a tool that was not offered is refused without running.
    early = asyncio.run(handle([ToolCall(id="0", name="reminders__list", arguments={})]))
    assert '"unknown_action"' in early[0].content

    asyncio.run(handle([ToolCall(id="1", name="tools__search",
                                 arguments={"query": "list my reminders rappels"})]))
    names = [t.name for t in tooling.tools]
    assert "reminders__list" in names and "reminders__list" in tooling.found
    assert tooling.tools is tools          # the brain's own list, changed in place
    assert "reminders.list" in state.offered and state.found >= 1

    later = asyncio.run(handle([ToolCall(id="2", name="reminders__list", arguments={})]))
    assert '"unknown_action"' not in later[0].content


def test_the_private_turn_never_gets_a_write_from_the_search():
    from services.shades_service import _Tooling

    state = native_actions.TurnState()
    ctx = _ctx(state)
    tooling = _Tooling(ctx, [ai_tools.to_tool(registry.get("tools.search"))],
                       channel=ctx.channel, member=ALICE, private=True)
    result = SimpleNamespace(ok=True, action_id="tools.search", manipulation=False, done={},
                             data={"found": [{"tool": "roles__assign"},
                                             {"tool": "reminders__list"}]})
    asyncio.run(tooling._on_result(result))
    names = [t.name for t in tooling.tools]
    assert "roles__assign" not in names and "reminders__list" in names


def test_the_prompt_tells_the_shade_to_search_before_refusing():
    assert "tools__search" in prompt_mod.CODE_RULES
    assert "before saying you cannot" in prompt_mod.CODE_RULES
    assert "does exactly what was asked" in prompt_mod.CODE_RULES
