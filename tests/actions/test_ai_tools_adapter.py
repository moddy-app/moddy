"""actions/adapters/ai_tools.py (P1-08, PLAN §6.4, §8.8)."""

from __future__ import annotations

import json
from types import SimpleNamespace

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
    refused = decoded(out[0])
    # It exists, it was just not offered: the model is told to load it.
    assert refused["reason"] == "not_loaded" and refused["decided_by"] == "your_call"
    assert "tools__load" in refused["explanation"]
    ghost = await ai_tools.handle_calls([ToolCall(id="c2", name="nothing__here")], ctx,
                                        offered=["modules__status"])
    assert decoded(ghost[0])["reason"] == "unknown_action"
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


async def test_every_failure_tells_the_model_who_stopped_it_and_why():
    """A refusal or a failure always carries who decided (Discord, a bug in
    Moddy, the safety check, rights…) and the exact cause: the shade has no
    reason to invent "a Discord error"."""
    import discord

    from actions import runner
    from actions.spec import ActionResult

    # A crash in Moddy's code: the type and the place, never the message.
    try:
        {}["secret-value"]
    except KeyError as exc:
        bug = runner.moddy_bug(exc)
    assert bug["source"] == "moddy_bug" and bug["type"] == "KeyError"
    assert bug["where"].startswith("tests/actions/test_ai_tools_adapter.py:")
    assert "secret-value" not in json.dumps(bug)
    crashed = runner._with_error(ActionResult.failed("internal"), bug)
    crashed.action_id = "x.y"
    payload = ai_tools.result_payload(crashed)
    assert payload["decided_by"] == "moddy_bug" and "bug" in payload["explanation"]
    assert "Discord" not in payload["explanation"] and payload["data"]["error"] == bug

    # Discord's own answer, code and message.
    response = SimpleNamespace(status=403, reason="Forbidden")
    exc = discord.Forbidden(response, {"code": 50013, "message": "Missing Permissions"})
    error = runner.discord_error(exc)
    assert error == {"source": "discord", "http_status": 403, "discord_code": 50013,
                     "discord_message": "Missing Permissions"}
    denied = ActionResult.refused("judge_denied")
    denied.data = {"judge": "the requester never asked for it"}
    assert ai_tools.result_payload(denied)["decided_by"] == "safety_check"
    assert ai_tools.decided_by("discord_forbidden") == "discord"
    assert ai_tools.decided_by("bot_perms") == "moddy_permissions"
    assert ai_tools.decided_by("member_perms") == "requester_permissions"
    assert ai_tools.decided_by("pin_link") == "moddy_rules"
    # Too long: the data goes, the cause stays.
    big = ActionResult.failed("discord_error")
    big.action_id = "x.y"
    big.data = {"error": error, "filler": "x" * 20000}
    short = json.loads(ai_tools._encode(ai_tools.result_payload(big)))
    assert short["decided_by"] == "discord" and short["data"] == {"error": error}
