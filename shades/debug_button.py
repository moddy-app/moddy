"""Temporary team debug button under the shade's messages (light, no Discord).

Every turn gets a **debug id** (its trace id). While the turn runs, the id is
bound in a context variable: ``shades/render.py`` hangs a **Debug** button on
the last message it sends, and ``services/shades_service.py`` stores the
turn's decision in Redis (``shades:debug:<id>``, a few days) once it ends. A
call that ends with **nothing sent** (gate, cooldown, breaker, filters, crash…)
still gets a small card with the button, so the team can see why.

The click (``utils/shades_debug_views.py``) is for the Moddy team only: it
re-reads the decision, the stored ``shade_turns`` row, the live switches and
the channel, and answers privately with a ``.md`` + ``.json``.

Temporary: ``SHADES_DEBUG_BUTTON=0`` (or ``off``) turns it off everywhere.
"""

from __future__ import annotations

import json
import logging
import os
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

logger = logging.getLogger("moddy.shades.debug")

TTL_S = 3 * 86400
KEY = "shades:debug:{id}"
TURN_KEY = "shades:debug:{id}:turn"
#: Characters of a member's message kept in the snapshot of a filtered call.
EXCERPT = 300


@dataclass
class Trace:
    """The debug id of the running turn, and the locale of its button label."""

    id: str
    locale: str = "en-US"
    started: float = field(default_factory=time.time)
    #: Messages the shade sent in this turn (render.send fills it).
    sent: list = field(default_factory=list)


_CURRENT: ContextVar[Optional[Trace]] = ContextVar("shades_debug_trace", default=None)


