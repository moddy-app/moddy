"""Debug export of a channel's shade turns (``/dev shades export``) — pure.

What a developer sends to whoever debugs a shade: for each recorded turn
(``shade_turns``), the outcome, model, tier, cost, every verdict (gate,
language, lint, leak, output check, guardrails…), the tool calls and their
results, what each model call answered, what was finally sent — and the full
prompt the model received. Plus the channel's recent messages (perception
ring), the live conversations and the switches in force.

Two renderings of the same data: :func:`build` (a JSON-ready dict, complete)
and :func:`to_markdown` (readable, the prompt's long system text folded).

No Discord, no database, no network: the staff command gathers the inputs.
The content is members' messages: a **Moddy dev** tool only (the command is
``CommandType.DEV``), sent ephemeral on slash.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

FORMAT = 1
#: Characters of a system message shown in the Markdown (the JSON keeps all).
SYSTEM_PREVIEW = 600
#: Characters of any other prompt message shown in the Markdown.
MESSAGE_PREVIEW = 6000


def _decode_blob(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray, memoryview)):
        raw = bytes(raw).decode("utf-8", errors="replace")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return raw
    return raw


def _jsonish(value: Any) -> Any:
    """asyncpg gives jsonb columns as text: parse them back."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _iso(value: Any) -> Optional[str]:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, (int, float)) and value > 0:
        # epoch seconds, or milliseconds (perception)
        seconds = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    return None if value is None else str(value)


def turn_entry(row: Mapping[str, Any]) -> Dict[str, Any]:
    """One ``shade_turns`` row (blobs decompressed) as an export entry."""
    output = _decode_blob(row.get("output")) or {}
    prompt = _decode_blob(row.get("input")) or {}
    if not isinstance(output, dict):
        output = {"raw": output}
    if not isinstance(prompt, dict):
        prompt = {"raw": prompt}
    messages = prompt.get("messages") or []
    tool_results = [m for m in messages if isinstance(m, dict) and m.get("role") == "tool"]
    return {
        "turn_id": row.get("id"),
        "at": _iso(row.get("created_at")),
        "conversation_id": row.get("conversation_id"),
        "chapter": row.get("chapter"),
        "turn_index": row.get("turn_index"),
        "kind": row.get("kind"),
        "outcome": row.get("outcome"),
        "requester_id": row.get("requester_id"),
        "participants": list(row.get("participants") or []),
        "shade_id": row.get("shade_id"),
        "provider": row.get("provider"),
        "model": row.get("model"),
        "tier": row.get("tier"),
        "versions": {"prompt": row.get("prompt_version"), "charter": row.get("charter_version"),
                     "catalog": row.get("catalog_version")},
        "usage": {"tokens_in": row.get("tokens_in"), "tokens_out": row.get("tokens_out"),
                  "tokens_cached": row.get("tokens_cached"),
                  "cost_micros": row.get("cost_micros"), "latency_ms": row.get("latency_ms")},
        "flagged": bool(row.get("flagged")),
        "flag_reason": row.get("flag_reason"),
        "verdicts": _jsonish(row.get("verdicts")) or {},
        "actions": _jsonish(row.get("actions")) or [],
        "sent_text": output.get("final") or "",
        "sent_ids": output.get("sent_ids") or [],
        "error": output.get("error"),
        "error_kind": output.get("error_kind"),
        "error_detail": output.get("error_detail"),
        "model_calls": output.get("responses") or [
            {"text": t} for t in (output.get("model_texts") or [])],
        "tool_results": [{"tool_call_id": m.get("tool_call_id"), "name": m.get("name"),
                          "content": m.get("content")} for m in tool_results],
        "prompt": {"cache_hint": prompt.get("cache_hint"), "messages": messages},
    }


def message_entry(msg: Any) -> Dict[str, Any]:
    """One perceived message (newest-first ring) as an export entry."""
    get = (lambda k: msg.get(k)) if isinstance(msg, Mapping) else (lambda k: getattr(msg, k, None))
    return {
        "message_id": get("message_id"), "at": _iso(get("created_at")),
        "author_id": get("author_id"), "author": get("author_name"),
        "content": get("content") or "",
        "reply_to_id": get("reply_to_id"), "mentions_bot": bool(get("mentions_bot")),
        "attachments": [k for k in ("has_image", "has_voice", "has_attachment") if get(k)],
    }


def conversation_entry(conv: Any) -> Dict[str, Any]:
    raw = conv.to_json() if hasattr(conv, "to_json") else conv
    data = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
    data.pop("v", None)
    return data


def build(*, meta: Mapping[str, Any], turns: Iterable[Mapping[str, Any]],
          ring: Sequence[Any] = (), conversations: Sequence[Any] = ()) -> Dict[str, Any]:
    """The whole export (JSON-ready)."""
    return {
        "format": FORMAT,
        "meta": dict(meta),
        "turns": [turn_entry(r) for r in turns],
        # The ring is newest first: the export reads oldest first.
        "channel_messages": [message_entry(m) for m in reversed(list(ring))],
        "conversations": [conversation_entry(c) for c in conversations],
    }


