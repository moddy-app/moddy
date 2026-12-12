"""Contract test of the Amazon Bedrock (Converse) adapter, on recorded replies.

Same neutral cases as ``test_openai_compat_contract.py`` (``fixtures/cases``),
Bedrock-shaped replies in ``fixtures/bedrock``. The replies follow the
Converse API reference (response shape, ``stopReason`` values, usage with
cache fields, AWS error bodies); no real network call anywhere.
"""

from __future__ import annotations

import json

import pytest

from gateway import errors
from gateway.adapters.bedrock import BedrockAdapter
from gateway.config import GatewayConfig
from gateway.llm import bedrock_wire as wire
from gateway.llm.types import LLMRequest
from gateway.spec import CallSpec

from tests.gateway.llm.llm_fakes import (
    FIXTURES,
    FakeSession,
    case_names,
    load_case,
    load_reply,
    make_executor,
    subset_match,
)

PRICING = {"in": 400_000, "out": 1_600_000, "cached_in": 100_000}
MODEL = "us.anthropic.claude-test-v1:0"


def _adapter(reply: dict, **kw) -> BedrockAdapter:
    adapter = BedrockAdapter("bedrock-key-test", "eu-west-3", **kw)
    adapter._session = FakeSession(reply)
    return adapter


def _spec(req: LLMRequest, operation: str = "llm_complete") -> CallSpec:
    return CallSpec(
        provider="bedrock",
        operation=operation,
        model=MODEL,
        payload={"request": req.model_dump(mode="json"),
                 "max_output_tokens": req.max_output_tokens or 500},
        quota=[],
        call_type="llm_turn",
        correlation_id="cid",
        timeout=0.05,
        log_content=False,
        metadata={"pricing": PRICING},
    )


async def _run(req: LLMRequest, reply: dict, **kw):
    adapter = _adapter(reply, **kw)
    out = await make_executor({"bedrock": adapter}).execute(_spec(req))
    url, body = adapter._session.requests[0]
    return out, url, body


@pytest.mark.parametrize("name", case_names())
async def test_recorded_case(name):
    case = load_case(name)
    reply = load_reply("bedrock", name)
    adapter = _adapter(reply)
    executor = make_executor({"bedrock": adapter})
    req = LLMRequest.model_validate(case["request"])
    expect = case["expect"]

    if "error" in expect:
        with pytest.raises(getattr(errors, expect["error"])) as info:
            await executor.execute(_spec(req))
        if "status" in expect:
            assert info.value.status == expect["status"]
        return

    out = await executor.execute(_spec(req))
    assert out.text == expect["text"]
    assert out.finish_reason == expect["finish_reason"]
    got_calls = [
        {"id": c.id, "name": c.name, "arguments": c.arguments, "invalid": c.invalid}
        for c in out.tool_calls
    ]
    assert got_calls == expect["tool_calls"]
    if "usage" in expect:
        assert out.usage.model_dump() == expect["usage"]
    assert out.model == MODEL

    url, body = adapter._session.requests[0]
    assert url == ("https://bedrock-runtime.eu-west-3.amazonaws.com/model/"
                   "us.anthropic.claude-test-v1%3A0/converse")
    assert "model" not in body
    if "expect_request" in reply:
        assert subset_match(reply["expect_request"], body), body


def test_every_case_has_a_recorded_reply():
    recorded = sorted(p.stem for p in (FIXTURES / "bedrock").glob("*.json"))
    assert recorded == case_names()


