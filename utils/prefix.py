"""The rules of a server prefix (docs/guides/TEXT_COMMANDS.md).

The dashboard writes it in ``guilds.data.config.prefix``; the bot validates
again what it reads, so a bad value falls back to the default prefix instead
of making every message, or none, a command.
"""

from __future__ import annotations

from typing import Any

MAX_PREFIX_LENGTH = 10

#: The dashboard announces a change on ``moddy:bot``; this only bounds a lost
#: event.
PREFIX_CACHE_TTL = 600.0
#: After a failed database read.
PREFIX_RETRY_TTL = 30.0


def is_valid_prefix(prefix: Any) -> bool:
    """1 to 10 visible characters, no space, not a mention, not Discord's ``/``."""
    return (isinstance(prefix, str) and 0 < len(prefix) <= MAX_PREFIX_LENGTH
            and prefix.isprintable() and not any(c.isspace() for c in prefix)
            and not prefix.startswith(("/", "<@")))
