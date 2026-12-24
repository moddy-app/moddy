"""Raw Discord objects (REST payloads) -> the snapshot stored in the database.

Every key is chosen here: what Discord sends and is not listed is not kept.
Ids are strings, permissions are decimal strings, as Discord writes them.
A snapshot holds the structure only: never a message, a member or a ban.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

from core.serverbackup.elements import (
    CHANNELS, EMOJIS, MODULES, PERMISSIONS, ROLES, SETTINGS, STICKERS,
)

VERSION = 1

CATEGORY, TEXT, NEWS, VOICE, STAGE, FORUM, MEDIA = 4, 0, 5, 2, 13, 15, 16

#: Channel types that can stand for one another when looking for a match.
FAMILY: Dict[int, str] = {CATEGORY: "category", TEXT: "text", NEWS: "text", VOICE: "voice",
                          STAGE: "voice", FORUM: "forum", MEDIA: "forum"}

#: Settings of a channel per family, with the value Discord means by "absent".
_TEXT = {"topic": None, "nsfw": False, "rate_limit_per_user": 0,
         "default_auto_archive_duration": None, "default_thread_rate_limit_per_user": 0}
CHANNEL_FIELDS: Dict[str, Dict[str, Any]] = {
    "category": {},
    "text": _TEXT,
    "voice": {"nsfw": False, "bitrate": 64000, "user_limit": 0, "rate_limit_per_user": 0,
              "rtc_region": None, "video_quality_mode": 1},
    "forum": {**_TEXT, "available_tags": [], "default_reaction_emoji": None,
              "default_sort_order": None, "default_forum_layout": 0},
}

#: Simple server settings. Channels and pictures are apart.
GUILD_FIELDS = ("name", "description", "verification_level", "default_message_notifications",
                "explicit_content_filter", "afk_timeout", "preferred_locale",
                "premium_progress_bar_enabled", "system_channel_flags")
GUILD_CHANNELS = ("afk_channel_id", "system_channel_id")
#: Picture -> server feature it needs.
GUILD_IMAGES: Dict[str, Optional[str]] = {
    "icon": None, "banner": "BANNER", "splash": "INVITE_SPLASH",
    "discovery_splash": "DISCOVERABLE"}

#: Modules a backup never holds: their settings are not only a config.
#: ``social_notifications`` lives in its own table (subscriptions shared with
#: the feeds service); ``bot_customization`` is Moddy's own profile, set
#: through Discord and partly paid.
EXCLUDED_MODULES = frozenset({"social_notifications", "bot_customization"})


def _id(value: Any) -> Optional[str]:
    return str(value) if value not in (None, "") else None


def role(raw: Mapping[str, Any], *, bot_id: Optional[int] = None) -> Dict[str, Any]:
    tags = raw.get("tags") or {}
    if raw.get("managed"):
        # The role of a bot, an integration or the boosts: Discord owns it. Only
        # who it is matters, for the channel permissions that name it.
        ours = bool(bot_id) and str(tags.get("bot_id") or "") == str(bot_id)
        return {"id": str(raw["id"]), "name": raw["name"], "managed": True, "ours": ours}
    colors = raw.get("colors") or {}
    return {
        "id": str(raw["id"]), "name": raw["name"], "managed": False,
        "position": int(raw.get("position") or 0), "permissions": str(raw.get("permissions") or 0),
        "color": int(raw.get("color") or 0),
        "colors": {k: colors.get(k) for k in ("primary_color", "secondary_color", "tertiary_color")}
        if colors.get("secondary_color") is not None else None,
        "hoist": bool(raw.get("hoist")), "mentionable": bool(raw.get("mentionable")),
        "unicode_emoji": raw.get("unicode_emoji"), "icon": raw.get("icon"),
    }


def overwrite(raw: Mapping[str, Any]) -> Dict[str, Any]:
    return {"id": str(raw["id"]), "type": int(raw["type"]),
            "allow": str(raw.get("allow") or 0), "deny": str(raw.get("deny") or 0)}


def _tag(raw: Mapping[str, Any]) -> Dict[str, Any]:
    out = {"name": raw.get("name") or "", "moderated": bool(raw.get("moderated")),
           "emoji_id": _id(raw.get("emoji_id")), "emoji_name": raw.get("emoji_name")}
    if raw.get("id") is not None:
        out["id"] = str(raw["id"])
    return out


def channel(raw: Mapping[str, Any], *, permissions: bool = True) -> Optional[Dict[str, Any]]:
    """None for what is not part of the structure (threads, directories…)."""
    kind = int(raw["type"])
    family = FAMILY.get(kind)
    if family is None:
        return None
    out: Dict[str, Any] = {"id": str(raw["id"]), "type": kind, "name": raw["name"],
                           "position": int(raw.get("position") or 0),
                           "parent_id": _id(raw.get("parent_id"))}
    for key, default in CHANNEL_FIELDS[family].items():
        value = raw.get(key)
        out[key] = default if value in (None, "") else value
    if family == "forum":
        out["available_tags"] = [_tag(tag) for tag in out["available_tags"]]
        reaction = out["default_reaction_emoji"]
        if reaction:
            out["default_reaction_emoji"] = {"emoji_id": _id(reaction.get("emoji_id")),
                                             "emoji_name": reaction.get("emoji_name")}
    if permissions:
        out["overwrites"] = [overwrite(o) for o in raw.get("permission_overwrites") or ()]
    return out


def settings(raw: Mapping[str, Any]) -> Dict[str, Any]:
    out = {key: raw.get(key) for key in GUILD_FIELDS if key in raw}
    out.update({key: _id(raw.get(key)) for key in GUILD_CHANNELS})
    out["images"] = {key: raw[key] for key in GUILD_IMAGES if raw.get(key)}
    return out


def emoji(raw: Mapping[str, Any]) -> Dict[str, Any]:
    return {"id": str(raw["id"]), "name": raw["name"], "animated": bool(raw.get("animated")),
            "roles": [str(r) for r in raw.get("roles") or ()]}


def sticker(raw: Mapping[str, Any]) -> Dict[str, Any]:
    return {"id": str(raw["id"]), "name": raw["name"], "description": raw.get("description") or "",
            "tags": raw.get("tags") or "", "format_type": int(raw.get("format_type") or 1)}


def strip_messages(config: Any) -> Any:
    """A module config without the ids of the messages it posted."""
    if isinstance(config, dict):
        return {k: strip_messages(v) for k, v in config.items() if k != "message_id"}
    if isinstance(config, list):
        return [strip_messages(v) for v in config]
    return config


def build(*, guild: Mapping[str, Any], roles: Iterable[Mapping[str, Any]],
          channels: Iterable[Mapping[str, Any]], elements: Iterable[str],
          bot_id: Optional[int] = None, emojis: Iterable[Mapping[str, Any]] = (),
          stickers: Iterable[Mapping[str, Any]] = (), modules: Optional[Dict[str, Any]] = None,
          language: Optional[str] = None) -> Dict[str, Any]:
    """The snapshot of a server, limited to ``elements``."""
    wanted = set(elements)
    all_roles = [role(r, bot_id=bot_id) for r in roles]
    if ROLES not in wanted:
        # Names stay: a channel permission is about a role.
        all_roles = [{k: r[k] for k in ("id", "name", "managed", "ours") if k in r}
                     for r in all_roles]
    data: Dict[str, Any] = {
        "version": VERSION,
        "guild": {"id": str(guild["id"]), "everyone_id": str(guild["id"]), "name": guild["name"]},
        "roles": all_roles,
        "channels": [], "settings": {}, "emojis": [], "stickers": [], "modules": {},
        "language": None,
    }
    if wanted & {CHANNELS, PERMISSIONS}:
        kept = (channel(c, permissions=PERMISSIONS in wanted) for c in channels)
        data["channels"] = [c for c in kept if c]
    if SETTINGS in wanted:
        data["settings"] = settings(guild)
    if EMOJIS in wanted:
        data["emojis"] = [emoji(e) for e in emojis if not e.get("managed")]
    if STICKERS in wanted:
        data["stickers"] = [sticker(s) for s in stickers]
    if MODULES in wanted:
        data["modules"] = {k: strip_messages(v) for k, v in (modules or {}).items()
                           if v and k not in EXCLUDED_MODULES}
        data["language"] = language
    return data


def counts(data: Mapping[str, Any]) -> Dict[str, int]:
    """How much of everything the snapshot holds, for the cards and lists."""
    everyone = data["guild"]["everyone_id"]
    kinds = [c["type"] for c in data["channels"]]
    return {
        "roles": sum(1 for r in data["roles"] if not r["managed"] and r["id"] != everyone
                     and "permissions" in r),
        "categories": kinds.count(CATEGORY),
        "channels": len(kinds) - kinds.count(CATEGORY),
        "permissions": sum(len(c.get("overwrites") or ()) for c in data["channels"]),
        "settings": sum(1 for k, v in data["settings"].items() if k != "images" and v is not None)
        + len(data["settings"].get("images") or ()),
        "emojis": len(data["emojis"]), "stickers": len(data["stickers"]),
        "modules": len(data["modules"]),
    }


def by_position(items: Iterable[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    return sorted(items, key=lambda i: (i.get("position", 0), int(i["id"])))


def by_rank(roles: Iterable[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """Lowest role first. On the same position, Discord puts the older role higher."""
    return sorted(roles, key=lambda r: (r.get("position", 0), -int(r["id"])))
