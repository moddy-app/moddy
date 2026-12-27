"""What a surveillance can watch.

The server logs declare some 170 events; a moderator does not pick them one by
one. They pick **actions** of the watched member, each covering a few log
events. Two actions have no log event at all (messages sent, reactions): the
logs never tell them, so only a forum surveillance can.

Pure: no Discord, no database.
"""

from __future__ import annotations

from typing import Iterable, List, Optional, Tuple

from core.serverlogs import registry

#: Actions only Moddy's surveillance writes: forum mode only.
MESSAGE_SEND = "message_send"
REACTION_ADD = "reaction_add"
REACTION_REMOVE = "reaction_remove"

#: Actions made of chosen log events (bare names).
_EVENT_ACTIONS = {
    "messages_sent": (MESSAGE_SEND,),
    "messages_edited": ("message_edit",),
    "messages_deleted": ("message_delete", "message_bulk_delete"),
    "reactions": (REACTION_ADD, REACTION_REMOVE),
    "voice": ("voice_user_join", "voice_user_leave", "voice_user_switch",
              "voice_user_move", "voice_user_kick", "voice_channel_full"),
    "roles": ("user_roles_update", "user_roles_add", "user_roles_remove"),
    "profile": ("user_name_update", "user_avatar_update"),
    "arrivals": ("user_join", "user_leave"),
    "sanctions": ("auto_moderation", "ban_add", "ban_remove", "user_kick", "kick_add",
                  "kick_remove", "mute_add", "mute_remove", "warn_add", "warn_remove",
                  "user_timed_out", "user_timeout_removed", "member_prune"),
    "commands": ("message_command_used",),
}

#: Actions made of whole log categories: every event of theirs that no action
#: above already holds.
_CATEGORY_ACTIONS = {
    "messages_published": ("messages",),
    "channels": ("channels",),
    "threads": ("threads",),
    "role_management": ("roles",),
    "server_settings": ("server",),
    "invites": ("invites",),
    "expressions": ("emojis", "stickers", "soundboard"),
    "events": ("events", "stage"),
    "polls": ("polls",),
    "integrations": ("webhooks", "applications"),
    "automod_rules": ("automod",),
    "cases": ("moderation",),
}

#: Events about the surveillance itself: never relayed to it.
SELF_EVENTS = frozenset({"surveillance_open", "surveillance_pause",
                         "surveillance_resume", "surveillance_end"})


def _actions() -> dict:
    taken = {event for events in _EVENT_ACTIONS.values() for event in events} | SELF_EVENTS
    actions = dict(_EVENT_ACTIONS)
    for action, categories in _CATEGORY_ACTIONS.items():
        actions[action] = tuple(
            spec.event for spec in registry.EVENTS.values()
            if spec.category in categories and spec.event not in taken)
    return actions


#: action -> log events (bare names). Order is the order shown in the picker.
#: A select holds 25 options at most.
ACTIONS = _actions()

ALL_ACTIONS: Tuple[str, ...] = tuple(ACTIONS)

#: Server-log icon of each action (``utils.emojis.log_emoji`` names). An action
#: with no icon that means it has none.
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
    "messages_published": "Channelsfollowed",
    "channels": "channls",
    "threads": "threads_icon",
    "role_management": "updaterole",
    "server_settings": "Servers_icon",
    "invites": "invitemember_icon",
    "expressions": "Stickers_icon",
    "events": "events_icon",
    "polls": "Poll_icon",
    "integrations": "Webhooks_icon",
    "automod_rules": "automod_icon",
}

#: Actions the server logs cannot tell: unavailable when pinging in the logs.
FORUM_ONLY = frozenset({"messages_sent", "reactions"})

_BY_EVENT = {event: action for action, events in ACTIONS.items() for event in events}


def action_of(event: str) -> Optional[str]:
    """The action a log event belongs to (``None`` = never relayed)."""
    return _BY_EVENT.get(event.rsplit(".", 1)[-1])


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
