"""The brain: one shade turn, from prompt to checked text (PLAN §5.2, §3.6, §14.2).

:func:`run_turn` calls the ``turn`` role through ``bot.gateway.llm``, runs the
local linter (one regeneration at most), then the output safety hook, and
returns a :class:`TurnResult`. It sends nothing and holds no lock: the
service (``services/shades_service.py``) holds the conversation's turn lock
around it and renders the result.

Limits per turn (:class:`BrainLimits`): model iterations (6, for the actions
of P1-08), output tokens (by tier, from :func:`shades.prompt.output_cap`),
total duration (45 s). Past a limit the turn stops cleanly with an
``error`` / ``silence`` outcome — never an endless loop.

Outcomes (``shade_turns.outcome``): ``reply`` | ``silence`` |
``blocked_output`` | ``error`` | ``private`` (the model asked to answer in a
DM because context was withheld — only when ``TurnInput.private_allowed``).

**P1-08 hook — tools.** ``TurnInput.tools`` is passed to the model as is
(part 1: empty). When the model answers with ``tool_calls`` and a
``tool_handler`` is given, the handler runs them and returns one ``tool``
message per call; the loop then calls the model again (up to
``max_iterations``). Without a handler, ``tool_calls`` are ignored and the
text is used.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from shades import leak as leak_mod
from shades import prompt as prompt_mod
from shades import safety
from shades.personality import lint as lint_mod

logger = logging.getLogger("moddy.shades.brain")

ToolHandler = Callable[[list], Awaitable[list]]


@dataclass(frozen=True)
class BrainLimits:
    max_iterations: int = 6
    total_s: float = 45.0
    call_timeout_s: float = 30.0


@dataclass
class TurnInput:
    turn_id: str
    guild_id: int
    channel_id: int
    requester_id: int
    prompt: Any                      # shades.prompt.Prompt
    language: str = "en"
    max_output_tokens: int = 300
    long_request: bool = False
    tier: Optional[int] = None
    simulation: bool = False         # module state; speech is identical in part 1 (P1-08)
    tools: list = field(default_factory=list)   # P1-08: none when read_only
    emojis: str = "rarely"
    #: P2-08: the sheet's code-applied voice (``VoicePolicy``); None = part 1 defaults.
    policy: Any = None
    #: P2-08: lengths of the shade's previous messages in the conversation (linter).
    recent_lengths: list = field(default_factory=list)
    temperature: float = 0.8
    #: High injection score (``shades.safety``): P1-08 exposes no write action.
    read_only: bool = False
    #: Texts the model saw this turn: links / personal data found there may be repeated.
    context_texts: list = field(default_factory=list)
    #: Context was withheld for confidentiality (P1-07): the model may answer
    #: ``[private]`` and the service then answers the requester in a DM.
    private_allowed: bool = False
    #: Names the requester goes by (leak check: "Jules asks…" is reasoning).
    requester_names: list = field(default_factory=list)


@dataclass
class TurnResult:
    outcome: str                     # reply | silence | blocked_output | error | private
    text: str = ""
    responses: list = field(default_factory=list)   # LLMResponse per model call
    verdicts: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    #: ``config`` (the provider refuses access: key, permission, model) or
    #: ``transient``; ``error_detail`` is for the team only (shades/errors.py).
    error_kind: Optional[str] = None
    error_detail: str = ""
    iterations: int = 0
    sent_messages: list = field(default_factory=list)  # what the model received, last call

    def totals(self) -> Dict[str, Any]:
        """Summed usage of every model call of the turn (for ``shade_turns``)."""
        last = self.responses[-1] if self.responses else None
        return {
            "provider": getattr(last, "provider", None) or None,
            "model": getattr(last, "model", None) or None,
            "tier": getattr(last, "tier", None),
            "catalog_version": getattr(last, "catalog_version", None) or None,
            "tokens_in": sum(r.usage.input_tokens for r in self.responses),
            "tokens_out": sum(r.usage.output_tokens for r in self.responses),
            "tokens_cached": sum(r.usage.cached_input_tokens for r in self.responses),
            "cost_micros": sum(r.cost_micros for r in self.responses),
            "latency_ms": sum(r.latency_ms for r in self.responses),
        }


def _request(inp: TurnInput, messages: list):
    from gateway.llm.types import LLMRequest

    return LLMRequest(role="turn", messages=messages, tools=list(inp.tools),
                      temperature=inp.temperature, max_output_tokens=inp.max_output_tokens,
                      cache_hint=inp.prompt.cache_hint, guild_id=inp.guild_id,
                      user_id=inp.requester_id, correlation_id=inp.turn_id,
                      feature="conversation")


REGEN_NOTE = (
    "Your previous answer was not sent: it did not sound like you ({issues}). "
    "Write it again as yourself, in the same language, plain chat text, without "
    "those problems.{hints} Answer exactly [silence] if you have nothing to say."
)

#: Concrete corrections for the drift issues of the full linter (P2-08).
REGEN_HINTS = {
    "too_long": "Much shorter: this is a chat.",
    "address": "Use the address form your character uses (see PERSONALITY).",
    "never_says": "Without the words your character never uses.",
}


def regen_note(issues) -> str:
    hints = " ".join(REGEN_HINTS[i] for i in issues if i in REGEN_HINTS)
    return REGEN_NOTE.format(issues=", ".join(issues) or "tone",
                             hints=(" " + hints) if hints else "")


async def _generate(llm, inp: TurnInput, messages: list, result: TurnResult,
                    limits: BrainLimits, deadline: float, clock,
                    tool_handler: Optional[ToolHandler]) -> Optional[str]:
    """Model loop; returns the final text, or None when a limit was hit."""
    from gateway.llm.types import LLMMessage

    # A replayed thought is signed against the request prefix it came from,
    # tools included. tools.search adds tools during the turn: a thought from
    # an earlier tool list is then "bound to a different conversation" (Bedrock
    # 400), so it is dropped from the replay (the provider's own advice).
    bound: dict = {}
    for _ in range(limits.max_iterations):
        remaining = deadline - clock()
        if remaining <= 0:
            result.error = "deadline"
            return None
        tool_key = tuple(t.name for t in inp.tools)
        for i, msg in enumerate(messages):
            if msg.reasoning and bound.get(id(msg), tool_key) != tool_key:
                messages[i] = msg.model_copy(update={"reasoning": None})
        result.iterations += 1
        result.sent_messages = [m.model_dump(exclude_none=True) for m in messages]
        resp = await asyncio.wait_for(llm.complete(_request(inp, messages)),
                                      timeout=min(remaining, limits.call_timeout_s))
        result.responses.append(resp)
        if resp.tool_calls and inp.tools and tool_handler is not None:
            said = LLMMessage(role="assistant", content=resp.text or "",
                              tool_calls=resp.tool_calls,
                              reasoning=list(getattr(resp, "reasoning", None) or []) or None)
            if said.reasoning:
                bound[id(said)] = tool_key
            messages.append(said)
            messages.extend(await tool_handler(resp.tool_calls))
            continue
        return resp.text or ""
    result.error = "max_iterations"
    return None


async def _without_leak(llm, inp: TurnInput, messages: list, text: str, result: TurnResult,
                        limits: BrainLimits, deadline: float, clock,
                        tool_handler: Optional[ToolHandler] = None) -> Optional[str]:
    """``text`` when it is clean; else one regeneration, then the quoted draft
    it contained (when clean), else None (silence). Records ``verdicts["leak"]``.

    A tool call written as text (P2-22) is regenerated **with** the tools and a
    note saying to call it: the action was wanted, only the form was wrong."""
    from gateway.llm.types import LLMMessage

    first = leak_mod.check(text, requester_names=inp.requester_names)
    if not first.leak:
        return text
    verdict = {"first": first.verdict(), "regenerated": False}
    result.verdicts["leak"] = verdict
    logger.info("Shades turn %s: leaked reasoning held back (%s)", inp.turn_id,
                ", ".join(first.markers[:4]))
    as_tool = leak_mod.TOOL_CALL_MARKER in first.markers and tool_handler is not None
    if deadline - clock() > 0:
        verdict["regenerated"] = True
        verdict["tool_call_text"] = as_tool
        note = leak_mod.TOOL_CALL_NOTE if as_tool else leak_mod.LEAK_NOTE
        retry = messages + [LLMMessage(role="assistant", content=text),
                            LLMMessage(role="system", content=note)]
        text2 = await _generate(llm, inp, retry, result, limits, deadline, clock,
                                tool_handler if as_tool else None)
        if text2 is not None:
            second = leak_mod.check(text2, requester_names=inp.requester_names)
            verdict["second"] = second.verdict()
            if not second.leak:
                result.error = None
                return text2
    salvaged = leak_mod.salvage(text, requester_names=inp.requester_names)
    verdict["salvaged"] = bool(salvaged)
    result.error = None
    return salvaged


async def run_turn(llm, inp: TurnInput, *, limits: Optional[BrainLimits] = None,
                   clock: Callable[[], float] = time.monotonic,
                   tool_handler: Optional[ToolHandler] = None) -> TurnResult:
    """One turn. Never raises; provider errors give ``outcome="error"``."""
    from gateway.llm.types import LLMMessage

    limits = limits or BrainLimits()
    deadline = clock() + limits.total_s
    result = TurnResult(outcome="error")
    result.verdicts["simulation"] = inp.simulation
    if llm is None:
        result.error = "llm_unavailable"
        return result
    messages = list(inp.prompt.messages)
    try:
        text = await _generate(llm, inp, messages, result, limits, deadline, clock, tool_handler)
        if text is None:
            result.outcome = "error"
            return result
        if prompt_mod.is_silence(text):
            result.outcome = "silence"
            return result
        if inp.private_allowed and prompt_mod.is_private(text):
            result.outcome = "private"  # the service answers in a DM (PLAN §8.8)
            return result

        # Reasoning or instructions written into the answer: never sent.
        text = await _without_leak(llm, inp, messages, text, result, limits, deadline,
                                   clock, tool_handler)
        if text is None:
            result.outcome = "silence"
            return result
        if prompt_mod.is_silence(text):
            result.outcome = "silence"
            return result

        linted = lint_mod.lint(text, inp.language, long_request=inp.long_request,
                               emojis=inp.emojis, policy=inp.policy,
                               recent_lengths=inp.recent_lengths)
        verdict = {"first": linted.verdict(), "regenerated": False}
        if linted.needs_regen and deadline - clock() > 0:
            verdict["regenerated"] = True
            retry = messages + [
                LLMMessage(role="assistant", content=text),
                LLMMessage(role="system", content=regen_note(linted.issues)),
            ]
            text2 = await _generate(llm, inp, retry, result, limits, deadline, clock, None)
            if text2 is not None:
                if prompt_mod.is_silence(text2):
                    result.verdicts["lint"] = verdict
                    result.outcome = "silence"
                    return result
                linted = lint_mod.lint(text2, inp.language, long_request=inp.long_request,
                                       emojis=inp.emojis, policy=inp.policy,
                                       recent_lengths=inp.recent_lengths, shorten=True)
                verdict["second"] = linted.verdict()
            result.error = None
        result.verdicts["lint"] = verdict
        final = linted.text.strip()
        if not final:
            result.outcome = "silence"
            return result
    except asyncio.TimeoutError:
        result.error = "timeout"
        result.outcome = "error"
        return result
    except Exception as exc:  # noqa: BLE001 - GatewayError and anything else
        result.error = type(exc).__name__
        result.outcome = "error"
        # The provider's own answer (status + start of the body) says why: a
        # refused key, a model not enabled, a malformed request. Bodies never
        # carry our key; the gateway errors already cap them at 500 chars.
        from shades import errors as shade_errors

        result.error_kind, result.error_detail = shade_errors.classify(exc)
        logger.warning("Shades turn %s failed (%s): %s %s", inp.turn_id, result.error_kind,
                       result.error, result.error_detail)
        return result

    check = await safety.check_output(llm, final, guild_id=inp.guild_id,
                                      user_id=inp.requester_id, correlation_id=inp.turn_id,
                                      context=inp.context_texts)
    result.verdicts["output"] = {"allowed": check.allowed, "reason": check.reason,
                                 **({"level": check.level} if check.level else {}),
                                 **check.details}
    if not check.allowed:
        # Nothing of a blocked text is ever sent; "empty" = everything was cleaned out.
        result.outcome = "silence" if check.reason == "empty" else "blocked_output"
        result.text = ""
        return result
    result.outcome = "reply"
    result.text = check.text if check.text is not None else final
    return result
