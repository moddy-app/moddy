"""actions/adapters/ai_tools.py (P1-08, PLAN §6.4, §8.8)."""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel

from actions import registry
from actions.adapters import ai_tools
from actions.spec import ActionResult, Risk
from gateway.llm.types import ToolCall
from tests.actions.fakes import ALICE, Guild, Member, context, drain, make_bot


class P(BaseModel):
    model_config = {"extra": "forbid"}

    n: int = 1


@pytest.fixture(autouse=True)
def secret_action():
    @registry.action("tests.mod_cases", module=None, params=P, risk=Risk.READ,
                     sensitivity="moderate_members",
                     describe_key="actions.server.info.description")
    async def cases(ctx, p):
        return ActionResult("ok", data={"cases": ["warn @x"]})

    yield
    registry._ACTIONS.pop("tests.mod_cases")


def setup():
    bot = make_bot()
    guild = Guild(Member(ALICE))
    return bot, context(bot, guild, guild.get_member(ALICE))


def decoded(message):
    assert message.role == "tool"
    return json.loads(message.content)


async def test_calls_become_compact_tool_messages():
    bot, ctx = setup()
    calls = [ToolCall(id="c1", name="server__info", arguments={}),
             ToolCall.decode("c2", "server__info", "{not json"),
             ToolCall(id="c3", name="nope__nope", arguments={})]
    out = await ai_tools.handle_calls(calls, ctx)
    first, second, third = (decoded(m) for m in out)
    assert out[0].tool_call_id == "c1" and first["status"] == "ok"
    assert first["data"]["member_count"] == 42
    assert second["status"] == "refused" and second["reason"] == "invalid_params"
    assert third["reason"] == "unknown_action" and "explanation" in third
    await drain(bot)


async def test_only_offered_tools_run():
    bot, ctx = setup()
    out = await ai_tools.handle_calls([ToolCall(id="c1", name="server__info")], ctx,
                                      offered=["modules__status"])
    assert decoded(out[0])["reason"] == "unknown_action"
    await drain(bot)
    assert bot.db.actions.runs == []                                # never ran


async def test_a_sensitive_result_is_reserved_unless_visible():
    bot, ctx = setup()
    call = [ToolCall(id="c1", name="tests__mod_cases")]
    hidden = decoded((await ai_tools.handle_calls(call, ctx, result_visible=lambda s: False))[0])
    assert hidden["data"]["reserved"] is True and "warn @x" not in json.dumps(hidden)
    shown = decoded((await ai_tools.handle_calls(call, ctx, result_visible=lambda s: True))[0])
    assert shown["data"] == {"cases": ["warn @x"]}
    no_hook = decoded((await ai_tools.handle_calls(call, ctx))[0])
    assert no_hook["data"]["reserved"] is True                       # unsure = reserved
    await drain(bot)


async def test_too_many_calls_at_once_and_the_result_hook():
    bot, ctx = setup()
    seen = []

    async def hook(result):
        seen.append(result.status)

    calls = [ToolCall(id=f"c{i}", name="server__info") for i in range(6)]
    out = await ai_tools.handle_calls(calls, ctx, on_result=hook)
    assert [decoded(m)["status"] for m in out].count("refused") == 2
    assert seen.count("ok") == ai_tools.MAX_CALLS_PER_STEP
    await drain(bot)


def test_tools_for_is_filtered_and_named_for_providers():
    bot, ctx = setup()
    names = {t.name for t in ai_tools.tools_for(ctx, k=500)}   # filtering, not picking
    assert {"server__info", "modules__status", "privacy__opt_out"} <= names
    assert "shades__react" not in names                              # module "shades" off
    assert all("." not in n for n in names)
