"""Shades counters and the gateway LLM hook (P1-09, PLAN §15).

Everything goes through ``bot.stats.incr`` (aggregated in memory, flushed
every minute; never raises). Dimensions are bounded: outcomes, levels, action
ids, tiers — never a user, channel or message id, never content.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from shades import telemetry

logger = logging.getLogger("moddy.shades.metrics")


def _incr(bot, key: str, guild_id: Optional[int], **dims: Any) -> None:
    stats = getattr(bot, "stats", None)
    if stats is None or guild_id is None:
        return
    value = dims.pop("value", 1)
    try:
        stats.incr(key, guild_id=guild_id, dims=dims or None, value=value)
    except Exception as exc:  # noqa: BLE001 - counting never breaks a turn
        logger.debug("stats %s failed: %s", key, exc)


def gate(bot, guild_id: int, verdict) -> None:
    """The gate's verdict for a call (``gate.GateDecision``)."""
    if verdict.level in ("strong", "ambiguous"):
        _incr(bot, "shades.gate_calls", guild_id, level=verdict.level)
    if verdict.speak:
        _incr(bot, "shades.gate_yes", guild_id, reason=verdict.reason)


def turn(bot, guild_id: int, outcome: str, verdicts: dict) -> None:
    """One full turn, after it is decided (outcome + its verdicts)."""
    _incr(bot, "shades.turns", guild_id, outcome=outcome)
    how = verdicts.get("conversation")
    if how == "new":
        _incr(bot, "shades.conversations_started", guild_id)
    elif how in ("resumed", "chapter"):
        _incr(bot, "shades.conversations_resumed", guild_id, how=how)
    attempt = verdicts.get("attempt") or {}
    if attempt.get("blocked_s"):
        _incr(bot, "shades.blocks", guild_id, level=attempt.get("level") or "unknown")
    if (verdicts.get("lint") or {}).get("regenerated"):
        _incr(bot, "shades.lint_regenerations", guild_id)
    for run in verdicts.get("actions") or []:
        _incr(bot, "shades.actions", guild_id, action=run.get("action"), status=run.get("status"))
        if run.get("action") == "privacy.opt_out" and run.get("status") == "ok":
            _incr(bot, "shades.optouts", guild_id,
                  scope=(run.get("done") or {}).get("scope") or "here")


def optout(bot, guild_id: Optional[int], scope: str) -> None:
    """An opt-out from ``/preferences`` (the shade's own goes through :func:`turn`)."""
    _incr(bot, "shades.optouts", guild_id, scope=scope)


def observed(bot, guild_id: int, would: str) -> None:
    _incr(bot, "shades.observed", guild_id, would=would)


def llm_hook(bot):
    """The gateway ``on_llm_call`` hook: an ``llm`` span + Shades spend per tier."""

    def hook(record) -> None:
        telemetry.get().record_llm(record)
        feature = record.feature or ""
        if record.role in ("gate", "turn", "summary", "moderation", "judge") and (
                feature.startswith("shades") or feature == "conversation"):
            if record.cost_micros:
                _incr(bot, "shades.cost_micros", record.guild_id, tier=record.tier,
                      role=record.role, value=int(record.cost_micros))

    return hook
