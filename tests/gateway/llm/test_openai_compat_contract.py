"""Contract test of the OpenAI-compatible adapter, on recorded replies.

Layout of ``fixtures/`` (meant to be reused by every future adapter):

- ``cases/<name>.json``      neutral: the ``LLMRequest`` and the expected
                             neutral outcome (``LLMResponse`` fields, or the
                             typed gateway error).
- ``openai_compat/<name>.json`` the provider's recorded HTTP reply for that
                             case (+ optional ``expect_request``: a subset of
                             the body the adapter must send).

A new provider adds ``fixtures/<provider>/<name>.json`` for every case and a
test like this one. No real network call anywhere: the HTTP session is a fake.
Every call goes through the real ``GatewayExecutor`` (no retries) so the
errors checked are the final typed ones callers see.
"""

from __future__ import annotations

import pytest

from gateway import errors
from gateway.adapters.openai import OpenAIAdapter
from gateway.adapters.openai_compat import OpenAICompatAdapter
from gateway.llm.types import LLMRequest
from gateway.spec import CallSpec

from tests.gateway.llm.llm_fakes import (
    FakeSession,
    case_names,
    load_case,
    load_reply,
    make_executor,
    subset_match,
)

PRICING = {"in": 400_000, "out": 1_600_000, "cached_in": 100_000}
MODEL = "test-model"


def _adapter(kind: str, reply: dict):
    if kind == "openai":
        adapter = OpenAIAdapter("sk-test")
    else:
        adapter = OpenAICompatAdapter("compat", "key-test", "https://llm.example/v1")
    adapter._session = FakeSession(reply)
    return adapter