class TestRequestShape:
    async def test_shades_layout_keeps_the_reminder_after_the_context(self):
        # shades/prompt.py: system prefix, user context, system reminder.
        req = LLMRequest(role="turn", cache_hint="shade:prefix:v1", messages=[
            {"role": "system", "content": "PREFIX"},
            {"role": "user", "content": "CONTEXT"},
            {"role": "system", "content": "REMINDER"},
        ])
        _, _, body = await _run(req, load_reply("bedrock", "text_simple"))
        assert body["system"] == [{"text": "PREFIX"}, {"cachePoint": {"type": "default"}}]
        assert body["messages"] == [{"role": "user", "content": [
            {"text": "CONTEXT"}, {"text": wire.SYSTEM_NOTE_PREFIX + "REMINDER"}]}]

    async def test_cache_point_only_with_a_hint_and_caching_on(self):
        base = {"role": "turn", "messages": [{"role": "system", "content": "P"},
                                             {"role": "user", "content": "x"}]}
        reply = load_reply("bedrock", "text_simple")
        _, _, body = await _run(LLMRequest(**base), reply)
        assert body["system"] == [{"text": "P"}]
        _, _, body = await _run(LLMRequest(**base, cache_hint="h"), reply, prompt_cache=False)
        assert body["system"] == [{"text": "P"}]

    async def test_regeneration_turn_alternates(self):
        # shades/brain.py retry: ... assistant draft, then a system note.
        req = LLMRequest(role="turn", messages=[
            {"role": "system", "content": "P"},
            {"role": "user", "content": "ctx"},
            {"role": "assistant", "content": "draft"},
            {"role": "system", "content": "too long"},
        ])
        _, _, body = await _run(req, load_reply("bedrock", "text_simple"))
        assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
        assert body["messages"][2]["content"] == [{"text": wire.SYSTEM_NOTE_PREFIX + "too long"}]

    async def test_tool_history_is_translated_and_results_merged(self):
        req = LLMRequest.model_validate({
            "role": "turn",
            "tools": [{"name": "get_weather", "description": "w"}],
            "messages": [
                {"role": "user", "content": "weather?"},
                {"role": "assistant", "content": "",
                 "tool_calls": [{"id": "c1", "name": "get_weather", "arguments": {"city": "Paris"}},
                                {"id": "c2", "name": "get_weather", "arguments": {},
                                 "invalid": True, "raw_arguments": "{bad"}]},
                {"role": "tool", "content": "sunny", "tool_call_id": "c1"},
                {"role": "tool", "content": "", "tool_call_id": "c2"},
            ],
        })
        _, _, body = await _run(req, load_reply("bedrock", "text_simple"))
        msgs = body["messages"]
        assert msgs[1] == {"role": "assistant", "content": [
            {"toolUse": {"toolUseId": "c1", "name": "get_weather", "input": {"city": "Paris"}}},
            {"toolUse": {"toolUseId": "c2", "name": "get_weather", "input": {}}}]}
        assert msgs[2] == {"role": "user", "content": [
            {"toolResult": {"toolUseId": "c1", "content": [{"text": "sunny"}]}},
            {"toolResult": {"toolUseId": "c2", "content": [{"text": "(empty)"}]}}]}

    @pytest.mark.parametrize("choice,expected", [
        ("required", {"any": {}}), ("get_weather", {"tool": {"name": "get_weather"}}),
    ])
    async def test_tool_choice(self, choice, expected):
        req = LLMRequest(role="turn", tool_choice=choice,
                         tools=[{"name": "get_weather", "description": "w"}],
                         messages=[{"role": "user", "content": "x"}])
        _, _, body = await _run(req, load_reply("bedrock", "text_simple"))
        assert body["toolConfig"]["toolChoice"] == expected

    async def test_tool_choice_none_drops_tools_without_tool_history(self):
        req = LLMRequest(role="turn", tool_choice="none",
                         tools=[{"name": "get_weather", "description": "w"}],
                         messages=[{"role": "user", "content": "x"}])
        _, _, body = await _run(req, load_reply("bedrock", "text_simple"))
        assert "toolConfig" not in body

    async def test_json_mode_is_asked_in_the_system_prompt(self):
        case = load_case("json_output")
        req = LLMRequest.model_validate(case["request"])
        _, _, body = await _run(req, load_reply("bedrock", "json_output"))
        note = body["system"][-1]["text"]
        assert note.startswith(wire.JSON_INSTRUCTION)
        assert json.dumps(case["request"]["json_schema"]) in note

    async def test_conversation_starting_with_the_assistant_gets_a_user_turn(self):
        req = LLMRequest(role="turn", messages=[{"role": "assistant", "content": "hey"}])
        _, _, body = await _run(req, load_reply("bedrock", "text_simple"))
        assert body["messages"][0] == {"role": "user",
                                       "content": [{"text": wire.START_PLACEHOLDER}]}

    async def test_bearer_key_on_the_session(self):
        adapter = BedrockAdapter("k-123", "us-west-2")
        await adapter.start()
        try:
            assert adapter._session.headers["Authorization"] == "Bearer k-123"
        finally:
            await adapter.stop()