def enabled() -> bool:
    """On unless ``SHADES_DEBUG_BUTTON`` says off (temporary team tool)."""
    raw = os.environ.get("SHADES_DEBUG_BUTTON", "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def current() -> Optional[Trace]:
    return _CURRENT.get() if enabled() else None


def bind(debug_id: Optional[str]):
    """Bind ``debug_id`` for this task unless a turn already bound one.

    Returns a token for :func:`unbind`, or None when nothing was bound (off,
    no id, or an outer turn owns the trace).
    """
    if not debug_id or not enabled() or _CURRENT.get() is not None:
        return None
    return _CURRENT.set(Trace(id=str(debug_id)))


def unbind(token) -> None:
    if token is not None:
        try:
            _CURRENT.reset(token)
        except (ValueError, LookupError):  # another context: nothing to undo
            pass


def set_locale(locale: Optional[str]) -> None:
    trace = current()
    if trace is not None and locale:
        trace.locale = locale


def note_sent(message_id: int) -> None:
    trace = current()
    if trace is not None:
        trace.sent.append(int(message_id))


def _dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


async def save(redis, debug_id: str, snapshot: Dict[str, Any]) -> bool:
    """Store the decision of a turn; never raises."""
    if redis is None or not debug_id:
        return False
    try:
        await redis.set(KEY.format(id=debug_id), _dumps(snapshot), ex=TTL_S)
        return True
    except Exception as exc:  # noqa: BLE001 - debug only
        logger.debug("debug snapshot not stored: %s", exc)
        return False


async def link_turn(redis, debug_id: Optional[str], turn_row_id: Optional[int]) -> None:
    """Remember which ``shade_turns`` row this turn became."""
    if redis is None or not debug_id or not turn_row_id:
        return
    try:
        await redis.set(TURN_KEY.format(id=debug_id), str(int(turn_row_id)), ex=TTL_S)
    except Exception as exc:  # noqa: BLE001
        logger.debug("debug turn link not stored: %s", exc)


async def load(redis, debug_id: str) -> tuple:
    """(snapshot or None, shade_turns id or None)."""
    if redis is None:
        return None, None
    snapshot, turn_id = None, None
    try:
        raw = await redis.get(KEY.format(id=debug_id))
        if raw is not None:
            snapshot = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
    except Exception as exc:  # noqa: BLE001
        logger.debug("debug snapshot unreadable: %s", exc)
    try:
        raw = await redis.get(TURN_KEY.format(id=debug_id))
        if raw is not None:
            turn_id = int(raw.decode() if isinstance(raw, bytes) else raw)
    except Exception:  # noqa: BLE001
        pass
    return snapshot, turn_id


def called(signal, attachment) -> bool:
    """The member called the shade (a wake, or a message clearly addressed to it)."""
    return signal is not None or getattr(attachment, "addressed", None) == "yes"


#: Outcomes that never get the "no answer" card: observation mode never speaks,
#: and a name said in passing that the gate judged was not for the shade is not
#: a call left unanswered.
NO_CARD = ("observed_", "gate_not_addressed", "gate_not_called")


def wants_card(decision: Dict[str, Any], trace: Optional[Trace]) -> bool:
    """Nothing reached the channel in this turn: post the "no answer" card."""
    outcome = str(decision.get("outcome") or "")
    sent = list(decision.get("sent") or []) + list(getattr(trace, "sent", None) or [])
    return not sent and not outcome.startswith(NO_CARD)


# --------------------------------------------------------------------------- #
# What each outcome means (the file's first lines)
# --------------------------------------------------------------------------- #

EXPLAIN = {
    "reply": "Answered normally.",
    "private": "Answered in DM (the answer used context some readers may not see).",
    "silence": "The model chose silence (or the reply went stale / was a leak it could not fix).",
    "refused": "Refused: the request was judged forbidden, or the member crossed an abuse level.",
    "blocked_output": "The answer was blocked by the output check (moderation, links, personal data…).",
    "guard_blocked": "External guardrails judged the answer an attack that worked: nothing sent.",
    "guard_stopped": "External guardrails stopped the conversation on the input.",
    "guard_paused": "This member's conversation is paused by the guardrails.",
    "error": "The model call failed or nothing could be sent (see error / error_kind).",
    "crashed": "The turn raised an exception (see the bot logs / shades_errors channel).",
    "breaker": "The watcher's breaker is tripped for this server, or this channel is paused.",
    "blocked_input": "The local input checks refused the message (injection score / flags).",
    "loop": "The same request repeated (flood / automation): silence.",
    "own_key_paused": "The server's own API key failed and it chose to pause.",
    "no_redis": "Redis is unavailable: the shade cannot take a turn.",
    "cannot_speak": "Moddy lacks Send Messages in this channel.",
    "quota": "The member's server quota is used up (notice already sent this period).",
    "quota_notice": "The member's server quota is used up (notice sent).",
    "initiative_refused": "An initiative stopped by the request check.",
    "gate_not_called": "The gate: the message was not a call (or attention only at a degraded tier).",
    "gate_pause": "The gate: usage tier 5, the shade is paused for today.",
    "gate_cooldown": "The gate: cooldown (member / channel / server) reached.",
    "gate_gate_error": "The gate's model call failed: silence by default.",
    "gate_low_confidence": "The gate model was not sure the message was for the shade.",
    "gate_not_addressed": "The gate model judged the message was not for the shade.",
    "notice_cooldown": "Cooldown reached: a one-time sober notice was sent.",
    "notice_pause": "Tier 5 pause: a one-time notice was sent.",
    # Listener filters (cogs/shades.py): the turn never started.
    "filtered_channel_excluded": "Listener: this channel is ignored by the Shades settings.",
    "filtered_channel_type": "Listener: this kind of channel is not read.",
    "filtered_opted_out": "Listener: this member asked Shades not to read them (/preferences).",
    "filtered_blocked": "Listener: this member is blocked from Shades, or the server's AI is suspended.",
    "filtered_shade_unknown": "Listener: the server's custom shade could not be resolved.",
    "filtered_brocoli": "Listener: this channel belongs to Brocoli.",
}


def explain(outcome: Optional[str]) -> str:
    outcome = str(outcome or "")
    if outcome in EXPLAIN:
        return EXPLAIN[outcome]
    if outcome.startswith("observed_"):
        return "Observation mode: the shade decides but never speaks."
    if outcome.startswith("gate_"):
        return "The gate decided not to speak (" + outcome[5:] + ")."
    if outcome.startswith("notice_"):
        return "A one-time notice was sent instead of a turn."
    return "Unknown outcome."