def _spec(adapter, req: LLMRequest) -> CallSpec:
    return CallSpec(
        provider=adapter.provider,
        operation="llm_complete",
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


@pytest.mark.parametrize("kind", ["compat", "openai"])
@pytest.mark.parametrize("name", case_names())
async def test_recorded_case(kind, name):
    case = load_case(name)
    reply = load_reply("openai_compat", name)
    adapter = _adapter(kind, reply)
    executor = make_executor({adapter.provider: adapter})
    req = LLMRequest.model_validate(case["request"])
    expect = case["expect"]

    if "error" in expect:
        with pytest.raises(getattr(errors, expect["error"])) as info:
            await executor.execute(_spec(adapter, req))
        if "status" in expect:
            assert info.value.status == expect["status"]
        return

    out = await executor.execute(_spec(adapter, req))
    assert out.text == expect["text"]
    assert out.finish_reason == expect["finish_reason"]
    got_calls = [
        {"id": c.id, "name": c.name, "arguments": c.arguments, "invalid": c.invalid}
        for c in out.tool_calls
    ]
    assert got_calls == expect["tool_calls"]
    if "usage" in expect:
        assert out.usage.model_dump() == expect["usage"]

    if "expect_request" in reply:
        url, body = adapter._session.requests[0]
        assert url.endswith("/chat/completions")
        # MODEL is not a reasoning model: the OpenAI adapter's knob translation
        # leaves the body as built, so both adapters must send the same subset.
        assert subset_match(reply["expect_request"], body), body
        assert body["model"] == MODEL


def test_every_case_has_a_recorded_reply():
    from tests.gateway.llm.llm_fakes import FIXTURES
    recorded = sorted(p.stem for p in (FIXTURES / "openai_compat").glob("*.json"))
    assert recorded == case_names()


class TestOpenAISpecifics:
    async def test_reasoning_model_gets_max_completion_tokens(self):
        adapter = _adapter("openai", load_reply("openai_compat", "text_simple"))
        executor = make_executor({"openai": adapter})
        req = LLMRequest.model_validate(load_case("text_simple")["request"])
        spec = _spec(adapter, req)
        spec.model = "gpt-5.6-luna"
        await executor.execute(spec)
        body = adapter._session.requests[0][1]
        assert body["max_completion_tokens"] == 50 and "max_tokens" not in body
        assert "temperature" not in body and body["reasoning_effort"] == "none"

    async def test_cache_hint_only_sent_to_openai(self):
        req = LLMRequest(role="turn", messages=[{"role": "user", "content": "x"}],
                         cache_hint="shade:prefix:v1")
        for kind, expected in (("openai", "shade:prefix:v1"), ("compat", None)):
            adapter = _adapter(kind, load_reply("openai_compat", "text_simple"))
            await make_executor({adapter.provider: adapter}).execute(_spec(adapter, req))
            assert adapter._session.requests[0][1].get("prompt_cache_key") == expected

    async def test_tool_history_is_translated(self):
        req = LLMRequest.model_validate({
            "role": "turn",
            "messages": [
                {"role": "user", "content": "weather?"},
                {"role": "assistant", "content": "",
                 "tool_calls": [{"id": "c1", "name": "get_weather", "arguments": {"city": "Paris"}}]},
                {"role": "tool", "content": "sunny", "tool_call_id": "c1"},
            ],
        })
        adapter = _adapter("compat", load_reply("openai_compat", "text_simple"))
        await make_executor({"compat": adapter}).execute(_spec(adapter, req))
        msgs = adapter._session.requests[0][1]["messages"]
        assert msgs[1]["tool_calls"][0]["function"] == {
            "name": "get_weather", "arguments": '{"city": "Paris"}'}
        assert msgs[1]["content"] is None
        assert msgs[2] == {"role": "tool", "content": "sunny", "tool_call_id": "c1"}

    async def test_existing_chat_operation_untouched(self):
        reply = load_reply("openai_compat", "text_simple")
        adapter = _adapter("openai", reply)
        spec = CallSpec(provider="openai", operation="chat", model="gpt-4.1-mini",
                        payload={"messages": [{"role": "user", "content": "x"}]},
                        quota=[], call_type="t", correlation_id="c")
        # AIClient's chat path still works the same through the shared adapter.
        adapter._session = _LegacySession(reply)
        assert await make_executor({"openai": adapter}).execute(spec) == "Hi there!"


class _LegacySession:
    """The legacy chat path reads ``resp.json()``; give it that."""

    closed = False

    def __init__(self, reply):
        self._reply = reply

    def post(self, url, json=None, **_):
        reply = self._reply

        class _R:
            status = reply["status"]
            headers = {}

            async def json(self_inner):
                return reply["body"]

            async def text(self_inner):
                return ""

            async def __aenter__(self_inner):
                return self_inner

            async def __aexit__(self_inner, *exc):
                return False

        return _R()


class TestModeration:
    async def test_verdict_parsed(self):
        reply = {"status": 200, "body": {"id": "m", "model": "omni-moderation-latest", "results": [
            {"flagged": True, "categories": {"harassment": True},
             "category_scores": {"harassment": 0.91, "violence": 0.02}}]}}
        adapter = _adapter("openai", reply)
        spec = CallSpec(provider="openai", operation="llm_moderate",
                        model="omni-moderation-latest", payload={"text": "you idiot"},
                        quota=[], call_type="llm_moderation", correlation_id="c")
        verdict = await make_executor({"openai": adapter}).execute(spec)
        assert verdict.flagged and verdict.categories == {"harassment": 0.91, "violence": 0.02}
        assert verdict.provider == "openai"
        url, body = adapter._session.requests[0]
        assert url.endswith("/moderations")
        assert body == {"model": "omni-moderation-latest", "input": "you idiot"}

    async def test_unreadable_moderation_is_typed(self):
        adapter = _adapter("openai", {"status": 200, "body": {"results": []}})
        spec = CallSpec(provider="openai", operation="llm_moderate", model="m",
                        payload={"text": "x"}, quota=[], call_type="llm_moderation",
                        correlation_id="c")
        with pytest.raises(errors.ProviderError) as info:
            await make_executor({"openai": adapter}).execute(spec)
        assert info.value.status == 502


async def test_connection_error_is_typed_and_retriable():
    import aiohttp

    class _Broken:
        closed = False

        def post(self, *a, **k):
            raise aiohttp.ClientConnectionError("refused")

    adapter = OpenAICompatAdapter("compat", None, "https://llm.example/v1")
    adapter._session = _Broken()
    req = LLMRequest(role="turn", messages=[{"role": "user", "content": "x"}])
    with pytest.raises(errors.ProviderError) as info:
        await make_executor({"compat": adapter}).execute(_spec(adapter, req))
    assert info.value.status == 503


async def test_content_is_never_sent_to_the_staff_webhook():
    from tests.gateway.llm.llm_fakes import RecordingLog
    log = RecordingLog()
    adapter = _adapter("compat", load_reply("openai_compat", "text_simple"))
    req = LLMRequest.model_validate(load_case("text_simple")["request"])
    await make_executor({"compat": adapter}, log=log).execute(_spec(adapter, req))
    assert log.calls[0]["request_payload"] is None
    assert log.calls[0]["response_data"] is None
    assert log.calls[0]["tokens_cached"] == 12
