"""Neutral LLM types: serialisation round trip and tool-argument decoding."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from gateway.llm.types import LLMMessage, LLMRequest, LLMResponse, ToolCall, ToolSpec, Usage


class TestToolCallDecode:
    def test_json_string_is_decoded(self):
        call = ToolCall.decode("c1", "get_weather", '{"city": "Paris"}')
        assert call.arguments == {"city": "Paris"} and not call.invalid

    def test_dict_is_kept(self):
        assert ToolCall.decode("c1", "x", {"a": 1}).arguments == {"a": 1}

    @pytest.mark.parametrize("raw", [None, "", "   "])
    def test_no_arguments_is_a_valid_empty_call(self, raw):
        call = ToolCall.decode("c1", "ping", raw)
        assert call.arguments == {} and not call.invalid

    def test_invalid_json_is_marked_not_raised(self):
        call = ToolCall.decode("c1", "x", '{"city": "Par')
        assert call.invalid and call.arguments == {}
        assert call.raw_arguments == '{"city": "Par'
        assert "invalid JSON" in call.error

    @pytest.mark.parametrize("raw", ["[1, 2]", "42", '"text"'])
    def test_non_object_json_is_invalid(self, raw):
        call = ToolCall.decode("c1", "x", raw)
        assert call.invalid and "not an object" in call.error

    def test_unexpected_type_is_invalid(self):
        assert ToolCall.decode("c1", "x", 12).invalid


class TestRequest:
    def test_round_trip(self):
        req = LLMRequest(
            role="turn",
            messages=[
                LLMMessage(role="system", content="s"),
                LLMMessage(role="assistant", content="",
                           tool_calls=[ToolCall(id="c", name="t", arguments={"a": 1})]),
                LLMMessage(role="tool", content="ok", tool_call_id="c"),
            ],
            tools=[ToolSpec(name="t", description="d")],
            response_format="json",
            guild_id=123, correlation_id="cid",
        )
        again = LLMRequest.model_validate(req.model_dump(mode="json"))
        assert again == req
        assert again.tools[0].parameters == {"type": "object", "properties": {}}

    def test_role_is_required_and_not_blank(self):
        with pytest.raises(ValidationError):
            LLMRequest(role=" ", messages=[])

    def test_unknown_message_role_rejected(self):
        with pytest.raises(ValidationError):
            LLMMessage(role="developer", content="x")

    def test_max_output_tokens_positive(self):
        with pytest.raises(ValidationError):
            LLMRequest(role="turn", messages=[], max_output_tokens=0)


def test_usage_total_and_response_defaults():
    assert Usage(input_tokens=10, output_tokens=5).total_tokens == 15
    resp = LLMResponse()
    assert resp.cost_micros == 0 and isinstance(resp.cost_micros, int)
    assert resp.finish_reason == "stop"