class TestResponses:
    def test_cache_write_counts_as_input_not_as_cached(self):
        usage = wire.parse_usage({"inputTokens": 5, "outputTokens": 2,
                                  "cacheReadInputTokens": 0, "cacheWriteInputTokens": 1500})
        assert usage.input_tokens == 1505 and usage.cached_input_tokens == 0

    def test_guardrail_intervention_is_a_content_filter_with_no_text(self):
        reply = wire.parse_converse_response({
            "output": {"message": {"role": "assistant",
                                   "content": [{"text": "Sorry, blocked."}]}},
            "stopReason": "guardrail_intervened"})
        assert reply.finish_reason == "content_filter" and reply.text == ""

    @pytest.mark.parametrize("status,mapped", [(408, 504), (424, 502), (503, 503)])
    async def test_model_errors_are_retriable_provider_errors(self, status, mapped):
        req = LLMRequest(role="turn", messages=[{"role": "user", "content": "x"}])
        adapter = _adapter({"status": status, "body": {"message": "model error"}})
        with pytest.raises(errors.ProviderError) as info:
            await make_executor({"bedrock": adapter}).execute(_spec(req))
        assert info.value.status == mapped

    async def test_moderation_is_refused(self):
        req = LLMRequest(role="moderation", messages=[{"role": "user", "content": "x"}])
        adapter = _adapter(load_reply("bedrock", "text_simple"))
        with pytest.raises(errors.ConfigurationError):
            await adapter.execute(_spec(req, operation="llm_moderate"))


def test_config_reads_both_key_names(monkeypatch):
    monkeypatch.delenv("BEDROCK_API_KEY", raising=False)
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "aws-key")
    monkeypatch.setenv("BEDROCK_REGION", "eu-central-1")
    monkeypatch.setenv("BEDROCK_PROMPT_CACHE", "false")
    cfg = GatewayConfig.from_env()
    assert cfg.bedrock_api_key == "aws-key" and cfg.bedrock_region == "eu-central-1"
    assert cfg.bedrock_prompt_cache is False


async def test_content_is_never_sent_to_the_staff_webhook():
    from tests.gateway.llm.llm_fakes import RecordingLog
    log = RecordingLog()
    adapter = _adapter(load_reply("bedrock", "text_simple"))
    req = LLMRequest.model_validate(load_case("text_simple")["request"])
    await make_executor({"bedrock": adapter}, log=log).execute(_spec(req))
    assert log.calls[0]["request_payload"] is None
    assert log.calls[0]["tokens_cached"] == 12


# --------------------------------------------------------------------------- #
# Per-model rules (Claude 5.5 family)
# --------------------------------------------------------------------------- #

def _rules_request(**over):
    from gateway.llm.types import LLMMessage, LLMRequest, ToolSpec
    base = dict(role="turn", temperature=0.3, tool_choice="required",
                messages=[LLMMessage(role="user", content="hi")],
                tools=[ToolSpec(name="t", description="d",
                                parameters={"type": "object", "properties": {}})])
    base.update(over)
    return LLMRequest(**base)


def test_sonnet_5_5_rules():
    from gateway.llm.bedrock_wire import build_converse_body
    body = build_converse_body(_rules_request(), max_output_tokens=200,
                               model="global.anthropic.claude-sonnet-5-5")
    assert "temperature" not in body["inferenceConfig"]
    assert body["toolConfig"]["toolChoice"] == {"auto": {}}
    assert body["additionalModelRequestFields"] == {"thinking": {"type": "between_tools"}}


def test_haiku_5_5_rules():
    from gateway.llm.bedrock_wire import build_converse_body
    body = build_converse_body(_rules_request(), max_output_tokens=200,
                               model="global.anthropic.claude-haiku-5-5")
    assert "temperature" not in body["inferenceConfig"]
    assert body["toolConfig"]["toolChoice"] == {"any": {}}
    assert body["additionalModelRequestFields"] == {"thinking": {"type": "disabled"}}


def test_other_models_untouched():
    from gateway.llm.bedrock_wire import build_converse_body
    body = build_converse_body(_rules_request(), max_output_tokens=200,
                               model="amazon.nova-lite-v1:0")
    assert body["inferenceConfig"]["temperature"] == 0.3
    assert body["toolConfig"]["toolChoice"] == {"any": {}}
    assert "additionalModelRequestFields" not in body
