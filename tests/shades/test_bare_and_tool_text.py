"""P2-22: a message that asks nothing gets no tool; a tool call written as text
is never sent and is regenerated with the tools."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from gateway.llm.types import LLMMessage, ToolCall, ToolSpec
from shades import bare, brain, leak

from tests.shades.shade_fakes import FakeLLM, response
from tests.shades.test_brain import turn_input

NAMES = ("Moddy", "Noddy")


@pytest.mark.parametrize("text", [
    "Salut Moddy !", "<@123> coucou", "saluuut", "merci beaucoup 🙏", "Hola moddy, qué tal?",
    "Moddy", "Moddy ?", "ça va ? <:wave:123>", "Guten Morgen Noddy", "thanks bro", "re",
    "Oi, tudo bem?", "hey hey", "bonne nuit tout le monde"[:10],
])
def test_greetings_names_thanks_and_emojis_ask_nothing(text):
    assert bare.is_bare(text, NAMES), text


@pytest.mark.parametrize("text", [
    "oui", "ok vas-y", "non", "Moddy ban <@1>", "hey moddy tu peux créer un salon", "",
    "salut, tu peux verrouiller ce salon ?", "merci, et supprime les 10 derniers messages",
    "fais-le", "go",
])
def test_answers_and_orders_are_not_bare(text):
    assert not bare.is_bare(text, NAMES), text


@pytest.mark.parametrize("text", [
    '{"name": "roles.assign", "arguments": {"member_id": 1, "role_id": 2}}',
    'Je le fais : {"tool": "channels_lock", "params": {"channel_id": 5}}',
    "<tool_call>roles_assign</tool_call>",
    "<function_calls><invoke name=\"x\"></invoke></function_calls>",
])
def test_a_tool_call_written_as_text_is_a_leak(text):
    assert leak.tool_call_text(text)
    checked = leak.check(text)
    assert checked.leak and leak.TOOL_CALL_MARKER in checked.markers


@pytest.mark.parametrize("text", ["Voilà, c'est fait !", 'Le mot "name" est joli', "{ok}",
                                  "Je te mets le rôle tout de suite."])
def test_ordinary_answers_are_not_tool_calls(text):
    assert not leak.tool_call_text(text)


async def test_the_written_tool_call_is_regenerated_with_the_tools():
    tool = ToolSpec(name="roles_assign", description="give a role")
    call = ToolCall(id="c1", name="roles_assign", arguments={"member_id": 1, "role_id": 2})
    llm = FakeLLM(turn=[
        '{"name": "roles_assign", "arguments": {"member_id": 1, "role_id": 2}}',
        response("", tool_calls=[call]),
        "C'est fait, tu as le rôle.",
    ])
    calls = []

    async def handler(tool_calls):
        calls.extend(tool_calls)
        return [LLMMessage(role="tool", content='{"status":"ok"}', tool_call_id=c.id)
                for c in tool_calls]

    r = await brain.run_turn(llm, turn_input(tools=[tool]), tool_handler=handler)
    assert r.outcome == "reply" and r.text == "C'est fait, tu as le rôle."
    assert [c.name for c in calls] == ["roles_assign"]           # really called this time
    assert r.verdicts["leak"]["tool_call_text"] is True
    retry = llm.by_role("turn")[1]
    assert retry.tools and "wrote a tool call as text" in retry.messages[-1].content
    assert '"arguments"' not in r.text


async def test_without_tools_a_written_tool_call_is_never_sent():
    llm = FakeLLM(turn=['{"name": "x", "arguments": {}}', '{"name": "x", "arguments": {}}'])
    r = await brain.run_turn(llm, turn_input())
    assert r.outcome == "silence" and r.text == ""
    assert r.verdicts["leak"]["tool_call_text"] is False


async def test_a_greeting_gets_no_tool_from_the_service(monkeypatch):
    from services import shades_service

    built = {}

    def tools_for(ctx, message, context=""):
        built["asked"] = True
        return [ToolSpec(name="roles_assign", description="x")]

    monkeypatch.setattr("actions.adapters.ai_tools.tools_for", tools_for)
    guild = SimpleNamespace(id=1, me=SimpleNamespace(display_name="Noddy", name="Moddy"),
                            get_member=lambda _id: None)
    perceived = SimpleNamespace(author_id=5, message_id=10, guild_id=1, reply_to_id=None)
    state = shades_service.native_actions.TurnState() if hasattr(
        shades_service.native_actions, "TurnState") else SimpleNamespace(restricted=False)
    monkeypatch.setattr(shades_service, "_policy_settings", lambda bot, gid: None)
    monkeypatch.setattr(shades_service.delegation, "make_poster", lambda bot, **kw: None)
    bot = SimpleNamespace()
    for text, expected in (("Salut Noddy !", 0), ("Noddy, donne-moi le rôle", 1)):
        tooling = shades_service._Tooling.build(
            bot, guild, None, perceived, current=[], chunks=[], read_only=False,
            request_text=text, turn_id="t", language="fr", ring=[perceived], state=state)
        assert len(tooling.tools) == expected, text
        assert state.tool_filter(SimpleNamespace(id="roles.assign", writes=True)) is bool(expected)
