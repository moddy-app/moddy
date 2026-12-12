"""Light mood and energy of a shade on a server (PLAN §3.5).

A small state, per shade and per server, in Redis
(``shades:mood:{shade_id}:{guild_id}``, JSON ``{"energy", "mood", "at"}``,
24 h TTL). It moves with simple signals of a turn — no dedicated AI call —
and slowly returns to neutral (half-life :data:`HALF_LIFE_S`). It never
changes who the shade is: it only adds one short line to the context
(layer 5, never the stable prefix) when it is clearly away from neutral.

Bounded: both values stay in ``[-1, 1]``; a step is at most :data:`STEP`
times the sheet's amplitude (``mood.stability`` / 5: 0 = no mood at all).
Redis down → neutral, nothing raised (rule 13).
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Iterable, Optional, Tuple

logger = logging.getLogger("moddy.shades.mood")

HALF_LIFE_S = 3 * 3600
TTL_S = 24 * 3600
BOUND = 1.0
STEP = 0.2
#: Below this, the mood is neutral and says nothing.
SHOW_AT = 0.4

#: signal → (energy delta, mood delta), before the sheet's amplitude.
SIGNALS = {
    "busy": (1.0, 0.0),        # the channel is lively
    "laughter": (0.5, 1.0),    # people laugh with the shade
    "thanks": (0.0, 1.0),
    "hostile": (-0.5, -1.5),   # insult, injection attempt, flagged request
}

_LAUGH = re.compile(r"\b(?:lol|mdr|ptdr|xd|haha\w*|hihi|jaja\w*|kkk+|rsrs|hehe)\b|[😂🤣]",
                    re.IGNORECASE)
_THANKS = re.compile(r"\b(?:merci|thanks?|thx|ty|gracias|obrigad[oa]|valeu|danke)\b",
                     re.IGNORECASE)


@dataclass(frozen=True)
class MoodState:
    energy: float = 0.0
    mood: float = 0.0
    at: float = 0.0


def key(shade_id: str, guild_id: int) -> str:
    return f"shades:mood:{shade_id}:{guild_id}"


def _clamp(value: float) -> float:
    return max(-BOUND, min(BOUND, value))


def decay(state: MoodState, now: float) -> MoodState:
    """Back towards neutral with time (exponential, half-life :data:`HALF_LIFE_S`)."""
    elapsed = max(0.0, now - state.at)
    factor = 0.5 ** (elapsed / HALF_LIFE_S)
    return MoodState(round(state.energy * factor, 4), round(state.mood * factor, 4), now)


def amplitude(stability: int) -> float:
    """0 (steady) → no mood; 10 (moody) → twice the base step."""
    return max(0, min(10, int(stability))) / 5.0


def apply(state: MoodState, signals: Iterable[str], *, stability: int, now: float) -> MoodState:
    """``state`` decayed to ``now``, then moved by ``signals`` (pure, bounded)."""
    state = decay(state, now)
    amp = amplitude(stability)
    energy, mood = state.energy, state.mood
    for signal in dict.fromkeys(signals):
        de, dm = SIGNALS.get(signal, (0.0, 0.0))
        energy = _clamp(energy + de * STEP * amp)
        mood = _clamp(mood + dm * STEP * amp)
    return MoodState(round(energy, 4), round(mood, 4), now)


def signals_of(text: str, *, busy: bool = False, hostile: bool = False) -> Tuple[str, ...]:
    """The signals of one turn, from what the code already knows (no AI)."""
    out = []
    if busy:
        out.append("busy")
    if hostile:
        out.append("hostile")
    elif text:
        if _LAUGH.search(text):
            out.append("laughter")
        if _THANKS.search(text):
            out.append("thanks")
    return tuple(out)


def describe(state: MoodState) -> Optional[str]:
    """The context line, or None when the mood is neutral."""
    parts = []
    if state.mood >= SHOW_AT:
        parts.append("in a good mood")
    elif state.mood <= -SHOW_AT:
        parts.append("a little grumpy, slightly shorter than usual")
    if state.energy >= SHOW_AT:
        parts.append("lively")
    elif state.energy <= -SHOW_AT:
        parts.append("low on energy")
    if not parts:
        return None
    return ("Mood today (light; it never changes who you are or the rules): "
            + ", ".join(parts) + ".")


def _parse(raw) -> MoodState:
    if not raw:
        return MoodState()
    try:
        data = json.loads(raw)
        return MoodState(_clamp(float(data.get("energy", 0.0))),
                         _clamp(float(data.get("mood", 0.0))), float(data.get("at", 0.0)))
    except (TypeError, ValueError, AttributeError):
        return MoodState()


async def read(redis, shade_id: str, guild_id: int, *, now: Optional[float] = None) -> MoodState:
    now = time.time() if now is None else now
    if redis is None:
        return MoodState(at=now)
    try:
        return decay(_parse(await redis.get(key(shade_id, guild_id))), now)
    except Exception as exc:  # noqa: BLE001 - Redis down → neutral
        logger.debug("mood read failed: %s", exc)
        return MoodState(at=now)


async def update(redis, shade_id: str, guild_id: int, signals: Iterable[str], *,
                 stability: int, now: Optional[float] = None) -> MoodState:
    """Read, move by ``signals``, write back; returns the new state (neutral on failure)."""
    now = time.time() if now is None else now
    signals = tuple(signals)
    if redis is None or amplitude(stability) == 0:
        return MoodState(at=now)
    try:
        state = apply(_parse(await redis.get(key(shade_id, guild_id))), signals,
                      stability=stability, now=now)
        if signals:
            await redis.set(key(shade_id, guild_id),
                            json.dumps({"energy": state.energy, "mood": state.mood,
                                        "at": state.at}), ex=TTL_S)
        return state
    except Exception as exc:  # noqa: BLE001
        logger.debug("mood update failed: %s", exc)
        return MoodState(at=now)
