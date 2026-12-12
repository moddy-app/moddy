"""Amazon Bedrock Converse wire format <-> neutral LLM types (pure, no network).

Used by ``gateway/adapters/bedrock.py``. One request shape for every model
Bedrock hosts (Claude, Llama, Mistral, Nova, …): ``POST /model/{id}/converse``.

Translation rules (the parts that are not a 1:1 rename):

- **System messages.** The leading ``system`` messages go to the top-level
  ``system`` field. A ``system`` message *later* in the conversation (the
  Shades reminder after the context, the linter's regeneration note) keeps its
  position: it becomes a text block of a ``user`` message, tagged
  ``[System note]``. Converse has no mid-conversation system role.
- **Alternation.** Converse wants user / assistant turns alternating, starting
  with ``user``. Consecutive same-role messages are merged into one message
  (several content blocks); ``tool`` results become ``toolResult`` blocks of a
  ``user`` message. Empty text blocks are dropped (Converse refuses them).
- **Prompt cache.** With ``cache_hint`` set and caching on, a ``cachePoint``
  block closes the leading system blocks: the byte-stable Shades prefix
  (``shades/prompt.py``) is then billed at the cache-read price. A request
  with tools gets a second one at the end of its messages: the next call of a
  tool loop (or a regeneration) starts with that whole request and reads it
  from the cache (the provider looks back from each point for the longest
  cached prefix, so one point at the end is enough on every call).
- **JSON output.** Structured output (``outputConfig``) depends on the model
  and rejects some schemas with a 400, so JSON mode is asked for in the system
  prompt instead and a surrounding Markdown code fence is stripped from the
  answer. Callers already validate what they parse.
- **tool_choice.** ``auto`` -> ``{"auto": {}}``, ``required`` -> ``{"any": {}}``,
  a tool name -> ``{"tool": {"name": …}}``. ``none`` has no Converse
  equivalent: the tools are left out, unless the history already holds tool
  blocks (Converse then demands ``toolConfig``), in which case ``auto`` is sent.
- **Thinking.** The catalogue entry's ``reasoning`` setting can turn the
  model's own thinking on (``adaptive``) where the model rules turn it off.
  The thought comes back as ``reasoningContent`` blocks: never in the text,
  kept opaque on the reply and replayed unchanged before the tool calls of
  the same assistant message on the next request.
- **Usage.** Converse's ``inputTokens`` excludes cached tokens; ours includes
  them: ``input_tokens = inputTokens + cacheReadInputTokens +
  cacheWriteInputTokens``, ``cached_input_tokens = cacheReadInputTokens``.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from .types import LLMMessage, LLMRequest, ProviderReply, ToolCall, Usage

SYSTEM_NOTE_PREFIX = "[System note]\n"
START_PLACEHOLDER = "(conversation start)"

JSON_INSTRUCTION = (
    "Answer with one JSON object only: no prose, no Markdown, no code fence."
)
JSON_SCHEMA_INSTRUCTION = JSON_INSTRUCTION + " It must match this JSON Schema:\n{schema}"

_STOP_MAP = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "guardrail_intervened": "content_filter",
    "content_filtered": "content_filter",
    "malformed_model_output": "error",
    "malformed_tool_use": "error",
}

# 4xx messages that mean "the content itself was refused" (some Bedrock
# models answer a filtered prompt with a ValidationException, not a stopReason).
_CONTENT_FILTER_MARKERS = ("content filter", "blocked by our content")

_FENCE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*\n(.*?)\n?```\s*$", re.DOTALL)


class InvalidProviderBody(ValueError):
    """Bedrock answered 2xx with a body we cannot read."""


# --------------------------------------------------------------------- request

def _text_block(text: str) -> Optional[dict]:
    return {"text": text} if text and text.strip() else None


def _tool_use_block(call: ToolCall) -> dict:
    # An invalid call from an earlier turn has no usable arguments: Converse
    # wants an object, so it gets an empty one (the tool result says why).
    return {"toolUse": {"toolUseId": call.id, "name": call.name,
                        "input": {} if call.invalid else dict(call.arguments)}}


def _blocks_for(msg: LLMMessage, *, as_note: bool = False) -> tuple[str, list[dict]]:
    """(converse role, content blocks) for one neutral message."""
    if msg.role == "tool":
        return "user", [{"toolResult": {
            "toolUseId": msg.tool_call_id or "",
            "content": [{"text": msg.content if msg.content.strip() else "(empty)"}],
        }}]
    if msg.role == "system":
        block = _text_block(SYSTEM_NOTE_PREFIX + msg.content) if msg.content.strip() else None
        return "user", [block] if block else []
    blocks: list[dict] = []
    if msg.role == "assistant" and msg.tool_calls and msg.reasoning:
        # The thought that led to these tool calls, replayed unchanged first.
        blocks.extend(dict(b) for b in msg.reasoning
                      if isinstance(b, dict) and "reasoningContent" in b)
    text = _text_block(msg.content)
    if text:
        blocks.append(text)
    if msg.role == "assistant" and msg.tool_calls:
        blocks.extend(_tool_use_block(c) for c in msg.tool_calls)
    return msg.role, blocks


def _has_tool_blocks(messages: list[dict]) -> bool:
    return any("toolUse" in b or "toolResult" in b
               for m in messages for b in m["content"])


# Per-model request rules (Claude 5.5 family on bedrock-runtime). Matched on
# the base id inside the inference profile id (``global.anthropic.claude-…``).
# - sampling: these models reject a non-default ``temperature`` (400);
# - forced tool choice (``any`` / ``tool``) is a 400 on Sonnet 5.5;
# - thinking is ON by default and its tokens count against ``maxTokens``:
#   short caps (gate: 200) would come back empty. Haiku 5.5 accepts
#   ``disabled`` (default effort ``medium``); Sonnet 5.5 rejects ``disabled``
#   and takes ``between_tools`` instead.
_MODEL_RULES: tuple[tuple[str, dict], ...] = (
    ("claude-sonnet-5-5", {"sampling": False, "forced_tools": False,
                           "fields": {"thinking": {"type": "between_tools"}}}),
    ("claude-haiku-5-5", {"sampling": False, "forced_tools": True,
                          "fields": {"thinking": {"type": "disabled"}}}),
)
_DEFAULT_RULES = {"sampling": True, "forced_tools": True, "fields": None}


def model_rules(model: Optional[str], reasoning: Optional[dict] = None) -> dict:
    """The request rules for a Bedrock model id (defaults: no restriction).

    ``reasoning`` (the catalogue entry's, ``{"mode": …, "effort": …}``) overrides
    the model's thinking default: ``adaptive`` leaves the model's own thinking on
    (no ``thinking`` field: these models think adaptively by default), with an
    optional effort; ``off`` sends the model's way of turning it off. Thinking
    on: a forced tool choice is downgraded to ``auto`` (Anthropic refuses forced
    tool use while thinking).
    """
    base = _DEFAULT_RULES
    for marker, rules in _MODEL_RULES:
        if model and marker in model:
            base = rules
            break
    mode = (reasoning or {}).get("mode", "default")
    if mode == "default" or base is _DEFAULT_RULES:
        return base
    if mode == "off":
        return base
    fields = {k: v for k, v in (base["fields"] or {}).items() if k != "thinking"}
    effort = (reasoning or {}).get("effort")
    if effort:
        fields["output_config"] = {"effort": effort}
    return {**base, "forced_tools": False, "fields": fields or None, "thinking": True}


def build_converse_body(
    request: LLMRequest,
    *,
    max_output_tokens: Optional[int],
    prompt_cache: bool = True,
    tail_cache: bool = True,
    model: Optional[str] = None,
    reasoning: Optional[dict] = None,
) -> dict:
    """Converse request body for ``request`` (the model id goes in the URL;
    ``model`` and ``reasoning`` only select the rules, see ``model_rules``)."""
    rules = model_rules(model, reasoning)
    msgs = list(request.messages)
    system: list[dict] = []
    while msgs and msgs[0].role == "system":
        block = _text_block(msgs.pop(0).content)
        if block:
            system.append(block)

    if request.response_format == "json":
        note = (JSON_SCHEMA_INSTRUCTION.format(
                    schema=json.dumps(request.json_schema, ensure_ascii=False))
                if request.json_schema else JSON_INSTRUCTION)
        system.append({"text": note})
    if prompt_cache and request.cache_hint and system:
        system.append({"cachePoint": {"type": "default"}})

    messages: list[dict] = []
    for msg in msgs:
        role, blocks = _blocks_for(msg)
        if not blocks:
            continue
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": blocks})
    if not messages or messages[0]["role"] != "user":
        messages.insert(0, {"role": "user", "content": [{"text": START_PLACEHOLDER}]})
    if (prompt_cache and tail_cache and request.cache_hint and request.tools
            and messages[-1]["role"] == "user"):
        # A turn with tools often calls the model again (tool loop, regeneration)
        # with this whole request as its prefix: a second cache point at its end
        # lets that next call read it at the cache price instead of resending it.
        messages[-1]["content"].append({"cachePoint": {"type": "default"}})

    body: dict[str, Any] = {"messages": messages}
    if system:
        body["system"] = system

    inference: dict[str, Any] = {}
    if max_output_tokens:
        inference["maxTokens"] = max_output_tokens
    if request.temperature is not None and rules["sampling"]:
        inference["temperature"] = request.temperature
    if inference:
        body["inferenceConfig"] = inference

    choice = request.tool_choice or "auto"
    if request.tools and (choice != "none" or _has_tool_blocks(messages)):
        tool_config: dict[str, Any] = {"tools": [
            {"toolSpec": {"name": t.name, "description": t.description,
                          "inputSchema": {"json": t.parameters}}}
            for t in request.tools
        ]}
        if choice not in ("auto", "none") and not rules["forced_tools"]:
            # The model refuses a forced choice: ask, do not force.
            tool_config["toolChoice"] = {"auto": {}}
        elif choice == "required":
            tool_config["toolChoice"] = {"any": {}}
        elif choice in ("auto", "none"):
            tool_config["toolChoice"] = {"auto": {}}
        else:
            tool_config["toolChoice"] = {"tool": {"name": choice}}
        body["toolConfig"] = tool_config
    if rules["fields"]:
        body["additionalModelRequestFields"] = json.loads(json.dumps(rules["fields"]))
    return body


# -------------------------------------------------------------------- response

def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def parse_usage(raw: Any) -> Usage:
    if not isinstance(raw, dict):
        return Usage()
    fresh = _int(raw.get("inputTokens"))
    read = _int(raw.get("cacheReadInputTokens"))
    write = _int(raw.get("cacheWriteInputTokens"))
    return Usage(input_tokens=fresh + read + write,
                 output_tokens=_int(raw.get("outputTokens")),
                 cached_input_tokens=read)


def strip_code_fence(text: str) -> str:
    match = _FENCE.match(text)
    return match.group(1).strip() if match else text


def parse_converse_response(data: Any, *, json_mode: bool = False) -> ProviderReply:
    """Converse response -> ProviderReply. InvalidProviderBody if unreadable."""
    if not isinstance(data, dict):
        raise InvalidProviderBody("response is not a JSON object")
    output = data.get("output")
    message = output.get("message") if isinstance(output, dict) else None
    if not isinstance(message, dict) or not isinstance(message.get("content"), list):
        raise InvalidProviderBody("response has no output message")

    texts: list[str] = []
    calls: list[ToolCall] = []
    reasoning: list[dict] = []
    for index, block in enumerate(message["content"]):
        if not isinstance(block, dict):
            continue
        if isinstance(block.get("reasoningContent"), dict):
            # The model's separate thought: never part of the answer, kept
            # (opaque) to replay with the tool calls it led to.
            reasoning.append({"reasoningContent": block["reasoningContent"]})
            continue
        if isinstance(block.get("text"), str):
            texts.append(block["text"])
        use = block.get("toolUse")
        if isinstance(use, dict):
            call_id = use.get("toolUseId") if isinstance(use.get("toolUseId"), str) \
                else f"call_{index}"
            name = use.get("name") if isinstance(use.get("name"), str) else ""
            call = ToolCall.decode(call_id, name, use.get("input"))
            if not name:
                call = call.model_copy(update={"invalid": True,
                                               "error": "tool call without a name"})
            calls.append(call)

    text = "".join(texts)
    if json_mode:
        text = strip_code_fence(text)

    raw_stop = data.get("stopReason")
    finish = _STOP_MAP.get(raw_stop) if isinstance(raw_stop, str) else None
    if finish is None:
        finish = "tool_calls" if calls else ("stop" if text else "error")
    if calls and finish == "stop":
        finish = "tool_calls"
    if finish == "content_filter":
        text, calls = "", []

    return ProviderReply(text=text, tool_calls=calls,
                         usage=parse_usage(data.get("usage")), finish_reason=finish,
                         reasoning=reasoning if calls else [])


def error_message(body_text: str) -> str:
    try:
        data = json.loads(body_text)
    except (TypeError, ValueError):
        return body_text or ""
    if isinstance(data, dict):
        for key in ("message", "Message"):
            if isinstance(data.get(key), str):
                return data[key]
    return body_text or ""


def is_content_filter_error(body_text: str) -> bool:
    """True when a 4xx body says the content itself was refused."""
    msg = error_message(body_text).casefold()
    return any(marker in msg for marker in _CONTENT_FILTER_MARKERS)
