"""Shared bits of the ``/dev shades`` sub-group (P1-09 §5.6)."""

from __future__ import annotations

from typing import Optional

GROUP = "shades"
GROUP_DESCRIPTION = "Shades: inspect a server, force a tier, read the model catalogue"

#: Default and longest forced tier (it always expires).
DEFAULT_FORCE_S = 24 * 3600


def llm_of(bot):
    gateway = getattr(bot, "gateway", None)
    return getattr(gateway, "llm", None) if gateway is not None else None


def micros(value: Optional[int]) -> str:
    """µ$ → a short dollar amount (``$0.0123``)."""
    return f"${(value or 0) / 1_000_000:.4f}"
