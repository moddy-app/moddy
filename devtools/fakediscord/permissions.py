"""Who may do what, as Discord computes it (docs/guides/DISCORD_PERMISSIONS.md)."""

from __future__ import annotations

import datetime

import discord

ALL = discord.Permissions.all().value
P = {name: 1 << i for name, i in (
    ("create_instant_invite", 0), ("kick_members", 1), ("ban_members", 2), ("administrator", 3),
    ("manage_channels", 4), ("manage_guild", 5), ("add_reactions", 6), ("view_audit_log", 7),
    ("view_channel", 10), ("send_messages", 11), ("send_tts_messages", 12), ("manage_messages", 13),
    ("embed_links", 14), ("attach_files", 15), ("read_message_history", 16),
    ("mention_everyone", 17), ("use_external_emojis", 18), ("connect", 20), ("speak", 21),
    ("mute_members", 22), ("deafen_members", 23), ("move_members", 24), ("change_nickname", 26),
    ("manage_nicknames", 27), ("manage_roles", 28), ("manage_webhooks", 29),
    ("manage_expressions", 30), ("use_application_commands", 31), ("manage_events", 33),
    ("manage_threads", 34), ("create_public_threads", 35), ("create_private_threads", 36),
    ("send_messages_in_threads", 38), ("moderate_members", 40), ("pin_messages", 51))}


def guild_permissions(guild: dict, member: dict) -> int:
    user_id = member["user"]["id"]
    if user_id == guild["owner_id"]:
        return ALL
    roles = {r["id"]: r for r in guild["roles"]}
    value = int(roles[guild["id"]]["permissions"])
    for role_id in member["roles"]:
        if role_id in roles:
            value |= int(roles[role_id]["permissions"])
    if value & P["administrator"]:
        return ALL
    until = member.get("communication_disabled_until")
    if until and datetime.datetime.fromisoformat(until) > discord.utils.utcnow():
        value &= P["view_channel"] | P["read_message_history"]
    return value


def channel_permissions(guild: dict, channel: dict, member: dict) -> int:
    base = guild_permissions(guild, member)
    if base & P["administrator"]:
        return ALL
    overwrites = {o["id"]: o for o in channel.get("permission_overwrites", [])}

    def apply(value: int, chosen) -> int:
        deny = allow = 0
        for overwrite in chosen:
            deny |= int(overwrite["deny"])
            allow |= int(overwrite["allow"])
        return value & ~deny | allow

    everyone = overwrites.get(guild["id"])
    value = apply(base, [everyone] if everyone else [])
    value = apply(value, [overwrites[r] for r in member["roles"] if r in overwrites])
    own = overwrites.get(member["user"]["id"])
    value = apply(value, [own] if own else [])
    if not value & P["view_channel"]:
        return 0
    if channel["type"] in (2, 13) and not value & P["connect"]:
        return value & P["view_channel"]
    return value


def top_role(guild: dict, member: dict) -> tuple:
    """``(position, -id)``: two roles at the same height are ordered by age."""
    if member["user"]["id"] == guild["owner_id"]:
        return (1 << 30, 0)
    heights = [height(r) for r in guild["roles"] if r["id"] in member["roles"]]
    return max(heights, default=(0, 0))


def height(role: dict) -> tuple:
    return (role["position"], -int(role["id"]))