def to_json(export: Mapping[str, Any]) -> str:
    return json.dumps(export, ensure_ascii=False, indent=2, default=str)


def _fence(text: str) -> str:
    body = (text or "").replace("```", "ʼʼʼ")
    return f"```\n{body}\n```"


def _cut(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit] + f"\n… ({len(text) - limit} more characters in the JSON)"


def _usd(micros: Optional[int]) -> str:
    return f"${(micros or 0) / 1_000_000:.5f}"


def _prompt_message(m: Mapping[str, Any]) -> List[str]:
    role = m.get("role")
    lines = []
    if role == "assistant" and m.get("tool_calls"):
        calls = ", ".join(f"{c.get('name')}({json.dumps(c.get('arguments'), ensure_ascii=False)})"
                          for c in m.get("tool_calls") or [])
        lines.append(f"**assistant → tools:** {calls}")
        if (m.get("content") or "").strip():
            lines.append(_fence(_cut(m.get("content"), MESSAGE_PREVIEW)))
        return lines
    if role == "tool":
        lines.append(f"**tool result ({m.get('name')}):**")
        lines.append(_fence(_cut(m.get("content") or "", MESSAGE_PREVIEW)))
        return lines
    limit = SYSTEM_PREVIEW if role == "system" else MESSAGE_PREVIEW
    lines.append(f"**{role}:**")
    lines.append(_fence(_cut(m.get("content") or "", limit)))
    return lines


def _turn_markdown(turn: Mapping[str, Any]) -> List[str]:
    out: List[str] = []
    out.append("")
    usage = turn.get("usage") or {}
    out.append(f"### Turn {turn.get('turn_id')} — `{turn.get('outcome')}` "
               f"({turn.get('kind')}) · `{turn.get('at')}`")
    out.append(f"- requester `{turn.get('requester_id')}` · conversation "
               f"`{turn.get('conversation_id')}` · index `{turn.get('turn_index')}`")
    out.append(f"- `{turn.get('provider')}:{turn.get('model')}` · tier `{turn.get('tier')}`"
               f" · in `{usage.get('tokens_in')}` (cached `{usage.get('tokens_cached')}`)"
               f" · out `{usage.get('tokens_out')}` · {_usd(usage.get('cost_micros'))}"
               f" · `{usage.get('latency_ms')} ms`")
    if turn.get("flagged"):
        out.append(f"- **flagged**: `{turn.get('flag_reason')}`")
    if turn.get("error") or turn.get("error_kind"):
        out.append(f"- **error**: `{turn.get('error')}` `{turn.get('error_kind') or ''}` "
                   f"{turn.get('error_detail') or ''}".rstrip())
    out.append("")
    out.append("**Sent:**")
    out.append(_fence(turn.get("sent_text") or "(nothing)"))
    out.append("**Verdicts:**")
    out.append(_fence(json.dumps(turn.get("verdicts") or {}, ensure_ascii=False, indent=1,
                                 default=str)))
    if turn.get("actions"):
        out.append("**Actions:**")
        out.append(_fence(json.dumps(turn.get("actions"), ensure_ascii=False, indent=1,
                                     default=str)))
    calls = turn.get("model_calls") or []
    out.append(f"**Model calls ({len(calls)}):**")
    for i, call in enumerate(calls, 1):
        tools = ", ".join(f"{c.get('name')}({json.dumps(c.get('arguments'), ensure_ascii=False)})"
                          for c in call.get("tool_calls") or [])
        head = (f"{i}. finish `{call.get('finish_reason')}` · `{call.get('model')}`"
                f" · thought blocks `{call.get('thought_blocks', 0)}`"
                f" · out `{call.get('tokens_out')}`")
        out.append(head + (f" · tools: {tools}" if tools else ""))
        if (call.get("text") or "").strip():
            out.append(_fence(_cut(call.get("text"), MESSAGE_PREVIEW)))
    prompt_messages = (turn.get("prompt") or {}).get("messages") or []
    out.append("")
    out.append(f"<details><summary>Prompt sent to the model ({len(prompt_messages)} messages; "
               f"system text cut at {SYSTEM_PREVIEW} chars, full in the JSON)</summary>")
    out.append("")
    for m in prompt_messages:
        out.extend(_prompt_message(m))
    out.append("")
    out.append("</details>")
    return out


def _meta_lines(meta: Mapping[str, Any]) -> List[str]:
    out = []
    for key in ("guild_name", "guild_id", "channel_id", "generated_at", "generated_by",
                "commit", "catalog_version", "guard_mode", "shade", "module_state"):
        if meta.get(key) not in (None, ""):
            out.append(f"- **{key}**: `{meta.get(key)}`")
    for key in ("models", "reasoning", "settings"):
        if meta.get(key):
            out.append(f"- **{key}**: `{json.dumps(meta[key], ensure_ascii=False)}`")
    out.append("")
    return out


