"""OpenAI Chat Completions wire format <-> neutral LLM types (pure, no network).

Shared by the OpenAI adapter (``gateway/adapters/openai.py``) and the generic
OpenAI-compatible adapter (``gateway/adapters/openai_compat.py``): they differ
only by base URL, key and a couple of OpenAI-only knobs (reasoning parameters,
``prompt_cache_key``), passed in as flags.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from .types import (
    LLMMessage,
    LLMRequest,
    ModerationVerdict,
    ProviderReply,
    ToolCall,
    Usage,
)

_FINISH_MAP = {
    "stop": "stop",
    "length": "length",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "content_filter": "content_filter",
}

# Error codes OpenAI-compatible APIs use when the *content* was refused
# (Azure OpenAI's content filter, OpenAI's policy refusals on some endpoints).
_CONTENT_FILTER_CODES = frozenset({"content_filter", "content_policy_violation"})


class InvalidProviderBody(ValueError):
    """The provider answered 2xx with a body we cannot read."""


def _message_to_wire(msg: LLMMessage) -> dict:
    out: dict[str, Any] = {"role": msg.role}
    if msg.role == "assistant" and msg.tool_calls:
        out["content"] = msg.content or None
        out["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": (call.raw_arguments if call.invalid and call.raw_arguments
                                  else json.dumps(call.arguments, ensure_ascii=False)),
                },
            }
            for call in msg.tool_calls
        ]
    else:
        out["content"] = msg.content
    if msg.role == "tool":
        out["tool_call_id"] = msg.tool_call_id or ""
    if msg.name and msg.role in ("user", "assistant", "system"):
        out["name"] = msg.name
    return out


def build_chat_body(
    request: LLMRequest,
    *,
    model: str,
    max_output_tokens: Optional[int],
    use_max_completion_tokens: bool = False,
    send_prompt_cache_key: bool = False,
) -> dict:
    """Chat Completions request body for ``request`` on ``model``."""
    body: dict[str, Any] = {
        "model": model,
        "messages": [_message_to_wire(m) for m in request.messages],
    }
    if request.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in request.tools
        ]
        choice = request.tool_choice or "auto"
        if choice in ("auto", "none", "required"):
            body["tool_choice"] = choice
        else:
            body["tool_choice"] = {"type": "function", "function": {"name": choice}}
    if request.response_format == "json":
        if request.json_schema:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "response", "schema": request.json_schema},
            }
        else:
            body["response_format"] = {"type": "json_object"}
    if request.temperature is not None:
        body["temperature"] = request.temperature
    if max_output_tokens:
        key = "max_completion_tokens" if use_max_completion_tokens else "max_tokens"
        body[key] = max_output_tokens
    if send_prompt_cache_key and request.cache_hint:
        body["prompt_cache_key"] = request.cache_hint
    return body


def parse_usage(raw: Any) -> Usage:
    if not isinstance(raw, dict):
        return Usage()
    details = raw.get("prompt_tokens_details") or {}
    cached = details.get("cached_tokens", 0) if isinstance(details, dict) else 0

    def _int(v) -> int:
        return v if isinstance(v, int) and v >= 0 else 0

    return Usage(
        input_tokens=_int(raw.get("prompt_tokens")),
        output_tokens=_int(raw.get("completion_tokens")),
        cached_input_tokens=_int(cached),
    )


def parse_chat_response(data: Any) -> ProviderReply:
    """Chat Completions response -> ProviderReply. InvalidProviderBody if unreadable."""
    if not isinstance(data, dict):
        raise InvalidProviderBody("response is not a JSON object")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise InvalidProviderBody("response has no choices")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict):
        raise InvalidProviderBody("choice has no message")

    text = message.get("content")
    if not isinstance(text, str):
        text = ""
    calls: list[ToolCall] = []
    for index, raw in enumerate(message.get("tool_calls") or []):
        if not isinstance(raw, dict):
            continue
        fn = raw.get("function") if isinstance(raw.get("function"), dict) else {}
        call_id = raw.get("id") if isinstance(raw.get("id"), str) else f"call_{index}"
        name = fn.get("name") if isinstance(fn.get("name"), str) else ""
        call = ToolCall.decode(call_id, name, fn.get("arguments"))
        if not name:
            call = call.model_copy(update={"invalid": True, "error": "tool call without a name"})
        calls.append(call)

    raw_finish = choice.get("finish_reason")
    finish = _FINISH_MAP.get(raw_finish) if isinstance(raw_finish, str) else None
    if finish is None:
        # Unknown / missing reason: an answer that carries something is a stop.
        finish = "tool_calls" if calls else ("stop" if text else "error")
    if calls and finish == "stop":
        finish = "tool_calls"

    return ProviderReply(
        text=text,
        tool_calls=calls,
        usage=parse_usage(data.get("usage")),
        finish_reason=finish,
        model=data.get("model") if isinstance(data.get("model"), str) else "",
    )


def is_content_filter_error(body_text: str) -> bool:
    """True when a 4xx body says the content itself was refused."""
    try:
        data = json.loads(body_text)
    except (TypeError, ValueError):
        return False
    err = data.get("error") if isinstance(data, dict) else None
    if not isinstance(err, dict):
        return False
    return err.get("code") in _CONTENT_FILTER_CODES or err.get("type") in _CONTENT_FILTER_CODES


def content_filtered_reply(model: str) -> ProviderReply:
    return ProviderReply(text="", finish_reason="content_filter", model=model)


def build_moderation_body(text: str, *, model: str) -> dict:
    return {"model": model, "input": text}


def parse_moderation_response(data: Any, *, provider: str, model: str) -> ModerationVerdict:
    if not isinstance(data, dict):
        raise InvalidProviderBody("moderation response is not a JSON object")
    results = data.get("results")
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        raise InvalidProviderBody("moderation response has no results")
    first = results[0]
    scores = first.get("category_scores") or {}
    categories = {
        str(k): float(v) for k, v in scores.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    } if isinstance(scores, dict) else {}
    return ModerationVerdict(
        flagged=bool(first.get("flagged", False)),
        categories=categories,
        provider=provider,
        model=data.get("model") if isinstance(data.get("model"), str) else model,
    )
