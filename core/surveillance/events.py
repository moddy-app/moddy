"""What a surveillance can watch.

The server logs declare some 170 events; a moderator does not pick them one by
one. They pick **actions** of the watched member, each covering a few log
events. Two actions have no log event at all (messages sent, reactions): the
logs never tell them, so only a forum surveillance can.

Pure: no Discord, no database.
"""

from __future__ import annotations

from typing import Iterable, List, Optional, Tuple

#: Actions only Moddy's surveillance writes: forum mode only.
MESSAGE_SEND = "message_send"
REACTION_ADD = "reaction_add"
REACTION_REMOVE = "reaction_remove"

#: action -> log events (bare names). Order is the order shown in the picker.
ACTIONS = {
    "messages_sent": (MESSAGE_SEND,),
    "messages_edited": ("message_edit",),
    "messages_deleted": ("message_delete", "message_bulk_delete"),
    "reactions": (REACTION_ADD, REACTION_REMOVE),
    "voice": ("voice_user_join", "voice_user_leave", "voice_user_switch",
              "voice_user_move", "voice_user_kick"),
    "roles": ("user_roles_update", "user_roles_add", "user_roles_remove"),
    "profile": ("user_name_update", "user_avatar_update"),
    "arrivals": ("user_join", "user_leave"),
    "sanctions": ("auto_moderation", "ban_add", "ban_remove", "user_kick", "kick_add",
                  "kick_remove", "mute_add", "mute_remove", "warn_add", "warn_remove",
                  "user_timed_out", "user_timeout_removed"),
    "commands": ("message_command_used",),
}

#: Every other thing the member does (channels, threads, invites...).
OTHER = "other"

ALL_ACTIONS: Tuple[str, ...] = tuple(ACTIONS) + (OTHER,)

#: Server-log icon of each action (``utils.emojis.log_emoji`` names).
ACTION_ICONS = {
    "messages_sent": "messages_icon",
    "messages_edited": "Edit",
    "messages_deleted": "messageremove",
    "reactions": "Emojis_icon",
    "voice": "voice_icon",
    "roles": "roleicon_icon",
    "profile": "updatemember",
    "arrivals": "members_icon",
    "sanctions": "mod_icon",
    "commands": "slash",
    OTHER: "moreoptions",
}

#: Actions the server logs cannot tell: unavailable when pinging in the logs.
FORUM_ONLY = frozenset({"messages_sent", "reactions"})

#: Events about the surveillance itself: never relayed to it.
SELF_EVENTS = frozenset({"surveillance_open", "surveillance_pause",
                         "surveillance_resume", "surveillance_end"})

_BY_EVENT = {event: action for action, events in ACTIONS.items() for event in events}


def action_of(event: str) -> Optional[str]:
    """The action a log event belongs to (``None`` = never relayed)."""
    event = event.rsplit(".", 1)[-1]
    if event in SELF_EVENTS:
        return None
    return _BY_EVENT.get(event, OTHER)


def actions_for_mode(mode: str) -> Tuple[str, ...]:
    if mode == "ping":
        return tuple(a for a in ALL_ACTIONS if a not in FORUM_ONLY)
    return ALL_ACTIONS


def clean_actions(values: Optional[Iterable[str]], mode: str) -> List[str]:
    """The known actions of ``values`` usable in ``mode``; all of them when none given."""
    allowed = actions_for_mode(mode)
    if not values:
        return list(allowed)
    wanted = set(values)
    return [a for a in allowed if a in wanted]