def _message_lines(messages: Sequence[Mapping[str, Any]], *, mark: Any = None) -> List[str]:
    out = [f"## Channel messages ({len(messages)}, oldest first)", ""]
    for m in messages:
        flags = " ".join(f"[{a}]" for a in m.get("attachments") or [])
        reply = f" ↩{m['reply_to_id']}" if m.get("reply_to_id") else ""
        here = " **← this call**" if mark is not None and m.get("message_id") == mark else ""
        out.append(f"- `{m.get('at')}` **{m.get('author')}** (`{m.get('author_id')}`)"
                   f"{reply}: {(m.get('content') or '').replace(chr(10), ' ⏎ ')} {flags}".rstrip()
                   + here)
    out.append("")
    return out


def _conversation_lines(convs: Sequence[Mapping[str, Any]]) -> List[str]:
    out = ["", f"## Live conversations ({len(convs)})"]
    for c in convs:
        out.append(f"- `{c.get('id')}` · chapter `{c.get('chapter')}` · turns "
                   f"`{c.get('turn_count')}` · asleep `{c.get('asleep_at')}` · silenced "
                   f"`{c.get('silenced')}` · summary: {c.get('summary') or '-'}")
    out.append("")
    return out


def to_markdown(export: Mapping[str, Any]) -> str:
    """Readable version: what happened in each turn, then the prompt."""
    meta = export.get("meta") or {}
    out = [f"# Shades debug export — #{meta.get('channel_name') or meta.get('channel_id')}",
           ""]
    out.extend(_meta_lines(meta))
    out.extend(_message_lines(export.get("channel_messages") or []))
    turns = export.get("turns") or []
    out.append(f"## Turns ({len(turns)}, oldest first)")
    for turn in turns:
        out.extend(_turn_markdown(turn))
    out.extend(_conversation_lines(export.get("conversations") or []))
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# One turn (the team Debug button under a shade message)
# --------------------------------------------------------------------------- #

def build_single(*, debug_id: str, meta: Mapping[str, Any], snapshot: Mapping[str, Any],
                 live: Mapping[str, Any], turn: Optional[Mapping[str, Any]] = None,
                 ring: Sequence[Any] = (), conversations: Sequence[Any] = ()) -> Dict[str, Any]:
    """One turn, everything known about it (JSON-ready)."""
    from shades import debug_button

    outcome = snapshot.get("outcome")
    return {
        "format": FORMAT,
        "debug_id": debug_id,
        "outcome": outcome,
        "why": debug_button.explain(outcome),
        "meta": dict(meta),
        # The decision as the turn ended: wake, attachment, gate, input checks,
        # tier, quota, credits, timings, messages sent.
        "decision": dict(snapshot),
        # The switches that silence a shade, read at the click.
        "live_state": dict(live),
        "turn": turn_entry(turn) if turn else None,
        "channel_messages": [message_entry(m) for m in reversed(list(ring))],
        "conversations": [conversation_entry(c) for c in conversations],
    }


def single_to_markdown(report: Mapping[str, Any]) -> str:
    meta = report.get("meta") or {}
    decision = report.get("decision") or {}
    out = [f"# Shades debug — `{report.get('outcome')}` · "
           f"#{meta.get('channel_name') or meta.get('channel_id')}", "",
           f"> {report.get('why')}", ""]
    for key in ("debug_id", "message_id", "author_id", "wake", "strength", "addressed",
                "reason", "conversation_id", "tier", "language", "duration_ms", "sent",
                "filtered"):
        value = report.get(key) if key == "debug_id" else decision.get(key)
        if value not in (None, "", []):
            out.append(f"- **{key}**: `{value}`")
    if decision.get("excerpt"):
        out.append(f"- **message**: {decision['excerpt']}")
    out.append("")
    out.append("## Decision (as the turn ended)")
    out.append(_fence(json.dumps(decision, ensure_ascii=False, indent=1, default=str)))
    out.append("## Live state (at the click)")
    out.append(_fence(json.dumps(report.get("live_state") or {}, ensure_ascii=False, indent=1,
                                 default=str)))
    out.append("## Context")
    out.extend(_meta_lines(meta))
    turn = report.get("turn")
    if turn:
        out.append("## Recorded turn")
        out.extend(_turn_markdown(turn))
        out.append("")
    else:
        out.append("_No recorded turn: the turn stopped before the model answered "
                   "(or the record is not written yet / failed)._")
        out.append("")
    out.extend(_message_lines(report.get("channel_messages") or [],
                              mark=decision.get("message_id")))
    out.extend(_conversation_lines(report.get("conversations") or []))
    return "\n".join(out)
