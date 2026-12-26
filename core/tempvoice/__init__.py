"""Temporary voice channels — the pure core (no Discord, no database).

Everything here is plain Python so the rules that matter can be tested without
a gateway: what a stored configuration means, how a channel name is built from
a template, which permission overwrites a channel carries, when an empty
channel is due for deletion, who inherits a channel.

The Discord side lives in ``services/temp_voice_service.py``; see
docs/features/TEMP_VOICE.md.
"""

from core.tempvoice.config import (  # noqa: F401
    ACTIONS,
    CONFIG_DEFAULTS,
    EMPTY_DELAYS,
    MAX_CREATORS,
    MODULE_ID,
    normalize_config,
)
