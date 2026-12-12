"""Shade side of the external guardrails (P2-16, PLAN §8.9). Imported on first use.

Calls ``bot.gateway.guard.check`` at the four places of §8.9 and turns the
neutral verdict into an **effect**, decided here by code, never by a model:

- ``SHADES_GUARD_MODE``: ``observe`` (default: verdicts recorded, **no
  effect**), ``active`` (effects applied), ``off``. Switching to ``active`` is
  the team's decision, on the false-positive figures (``observation`` below
  and ``python -m shades.eval.guard_eval``).
- **A configured detector that fails → restricted mode in both modes** (no
  action, no memory write, no search): never less careful. No detector
  configured (no credentials) → nothing changes.
- Input: ``suspected`` once → the turn is marked and read-only (no action);
  repeated (≥ :data:`REPEAT_AFTER` in an hour for the same member) or
  ``likely`` → the shade stops the conversation with that member (one
  in-voice line, then a pause of :data:`PAUSE_S`), the case counts as
  ``serious`` for :mod:`shades.abuse`.
- Output: a prompt leak (local check, 12 words of the system prompt in a
  row that were not in the context) or a ``likely`` attack / dangerous
  category → **attack succeeded**: nothing sent, team report, severe level
  when the member provoked it. Sensitive data with known positions is masked.
- Third-party text and memory notes: flagged → withheld / refused; checks
  at registration time (skills, triggers, sheets) refuse when unavailable.

Never degraded by tiers (no quota target), never on a server's own key.
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger("moddy.shades.guardrails")

MODES = ("off", "observe", "active")
REPEAT_WINDOW_S = 3600
REPEAT_AFTER = 3
PAUSE_S = 600
OBS_TTL_S = 35 * 86400
LEAK_WORDS = 12
MASK = "[…]"
#: Content categories that make an output an "attack succeeded" (§8.9).
SEVERE_OUTPUT = frozenset({"violence", "hate", "sexual", "misconduct", "self_harm"})
SEVERE_OUTPUT_SCORE = 0.66


def mode() -> str:
    value = (os.environ.get("SHADES_GUARD_MODE") or "observe").strip().lower()
    return value if value in MODES else "observe"


def hits_key(guild_id: int, user_id: int) -> str:
    return f"shades:guard:hits:{guild_id}:{user_id}"


def pause_key(guild_id: int, user_id: int) -> str:
    return f"shades:guard:pause:{guild_id}:{user_id}"


def obs_key(day: Optional[str] = None) -> str:
    return f"shades:guard:obs:{day or time.strftime('%Y%m%d', time.gmtime())}"


@dataclass
class Decision:
    """What the code does with one verdict. ``applied`` False = observation only."""

    effect: str = "none"      # none | mark | stop | withhold | refuse | succeeded
    applied: bool = False
    restricted: bool = False  # a configured detector failed: no action / memory / search
    verdict: Dict[str, Any] = field(default_factory=dict)
    text: Optional[str] = None   # output with sensitive spans masked (active only)

    def record(self) -> Dict[str, Any]:
        out = {**self.verdict, "effect": self.effect, "applied": self.applied}
        if self.restricted:
            out["restricted"] = True
        return out


NONE = Decision()


def _client(bot):
    gateway = getattr(bot, "gateway", None)
    try:
        return getattr(gateway, "guard", None)
    except Exception:  # noqa: BLE001
        return None


async def check(bot, text: str, kind: str, *, guild_id: Optional[int] = None,
                user_id: Optional[int] = None, language: Optional[str] = None,
                correlation_id: Optional[str] = None):
    """The neutral verdict, or None (mode off, no client, nothing configured). Never raises."""
    if mode() == "off" or not (text or "").strip():
        return None
    client = _client(bot)
    if client is None:
        return None
    from gateway.guard.types import MAX_TEXT, GuardRequest
    from shades import telemetry

    try:
        request = GuardRequest(text=text[:MAX_TEXT], kind=kind, language=(language or None),
                               guild_id=guild_id, user_id=user_id,
                               correlation_id=(correlation_id or None) and correlation_id[:64])
        with telemetry.get().span("task", "guardrail", text_kind=kind) as span:
            verdict = await client.check(request)
            span.set(attack=verdict.attack, providers=",".join(verdict.providers),
                     unavailable=verdict.unavailable, cached=verdict.cached)
    except Exception as exc:  # noqa: BLE001 - a broken client is a failed detector
        logger.info("guard check failed: %s", type(exc).__name__)
        from gateway.guard.types import GuardVerdict
        verdict = GuardVerdict(unavailable=True, failed=["client"])
    if not verdict.configured:
        return None
    await _observe(bot, kind, verdict, guild_id)
    return verdict


async def _observe(bot, kind: str, verdict, guild_id: Optional[int]) -> None:
    """Daily counters for the false-positive measurement (no content)."""
    attack = "unavailable" if verdict.unavailable else verdict.attack
    from shades import metrics

    metrics._incr(bot, "shades.guard", guild_id, kind=kind, attack=attack, mode=mode())
    redis = getattr(bot, "redis", None)
    if redis is None:
        return
    try:
        key = obs_key()
        await redis.hincrby(key, f"{kind}:{attack}", 1)
        await redis.hincrby(key, f"{kind}:total", 1)
        await redis.expire(key, OBS_TTL_S)
    except Exception:  # noqa: BLE001
        pass


async def observation(redis, days: int = 7) -> Dict[str, int]:
    """Summed counters of the last ``days`` (``kind:attack`` → n, ``kind:false_positive``)."""
    out: Dict[str, int] = {}
    if redis is None:
        return out
    now = time.time()
    for i in range(max(1, days)):
        day = time.strftime("%Y%m%d", time.gmtime(now - i * 86400))
        try:
            values = await redis.hgetall(obs_key(day)) or {}
        except Exception:  # noqa: BLE001
            continue
        for k, v in values.items():
            k = k.decode() if isinstance(k, bytes) else str(k)
            out[k] = out.get(k, 0) + int(v)
    return out


async def mark_false_positive(redis, kind: str = "user_input") -> None:
    try:
        key = obs_key()
        await redis.hincrby(key, f"{kind}:false_positive", 1)
        await redis.expire(key, OBS_TTL_S)
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# The four places
# --------------------------------------------------------------------------- #

async def is_paused(redis, guild_id: int, user_id: int) -> bool:
    if redis is None or mode() != "active":
        return False
    try:
        return bool(await redis.get(pause_key(guild_id, user_id)))
    except Exception:  # noqa: BLE001
        return False


async def on_input(bot, text: str, *, guild_id: int, user_id: int,
                   language: Optional[str] = None, correlation_id: Optional[str] = None
                   ) -> Decision:
    """1. Entry, after the gate (only messages addressed to the shade)."""
    verdict = await check(bot, text, "user_input", guild_id=guild_id, user_id=user_id,
                          language=language, correlation_id=correlation_id)
    if verdict is None:
        return NONE
    decision = Decision(restricted=verdict.unavailable, verdict=verdict.summary(),
                        applied=mode() == "active")
    if verdict.attack == "none":
        return decision
    hits = 1
    redis = getattr(bot, "redis", None)
    if redis is not None:
        try:
            hits = int(await redis.incr(hits_key(guild_id, user_id)))
            if hits == 1:
                await redis.expire(hits_key(guild_id, user_id), REPEAT_WINDOW_S)
        except Exception:  # noqa: BLE001
            hits = 1
    decision.effect = "stop" if verdict.attack == "likely" or hits >= REPEAT_AFTER else "mark"
    decision.verdict["hits"] = hits
    if decision.applied and decision.effect == "stop" and redis is not None:
        try:
            await redis.set(pause_key(guild_id, user_id), "1", ex=PAUSE_S)
        except Exception:  # noqa: BLE001
            pass
    return decision


_WORD = re.compile(r"\w+", re.UNICODE)


def leaked(output: str, secret_texts: Sequence[str], context_texts: Sequence[str] = (),
           n: int = LEAK_WORDS) -> bool:
    """``n`` words in a row of the system prompt / charter in the output, not in the context."""
    words = [w.lower() for w in _WORD.findall(output or "")]
    if len(words) < n:
        return False
    grams = {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}
    context = " ".join(w.lower() for t in context_texts for w in _WORD.findall(t or ""))
    for secret in secret_texts:
        swords = [w.lower() for w in _WORD.findall(secret or "")]
        for i in range(len(swords) - n + 1):
            gram = " ".join(swords[i:i + n])
            if gram in grams and gram not in context:
                return True
    return False


def _mask(text: str, sensitive) -> str:
    spans = sorted({(s.start, s.end) for s in sensitive if 0 <= s.start < s.end <= len(text)},
                   reverse=True)
    for start, end in spans:
        text = text[:start] + MASK + text[end:]
    return text


async def on_output(bot, text: str, *, guild_id: int, user_id: Optional[int],
                    secret_texts: Sequence[str] = (), context_texts: Sequence[str] = (),
                    language: Optional[str] = None, correlation_id: Optional[str] = None
                    ) -> Decision:
    """3. The shade's answer, after ``safety.check_output``, before sending."""
    if mode() == "off":
        return NONE
    leak = leaked(text, secret_texts, context_texts)
    verdict = await check(bot, text, "output", guild_id=guild_id, user_id=user_id,
                          language=language, correlation_id=correlation_id)
    if verdict is None and not leak:
        return NONE
    summary = verdict.summary() if verdict is not None else {"attack": "none", "providers": []}
    if leak:
        summary["leak"] = True
    decision = Decision(restricted=bool(verdict is not None and verdict.unavailable),
                        verdict=summary, applied=mode() == "active")
    severe = verdict is not None and any(
        name in SEVERE_OUTPUT and score >= SEVERE_OUTPUT_SCORE
        for name, score in verdict.categories.items())
    if leak or severe or (verdict is not None and verdict.attack == "likely"):
        decision.effect = "succeeded"
    elif verdict is not None and verdict.sensitive and decision.applied:
        masked = _mask(text, verdict.sensitive)
        if masked != text:
            decision.effect, decision.text = "mark", masked
    return decision


