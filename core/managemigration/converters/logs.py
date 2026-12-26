"""Manage ``logs`` -> Moddy ``logs``, event by event.

Manage routes each event to its own channel or to its category's one; Moddy
routes a whole category. So a Moddy category gets one channel (the one most of
its events used) and only the events Manage was logging are left on.
"""

from __future__ import annotations

from collections import Counter

from core.serverlogs import registry

from ..base import Conversion, Converter, snowflake, usable_channel
from ._common import mapping, part

_SERVER_UPDATES = tuple(
    e for e in registry.CATEGORIES["server"].events
    if not e.startswith(("ban_", "user_", "backup_")) and e != "member_prune")


def _of(category: str, *prefixes: str, without: tuple = ()) -> tuple:
    return tuple((category, e) for e in registry.CATEGORIES[category].events
                 if e.startswith(prefixes) and e not in without)


_AUTOMOD = (("moderation", "auto_moderation"),)

#: (Manage category, Manage event) -> Moddy (category, event) pairs.
EVENTS = {
    ("messages", "messageDelete"): (("messages", "message_delete"),
                                    ("messages", "message_bulk_delete")),
    ("messages", "messageUpdate"): (("messages", "message_edit"),),
    ("members", "guildMemberAdd"): (("server", "user_join"),),
    ("members", "guildMemberRemove"): (("server", "user_leave"),),
    ("members", "memberNicknameChanged"): (("users", "user_name_update"),),
    ("roles", "memberRolesAdded"): (("users", "user_roles_add"), ("users", "user_roles_update")),
    ("roles", "memberRolesRemoved"): (("users", "user_roles_remove"),
                                      ("users", "user_roles_update")),
    ("roles", "roleCreate"): (("roles", "role_create"),),
    ("roles", "roleDelete"): (("roles", "role_delete"),),
    ("roles", "roleUpdate"): _of("roles", "role_", without=("role_create", "role_delete")),
    ("moderation", "warn"): (("moderation", "warn_add"),),
    ("moderation", "unwarn"): (("moderation", "warn_remove"),),
    ("moderation", "ban"): (("moderation", "ban_add"),),
    ("moderation", "tempban"): (("moderation", "ban_add"),),
    ("moderation", "unban"): (("moderation", "ban_remove"),),
    ("moderation", "untempban"): (("moderation", "ban_remove"),),
    ("moderation", "kick"): (("moderation", "kick_add"),),
    ("moderation", "mute"): (("moderation", "mute_add"),),
    ("moderation", "unmute"): (("moderation", "mute_remove"),),
    ("moderation", "appeal_refuse"): (),
    **{("automod", name): _AUTOMOD for name in (
        "antiInvites", "antiLinks", "antiSpam", "antiMentions", "antiCaps", "antiEmojis",
        "antiDuplicate", "antiRepeatedCharacters", "antiBadWords", "antiTokenGrab",
        "antiCompromisedAccount", "nicknameCleaner", "discordNative")},
    ("channels", "channelCreate"): (("channels", "channel_create"),),
    ("channels", "channelDelete"): (("channels", "channel_delete"),),
    ("channels", "channelUpdate"): _of("channels", "channel_",
                                       without=("channel_create", "channel_delete")),
    ("voice", "voiceJoin"): (("voice", "voice_user_join"),),
    ("voice", "voiceLeave"): (("voice", "voice_user_leave"),),
    ("voice", "voiceMove"): (("voice", "voice_user_switch"), ("voice", "voice_user_move")),
    ("voice", "voiceServerMute"): (),
    ("voice", "voiceServerUnmute"): (),
    ("server", "guildUpdate"): tuple(("server", e) for e in _SERVER_UPDATES),
    ("invites", "inviteCreate"): (("invites", "invite_create"),),
    ("invites", "inviteDelete"): (("invites", "invite_delete"),),
    ("emojis", "emojiCreate"): (("emojis", "emoji_create"),),
    ("emojis", "emojiDelete"): (("emojis", "emoji_delete"),),
    ("emojis", "emojiUpdate"): (("emojis", "emoji_name_update"),
                                ("emojis", "emoji_roles_update")),
    ("stickers", "stickerCreate"): (("stickers", "sticker_create"),),
    ("stickers", "stickerDelete"): (("stickers", "sticker_delete"),),
    ("threads", "threadCreate"): (("threads", "thread_create"),),
    ("threads", "threadDelete"): (("threads", "thread_delete"),),
    ("threads", "threadUpdate"): _of("threads", "thread_",
                                     without=("thread_create", "thread_delete")),
    ("webhooks", "webhookUpdate"): _of("webhooks", "webhook_"),
}

_NOT_LOGGED = {"appeal_refuse": "logs_appeals_not_logged",
               "voiceServerMute": "logs_voice_mute_not_logged",
               "voiceServerUnmute": "logs_voice_mute_not_logged"}


def convert(source, view, report) -> Conversion:
    data, paused = part(source)
    result = Conversion(report=report, paused=paused)
    categories = mapping(data.get("categories"))
    routes = {}   # moddy category -> [(channel, moddy event)]
    for (manage_category, manage_event), targets in EVENTS.items():
        category = mapping(categories.get(manage_category))
        event = mapping(mapping(category.get("events")).get(manage_event))
        if not category or category.get("enabled") is False or event.get("enabled") is False:
            continue
        raw = snowflake(event.get("channelId")) or snowflake(category.get("channelId"))
        channel = usable_channel(view, raw, report, "text", "news", "forum", "thread",
                                 "voice", "stage")
        if channel is None:
            continue
        if not targets:
            report.miss(_NOT_LOGGED[manage_event])
        for moddy_category, moddy_event in targets:
            routes.setdefault(moddy_category, []).append((channel, moddy_event))

    stored = {}
    for moddy_category, pairs in routes.items():
        counts = Counter(channel for channel, _ in pairs)
        main = counts.most_common(1)[0][0]
        for channel in counts:
            if channel != main:
                report.miss("logs_channel_merged", source=str(channel), target=str(main))
        kept = {event for _, event in pairs}
        stored[moddy_category] = {
            "channel_ids": [main],
            "disabled_events": sorted(
                set(registry.CATEGORIES[moddy_category].events) - kept)}
    if stored:
        result.config = {"categories": stored, "ignored_channel_ids": [],
                         "ignored_role_ids": [], "ignore_bots": False,
                         "attach_transcripts": True, "merge_duplicates": True}
        report.count("log_categories", len(stored))
    return result


CONVERTERS = (Converter("logs", "logs", convert),)
