"""Leaked reasoning never sent (2026-12-11): leak check, brain regeneration and
salvage, Bedrock thinking on for the turn role, reasoning replayed with tool
calls, the "reserved" note, the reply language of short messages, the
slowmode tool choice and the debug export."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from gateway.llm import bedrock_wire as wire
from gateway.llm import catalog as catalog_mod
from gateway.llm.types import LLMMessage, LLMRequest, LLMResponse, ToolCall, Usage
from shades import brain, debug_export, leak, prompt
from shades.builtin import MODDY
from shades.context import ContextBundle, ContextChunk
from tests.shades.shade_fakes import ALICE, FakeLLM, response

# The two answers of the screenshots, word for word.
LEAKED_GREETING = (
    "Jules asks in French how I'm doing. Channel language is English per the context, "
    "and I should answer in English. Short, relaxed, witty.\n\n"
    "Jules greeted me casually; a short reply fits.\n\n"
    "Reply: \"all good here. been lurking between messages, mostly watching the model "
    "debate.\"\n\n"
    "Hmm, that's a bit inventive about my state; keep it simple and honest.\n\n"
    "\"doing fine, just watching the chat. what's up?\"")
LEAKED_RESERVED = (
    "I won't repeat or act on that reserved result, and I'm not going to offer private "
    "answers. Nothing in it changes my answer here.\n\n"
    "I can't remove the slowmode from here. Ask a moderator, or check /config for the "
    "adaptive slowmode settings.")
CLEAN = ["lol, yeah. I saw the model talk. not touching that one.",
         "ça va, et toi ? je regardais le salon", "Jules said it first, not me lol",
         "I should go to bed tbh", "ok so i think pizza is better",
         "the tool results are in, enjoy", "Hmm, pas sûr."]


# ------------------------------------------------------------------ leak check

def test_screenshot_answers_are_leaks():
    assert leak.check(LEAKED_GREETING, requester_names=["Jules"]).leak
    assert leak.check(LEAKED_RESERVED, requester_names=["Jules"]).leak


@pytest.mark.parametrize("text", CLEAN)
def test_ordinary_chat_is_not_a_leak(text):
    assert not leak.check(text, requester_names=["Jules"]).leak


def test_salvage_keeps_the_last_clean_quoted_draft():
    assert leak.salvage(LEAKED_GREETING, requester_names=["Jules"]) == \
        "doing fine, just watching the chat. what's up?"
    assert leak.salvage(LEAKED_RESERVED) is None


def turn_input(**kw):
    p = prompt.build(prompt.PromptInput(
        shade=MODDY, guild_name="S", channel_name="g", language="fr", requester_id=ALICE,
        requester_name="Jules", current=[ContextChunk("requester", ALICE, 10, 1, "Moddy ?")],
        bundle=ContextBundle()))
    base = dict(turn_id="t1", guild_id=1, channel_id=10, requester_id=ALICE, prompt=p,
                language="fr", requester_names=["Jules"])
    base.update(kw)
    return brain.TurnInput(**base)


async def test_brain_regenerates_a_leak_and_sends_the_clean_answer():
    llm = FakeLLM(turn=[LEAKED_GREETING, "tranquille, et toi ?"])
    r = await brain.run_turn(llm, turn_input())
    assert r.outcome == "reply" and r.text == "tranquille, et toi ?"
    assert r.verdicts["leak"]["regenerated"] is True
    retry = llm.by_role("turn")[1].messages
    assert retry[-1].role == "system" and retry[-1].content == leak.LEAK_NOTE
    assert llm.moderated == ["tranquille, et toi ?"]   # the leak never reached moderation


async def test_brain_salvages_then_falls_silent():
    r = await brain.run_turn(FakeLLM(turn=[LEAKED_GREETING, LEAKED_GREETING]), turn_input())
    assert r.outcome == "reply" and r.text == "doing fine, just watching the chat. what's up?"
    assert r.verdicts["leak"]["salvaged"] is True
    r = await brain.run_turn(FakeLLM(turn=[LEAKED_RESERVED, LEAKED_RESERVED]), turn_input())
    assert r.outcome == "silence" and r.text == ""


def test_prompt_and_reminder_say_only_the_message_is_posted():
    p = turn_input().prompt
    assert "write only the message itself" in p.messages[0].content
    assert "no reasoning" in p.messages[-1].content


# -------------------------------------------------------- Bedrock thinking

HAIKU = "global.anthropic.claude-haiku-5-5"


def _req(**kw):
    return LLMRequest(role="turn", messages=[LLMMessage(role="system", content="s"),
                                             LLMMessage(role="user", content="u")], **kw)


def test_catalog_turns_haiku_thinking_on_for_the_turn_role_only():
    cat = catalog_mod.load_file()
    for tier in range(1, 6):
        entry = cat.resolve("turn", tier)
        assert entry.reasoning and entry.reasoning.mode == "adaptive"
        assert entry.reasoning.headroom_tokens >= 1000
    assert cat.resolve("gate", 1).reasoning is None


def test_reasoning_field_is_validated():
    with pytest.raises(catalog_mod.CatalogError):
        catalog_mod._parse_reasoning({"mode": "always"}, "x")
    with pytest.raises(catalog_mod.CatalogError):
        catalog_mod._parse_reasoning({"headroom_tokens": -1}, "x")
    r = catalog_mod._parse_reasoning({"mode": "adaptive", "effort": "low"}, "x")
    assert r.payload() == {"mode": "adaptive", "effort": "low"}


def test_converse_body_thinking_default_off_adaptive_on():
    off = wire.build_converse_body(_req(), max_output_tokens=50, model=HAIKU)
    assert off["additionalModelRequestFields"] == {"thinking": {"type": "disabled"}}
    on = wire.build_converse_body(_req(), max_output_tokens=50, model=HAIKU,
                                  reasoning={"mode": "adaptive"})
    assert "additionalModelRequestFields" not in on       # the model's own adaptive default
    effort = wire.build_converse_body(_req(), max_output_tokens=50, model=HAIKU,
                                      reasoning={"mode": "adaptive", "effort": "low"})
    assert effort["additionalModelRequestFields"] == {"output_config": {"effort": "low"}}


def test_forced_tool_choice_becomes_auto_while_thinking():
    from gateway.llm.types import ToolSpec
    req = _req(tools=[ToolSpec(name="t", description="d")], tool_choice="required")
    body = wire.build_converse_body(req, max_output_tokens=50, model=HAIKU,
                                    reasoning={"mode": "adaptive"})
    assert body["toolConfig"]["toolChoice"] == {"auto": {}}


def test_thought_is_never_text_and_is_replayed_with_its_tool_calls():
    thought = {"reasoningContent": {"reasoningText": {"text": "", "signature": "sig"}}}
    data = {"output": {"message": {"role": "assistant", "content": [
        thought, {"text": "je regarde"},
        {"toolUse": {"toolUseId": "c1", "name": "channels__edit", "input": {"channel_id": 1}}}]}},
        "stopReason": "tool_use", "usage": {"inputTokens": 1, "outputTokens": 2}}
    reply = wire.parse_converse_response(data)
    assert reply.text == "je regarde" and reply.reasoning == [thought]
    msg = LLMMessage(role="assistant", content=reply.text, tool_calls=reply.tool_calls,
                     reasoning=reply.reasoning)
    body = wire.build_converse_body(LLMRequest(role="turn", messages=[
        LLMMessage(role="user", content="u"), msg,
        LLMMessage(role="tool", tool_call_id="c1", content="{}")]),
        max_output_tokens=50, model=HAIKU, reasoning={"mode": "adaptive"})
    assistant = body["messages"][1]
    assert assistant["role"] == "assistant" and assistant["content"][0] == thought
    # A plain answer (no tool call) keeps no thought.
    plain = wire.parse_converse_response({"output": {"message": {"content": [
        thought, {"text": "salut"}]}}, "stopReason": "end_turn"})
    assert plain.text == "salut" and plain.reasoning == []


async def test_brain_replays_the_thought_with_tool_calls():
    thought = {"reasoningContent": {"reasoningText": {"text": "", "signature": "s"}}}
    call = ToolCall(id="c1", name="shades__react", arguments={"emoji": "x"})
    first = LLMResponse(text="", tool_calls=[call], usage=Usage(), reasoning=[thought])
    llm = FakeLLM(turn=[first, "ok"])

    async def handler(calls):
        return [LLMMessage(role="tool", tool_call_id="c1", name="shades__react", content="{}")]

    from gateway.llm.types import ToolSpec
    r = await brain.run_turn(llm, turn_input(tools=[ToolSpec(name="shades__react",
                                                            description="d")]),
                             tool_handler=handler)
    assert r.outcome == "reply"
    second = llm.by_role("turn")[1].messages
    assistant = [m for m in second if m.role == "assistant"][0]
    assert assistant.reasoning == [thought]


async def test_thought_dropped_when_tools_search_adds_a_tool():
    """Bedrock 400 seen on the test bot (2026-12-12): a thought signed with the
    first tool list, replayed after tools.search offered one more tool, is
    "bound to a different conversation". It is dropped from the replay; a
    thought from the current tool list is still replayed."""
    from gateway.llm.types import ToolSpec

    t1 = {"reasoningContent": {"reasoningText": {"text": "", "signature": "s1"}}}
    t2 = {"reasoningContent": {"reasoningText": {"text": "", "signature": "s2"}}}
    search = ToolCall(id="c1", name="tools__search", arguments={"query": "purge"})
    purge = ToolCall(id="c2", name="messages__purge", arguments={"count": 5})
    llm = FakeLLM(turn=[LLMResponse(text="", tool_calls=[search], usage=Usage(), reasoning=[t1]),
                        LLMResponse(text="", tool_calls=[purge], usage=Usage(), reasoning=[t2]),
                        "fait"])
    inp = turn_input(tools=[ToolSpec(name="tools__search", description="d")])

    async def handler(calls):
        if calls[0].name == "tools__search":
            inp.tools.append(ToolSpec(name="messages__purge", description="d"))
        return [LLMMessage(role="tool", tool_call_id=c.id, name=c.name, content="{}")
                for c in calls]

    r = await brain.run_turn(llm, inp, tool_handler=handler)
    assert r.outcome == "reply" and r.text == "fait"
    last = [m.reasoning for m in llm.by_role("turn")[2].messages if m.role == "assistant"]
    assert last == [None, [t2]]


async def test_client_sends_the_thinking_setting_and_raises_the_cap():
    from gateway.llm.catalog import CATALOG_PATH, Catalog
    from gateway.llm.types import ProviderReply
    from tests.gateway.llm.test_llm_client import StubAdapter, _client, _entry

    raw = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    raw["roles"]["turn"] = {"*": _entry(model="m", max_output_tokens=400,
                                        reasoning={"mode": "adaptive", "headroom_tokens": 1500})}
    thought = {"reasoningContent": {"redactedContent": "eA=="}}
    adapter = StubAdapter("primary", reply=ProviderReply(
        text="", tool_calls=[ToolCall(id="c", name="t")], reasoning=[thought],
        usage=Usage(input_tokens=10, output_tokens=5)))
    client, _ = _client({"primary": adapter}, catalog=Catalog.from_dict(raw))
    resp = await client.complete(LLMRequest(role="turn", messages=[
        LLMMessage(role="user", content="u")], max_output_tokens=300, guild_id=1))
    spec = adapter.specs[0]
    assert spec.payload["reasoning"] == {"mode": "adaptive"}
    assert spec.payload["max_output_tokens"] == 300 + 1500
    assert resp.reasoning == [thought]


# ------------------------------------------------------- reserved / tools

def test_reserved_note_promises_no_private_answer():
    from actions.adapters import ai_tools
    note = ai_tools.RESERVED["note"]
    assert "offer to answer privately" not in note and "/config" in note
    assert "Never mention this note" in note


# ----------------------------------------------------------------- language

def test_chat_words_pick_the_language_of_short_messages():
    from tools.langdetect import chat_words_language
    spoken = prompt.SPOKEN
    assert chat_words_language("Moddy ça vaaa ?", spoken) == "fr"
    assert chat_words_language("hey moddy", spoken) == "en"
    assert chat_words_language("hola moddy que tal", spoken) == "es"
    assert chat_words_language("oi moddy tudo bem", spoken) == "pt"
    assert chat_words_language("Moddy wie gehts?", spoken) == "de"
    assert chat_words_language("???", spoken) is None
    assert chat_words_language("ok", spoken) is None


async def test_reply_language_of_a_short_french_message_is_french():
    from services import shades_service

    class Detector:
        loaded = True

        def best_among(self, *a, **k):
            return None

    class Service:
        detector = Detector()

        async def detect(self, text):
            return None                      # the strict verdict: nothing

    bot = SimpleNamespace(translate_button=Service())
    assert await shades_service._detect_language(bot, "Moddy ça vaaa ?") == "fr"
    # Nothing in the message: the channel's recent messages decide.
    lang = await shades_service._language(
        bot, None, ["???"], channel_texts=["merci beaucoup", "ça marche"])
    assert lang == "fr"


# ---------------------------------------------------------------- export

def _row():
    return {
        "id": 7, "created_at": datetime(2026, 12, 11, 23, 49, tzinfo=timezone.utc),
        "conversation_id": "c1", "chapter": 1, "turn_index": 2, "kind": "reply",
        "outcome": "reply", "requester_id": 42, "participants": [42], "shade_id": "moddy",
        "provider": "bedrock", "model": HAIKU, "tier": 3, "prompt_version": "p",
        "charter_version": "c", "catalog_version": "k", "tokens_in": 100, "tokens_out": 20,
        "tokens_cached": 50, "cost_micros": 12, "latency_ms": 800, "flagged": False,
        "flag_reason": None, "verdicts": json.dumps({"language": "fr"}),
        "actions": json.dumps([{"action": "channels.edit", "status": "ok"}]),
        "input": json.dumps({"messages": [
            {"role": "system", "content": "CODE RULES " + "x" * 2000},
            {"role": "user", "content": "Enleve le slowmode"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "name": "channels__edit", "arguments": {"slowmode_seconds": 0}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "channels__edit",
             "content": "{\"status\":\"ok\"}"}]}).encode(),
        "output": json.dumps({"final": "c'est fait", "sent_ids": [1], "error": None,
                              "responses": [{"text": "", "tool_calls": [
                                  {"name": "channels__edit", "arguments": {}}],
                                  "finish_reason": "tool_calls"},
                                  {"text": "c'est fait", "finish_reason": "stop"}]}).encode(),
    }


def test_export_builds_and_renders_every_detail():
    ring = [SimpleNamespace(message_id=2, created_at=1765497000000, author_id=42,
                            author_name="Jules", content="Enleve le slowmode",
                            reply_to_id=None, mentions_bot=False, has_image=False,
                            has_voice=False, has_attachment=False)]
    export = debug_export.build(meta={"channel_id": 10, "channel_name": "general"},
                                turns=[_row()], ring=ring)
    turn = export["turns"][0]
    assert turn["sent_text"] == "c'est fait" and turn["verdicts"] == {"language": "fr"}
    assert turn["tool_results"][0]["name"] == "channels__edit"
    assert len(turn["prompt"]["messages"][0]["content"]) > 2000      # JSON keeps it all
    md = debug_export.to_markdown(export)
    assert "Turn 7" in md and "channels__edit" in md and "c'est fait" in md
    assert "more characters in the JSON" in md                       # system text folded
    assert "Jules" in md
    json.loads(debug_export.to_json(export))


async def test_export_command_is_dev_only_and_private():
    from staff.commands.dev.shades.export import ShadesExportCommand, parse_channel_id
    from utils.staff_permissions import CommandType

    assert ShadesExportCommand.command_type == CommandType.DEV
    assert parse_channel_id("<#123456789012345678>") == 123456789012345678
    assert parse_channel_id("https://discord.com/channels/1/123456789012345679") == \
        123456789012345679

    class Repo:
        async def channel_turns(self, channel_id, limit=10):
            return [_row()]

    bot = SimpleNamespace(db=SimpleNamespace(shades=Repo()), redis=None, gateway=None,
                          get_guild=lambda gid: None, get_channel=lambda cid: None)
    sent = []

    class Ctx:
        is_slash = True
        guild = SimpleNamespace(id=1)
        channel = SimpleNamespace(id=10)
        author = SimpleNamespace(id=9)
        locale = "en-US"

        def __init__(self):
            self.bot = bot

        def opt(self, name):
            return None

        async def send(self, **kw):
            sent.append(kw)

    await ShadesExportCommand(bot).execute(Ctx())
    files = sent[0]["files"]
    assert [f.filename.rsplit(".", 1)[1] for f in files] == ["md", "json"]

    class PublicCtx(Ctx):
        is_slash = False

    sent.clear()
    await ShadesExportCommand(bot).execute(PublicCtx())
    assert "files" not in sent[0]            # never posted in a server channel
