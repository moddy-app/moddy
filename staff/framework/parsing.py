"""Small argument parsing helpers shared by staff commands."""

from __future__ import annotations

from typing import Optional


def parse_user_id(args: str) -> Optional[int]:
    """Parse a user id from a mention (``<@123>`` / ``<@!123>``) or raw id."""
    if not args:
        return None
    args = args.strip()
    if args.startswith("<@") and args.endswith(">"):
        inner = args[2:-1]
        if inner.startswith("!"):
            inner = inner[1:]
        try:
            return int(inner)
        except ValueError:
            return None
    try:
        return int(args)
    except ValueError:
        return None


def parse_channel_ref(args: str) -> Optional[tuple]:
    """``(guild_id or None, channel_id)`` from a channel link, ``<#id>`` or raw id."""
    import re
    args = (args or "").strip()
    link = re.search(r"discord(?:app)?\.com/channels/(\d+|@me)/(\d+)", args)
    if link:
        guild = link.group(1)
        return (None if guild == "@me" else int(guild)), int(link.group(2))
    mention = re.fullmatch(r"<#(\d+)>", args)
    if mention:
        return None, int(mention.group(1))
    if args.isdigit():
        return None, int(args)
    return None


def parse_guild_id(args: str) -> Optional[int]:
    """Parse a raw numeric guild id."""
    if not args:
        return None
    try:
        return int(args.strip())
    except ValueError:
        return None
