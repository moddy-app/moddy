"""Small argument parsing helpers shared by staff commands."""

from __future__ import annotations

from typing import List, Optional, Tuple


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


def find_guilds(bot, text: str) -> list:
    """Servers a staffer may mean: by id, by exact name, else by part of the name.

    Biggest first, so the obvious one is on top when several match.
    """
    text = (text or "").strip()
    if not text:
        return []
    guild_id = parse_guild_id(text)
    if guild_id:
        guild = bot.get_guild(guild_id)
        return [guild] if guild else []
    wanted = text.casefold()
    named = [g for g in bot.guilds if g.name and wanted in g.name.casefold()]
    exact = [g for g in named if g.name.casefold() == wanted]
    return sorted(exact or named, key=lambda g: g.member_count or 0, reverse=True)


async def complete_guild(bot, text: str, locale: str) -> List[Tuple[str, str]]:
    """Slash autocompletion of a server option."""
    guilds = find_guilds(bot, text) if text.strip() else sorted(
        bot.guilds, key=lambda g: g.member_count or 0, reverse=True)
    return [(f"{g.name[:60]} · {g.member_count or 0} · {g.id}", str(g.id)) for g in guilds[:25]]
