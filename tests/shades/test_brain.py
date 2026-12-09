"""shades/brain.py: limits, silence, provider error, lint regeneration, output check."""

from __future__ import annotations

import asyncio

from gateway.errors import GatewayError
from gateway.llm.types import ToolCall, ToolSpec
from shades import brain, prompt
from shades.builtin import MODDY
from shades.context import ContextBundle, ContextChunk

from tests.shades.shade_fakes import ALICE, FakeLLM, response


def turn_input(**kw):
    p = prompt.build(prompt.PromptInput(
        shade=MODDY, guild_name="S", channel_name="g", language="fr", requester_id=ALICE,
        requester_name="Alice", current=[ContextChunk("requester", ALICE, 10, 1, "Moddy ?")],
        bundle=ContextBundle()))
    base = dict(turn_id="t1", guild_id=1, channel_id=10, requester_id=ALICE, prompt=p,
                language="fr")
    base.update(kw)
    return brain.TurnInput(**base)


async def test_reply_goes_through_turn_role_with_cache_hint():
    llm = FakeLLM(turn=["ça roule, et toi ?"])
    r = await brain.run_turn(llm, turn_input(max_output_tokens=123))
    assert r.outcome == "reply" and r.text == "ça roule, et toi ?"
    req = llm.by_role("turn")[0]
    assert req.feature == "conversation" and req.correlation_id == "t1"
    assert req.tools == [] and req.max_output_tokens == 123
    assert req.cache_hint == turn_input().prompt.cache_hint
    assert llm.moderated == ["ça roule, et toi ?"]
    assert r.totals()["cost_micros"] == 10 and r.totals()["tokens_cached"] == 50


async def test_silence_is_a_normal_outcome():
    llm = FakeLLM(turn=["[silence]"])
    r = await brain.run_turn(llm, turn_input())
    assert r.outcome == "silence" and r.text == "" and llm.moderated == []


async def test_provider_error_and_timeout():
    r = await brain.run_turn(FakeLLM(turn=[GatewayError("down")]), turn_input())
    assert r.outcome == "error" and r.error == "GatewayError"

    async def slow(req):
        await asyncio.sleep(1)
        return response("late")
    r = await brain.run_turn(FakeLLM(turn=[slow]), turn_input(),
                             limits=brain.BrainLimits(total_s=0.05, call_timeout_s=0.05))
    assert r.outcome == "error" and r.error == "timeout"
    assert (await brain.run_turn(None, turn_input())).outcome == "error"


async def test_total_duration_limit():
    ticks = iter([0.0, 100.0, 100.0, 100.0])
    r = await brain.run_turn(FakeLLM(turn=["x"]), turn_input(),
                             clock=lambda: next(ticks))
    assert r.outcome == "error" and r.error == "deadline" and r.iterations == 0


async def test_iteration_limit_with_tools():
    call = ToolCall(id="1", name="noop", arguments={})
    llm = FakeLLM(turn=[response("", tool_calls=[call]) for _ in range(10)])

    async def handler(calls):
        from gateway.llm.types import LLMMessage
        return [LLMMessage(role="tool", content="ok", tool_call_id=c.id) for c in calls]
    r = await brain.run_turn(llm, turn_input(tools=[ToolSpec(name="noop", description="does nothing")]), tool_handler=handler,
                             limits=brain.BrainLimits(max_iterations=6))
    assert r.outcome == "error" and r.error == "max_iterations" and r.iterations == 6
    assert len(llm.by_role("turn")) == 6


async def test_tool_calls_ignored_without_tools():
    call = ToolCall(id="1", name="noop", arguments={})
    r = await brain.run_turn(FakeLLM(turn=[response("salut", tool_calls=[call])]), turn_input())
    assert r.outcome == "reply" and r.iterations == 1


async def test_one_regeneration_at_most():
    llm = FakeLLM(turn=["Bien sûr !", "Bien sûr !", "Bien sûr !"])
    r = await brain.run_turn(llm, turn_input())
    assert len(llm.by_role("turn")) == 2
    assert r.verdicts["lint"]["regenerated"] and r.outcome == "silence"
    retry = llm.by_role("turn")[1].messages
    assert retry[-2].role == "assistant" and "not sent" in retry[-1].content


async def test_local_fix_without_regeneration():
    llm = FakeLLM(turn=["Bien sûr ! Je suis là. N'hésite pas à demander."])
    r = await brain.run_turn(llm, turn_input())
    assert r.text == "Je suis là." and len(llm.by_role("turn")) == 1
    assert "opener" in r.verdicts["lint"]["first"]["issues"]


async def test_blocked_output_is_never_sent():
    r = await brain.run_turn(FakeLLM(turn=["texte"], flagged=True), turn_input())
    assert r.outcome == "blocked_output" and r.text == ""
    assert r.verdicts["output"]["reason"] == "moderation"
    r = await brain.run_turn(FakeLLM(turn=["texte"], moderation_error=GatewayError("x")),
                             turn_input())
    assert r.outcome == "blocked_output"


async def test_simulation_flag_passed_through():
    r = await brain.run_turn(FakeLLM(turn=["ok"]), turn_input(simulation=True))
    assert r.outcome == "reply" and r.verdicts["simulation"] is True