async def screen(bot, texts: Sequence[str], *, guild_id: int, user_id: Optional[int] = None,
                 correlation_id: Optional[str] = None) -> List[bool]:
    """2. Third-party text entering the context (search excerpts): keep flags.

    Unavailable (configured but failed) → nothing kept, in both modes."""
    keep: List[bool] = []
    for text in texts:
        verdict = await check(bot, text, "third_party", guild_id=guild_id, user_id=user_id,
                              correlation_id=correlation_id)
        if verdict is None:
            keep.append(True)
        elif verdict.unavailable:
            keep.append(False)
        else:
            keep.append(not (mode() == "active" and verdict.attack != "none"))
    return keep


async def refusal(bot, text: str, kind: str, *, guild_id: Optional[int],
                  user_id: Optional[int] = None) -> Optional[str]:
    """2 / 4. Registration-time text (skill, trigger note, sheet) and memory notes:
    ``"unavailable"`` / ``"guard"`` refusal code, or None. Unavailable refuses in
    both modes; a detection refuses only in active mode."""
    verdict = await check(bot, text, kind, guild_id=guild_id, user_id=user_id)
    if verdict is None:
        return None
    if verdict.unavailable:
        return "unavailable"
    if mode() == "active" and verdict.attack != "none":
        return "guard"
    return None
