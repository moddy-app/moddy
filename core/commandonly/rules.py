"""Which messages a command-only channel removes. Pure: no API call."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

MAX_CHANNELS = 25
MAX_EXEMPT_ROLES = 25


def _ids(raw: Any, limit: int) -> List[int]:
    found: List[int] = []
    for value in raw if isinstance(raw, list) else []:
        if str(value).isdigit() and int(value) not in found:
            found.append(int(value))
    return found[:limit]


def normalize_config(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    config = dict(config or {})
    return {
        **config,
        "channel_ids": _ids(config.get("channel_ids"), MAX_CHANNELS),
        "exempt_role_ids": _ids(config.get("exempt_role_ids"), MAX_EXEMPT_ROLES),
        "warning": config.get("warning", True) is not False,
        "delete_bots": config.get("delete_bots") is True,
    }


def covers(channel, channel_ids) -> bool:
    """A thread follows its parent."""
    return bool({getattr(channel, "id", None), getattr(channel, "parent_id", None)}
                & set(channel_ids))


def removes(message, config: Dict[str, Any], own_id: int) -> bool:
    """True when this message has no place in the channel."""
    if message.guild is None or not covers(message.channel, config["channel_ids"]):
        return False
    author = message.author
    if author.id == own_id or message.is_system():
        return False
    if author.bot or message.webhook_id is not None:
        # The answer to a slash command is what the channel is for.
        return config["delete_bots"] and message.interaction_metadata is None
    if {role.id for role in getattr(author, "roles", ())} & set(config["exempt_role_ids"]):
        return False
    return not message.channel.permissions_for(author).manage_messages