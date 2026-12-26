"""How a server calls Moddy in text (docs/guides/TEXT_COMMANDS.md).

Stored in ``guilds.data.settings.text_commands`` as ``{"mode": ..., "prefix":
...}``, edited from ``/config`` → *Server settings* and the dashboard. The bot
validates again what it reads, so a bad value falls back to the default instead
of making every message, or none, a command.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

MAX_PREFIX_LENGTH = 10

#: Text commands answer a mention of Moddy only.
MENTION = "mention"
#: They answer the server's prefix, and a mention.
CUSTOM = "custom"
#: No text commands.
DISABLED = "disabled"
MODES = (MENTION, CUSTOM, DISABLED)

#: Where the setting lives in ``guilds.data`` (path for update_guild_data).
SETTINGS_PATH = "settings.text_commands"

#: The change is announced on ``moddy:bot``; this only bounds a lost event.
PREFIX_CACHE_TTL = 600.0
#: After a failed database read.
PREFIX_RETRY_TTL = 30.0


@dataclass(frozen=True)
class TextSetting:
    mode: str = MENTION
    #: Only meaningful in ``custom`` mode.
    prefix: Optional[str] = None


def is_valid_prefix(prefix: Any) -> bool:
    """1 to 10 visible characters, no space, not a mention, not Discord's ``/``."""
    return (isinstance(prefix, str) and 0 < len(prefix) <= MAX_PREFIX_LENGTH
            and prefix.isprintable() and not any(c.isspace() for c in prefix)
            and not prefix.startswith(("/", "<@")))


def read_setting(data: Optional[Mapping[str, Any]]) -> TextSetting:
    """The setting held by ``guilds.data``. Never raises."""
    stored = ((data or {}).get("settings") or {}).get("text_commands") or {}
    if not isinstance(stored, Mapping):
        return TextSetting()
    mode, prefix = stored.get("mode"), stored.get("prefix")
    prefix = prefix if is_valid_prefix(prefix) else None
    if mode == DISABLED:
        return TextSetting(DISABLED, prefix)
    if mode == CUSTOM and prefix:
        return TextSetting(CUSTOM, prefix)
    return TextSetting(MENTION, prefix)
