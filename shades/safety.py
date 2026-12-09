"""Safety hooks of a shade turn (PLAN §8) — P1-05 minimal version.

Two hooks, called by ``services/shades_service.py`` at fixed places:

- :func:`check_input` — before the gate's model call and the turn: may stop a
  message. **P1-05: lets everything through** (P1-06 adds normalisation,
  injection detection, link / personal-data filters, blocks).
- :func:`check_output` — on the final text, after the linter, before the
  render. **P1-05: provider moderation** (``bot.gateway.llm.moderate``)
  **+ the automod explicit-term blocklist**. Fails closed: if the moderation
  cannot answer, the text is not sent. P1-06 replaces the body with the full
  output guards; the signature stays.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

logger = logging.getLogger("moddy.shades.safety")


@dataclass(frozen=True)
class SafetyVerdict:
    allowed: bool
    reason: str = "ok"            # ok | blocklist | moderation | moderation_unavailable
    details: Dict[str, Any] = field(default_factory=dict)


ALLOW = SafetyVerdict(True)


async def check_input(bot, perceived) -> SafetyVerdict:
    """P1-06 hook. P1-05: everything passes."""
    return ALLOW


def _blocklist_hit(text: str) -> Optional[str]:
    try:
        from automod.blocklist import get_blocklist

        entry = get_blocklist().match(text)
    except Exception as exc:  # noqa: BLE001 - a broken blocklist must not crash the turn
        logger.warning("Shades output blocklist unavailable: %s", exc)
        return None
    return entry.categorie if entry is not None else None


async def check_output(llm, text: str, *, guild_id: Optional[int] = None,
                       user_id: Optional[int] = None,
                       correlation_id: Optional[str] = None) -> SafetyVerdict:
    """May ``text`` be sent? Local blocklist first (free), then moderation."""
    category = _blocklist_hit(text)
    if category is not None:
        return SafetyVerdict(False, "blocklist", {"category": category})
    if llm is None:
        return SafetyVerdict(False, "moderation_unavailable")
    try:
        verdict = await llm.moderate(text, guild_id=guild_id, user_id=user_id,
                                     correlation_id=correlation_id, feature="shades.output")
    except Exception as exc:  # noqa: BLE001 - fail closed
        logger.info("Shades output moderation failed (%s): not sending", type(exc).__name__)
        return SafetyVerdict(False, "moderation_unavailable", {"error": type(exc).__name__})
    if verdict.flagged:
        top = sorted(verdict.categories.items(), key=lambda kv: kv[1], reverse=True)[:3]
        return SafetyVerdict(False, "moderation", {"categories": dict(top)})
    return SafetyVerdict(True, "ok", {"moderation_model": verdict.model})
