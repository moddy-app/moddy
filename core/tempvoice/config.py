"""Stored configuration of the Temporary voice channels module.

The module's configuration lives in ``guilds.data.modules.temp_voice`` like
every other module. This file owns what that JSON means: the defaults, the
bounds, and :func:`normalize_config`, which turns whatever is stored (a
dashboard write, an older shape, a hand edit) into a configuration the rest of
the code can trust. Nothing here raises: a bad value is replaced by its
default, never propagated.

Keys
----
``creator_channel_ids``  voice channels a member joins to get a channel (max 5)
``category_id``          where new channels go; ``None`` = under the creator
``name_template``        see :mod:`core.tempvoice.template`
``default_limit``        member limit of a new channel, ``0`` = unlimited
``max_limit``            highest limit an owner may set
``default_locked``       new channels start locked
``actions``              panel actions an owner may use (see :data:`ACTIONS`)
``empty_delay``          seconds an empty channel lives on before deletion
``max_per_user``         channels one member may own at once
``owner_left``           ``claim`` | ``transfer`` | ``keep``
``waiting_room``         ``off`` | ``optional`` | ``auto``
``manager_role_ids``     moderator roles: use any channel's panel, join private channels
``logs_channel_id``      where the activity log is posted
``log_lifecycle`` / ``log_settings`` / ``log_members``  which events are logged
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

MODULE_ID = "temp_voice"

MAX_CREATORS = 5
MAX_MANAGER_ROLES = 5
MAX_NAME_TEMPLATE = 80
MAX_USER_LIMIT = 99

DEFAULT_NAME_TEMPLATE = "{user}"

#: Panel actions an admin can switch on or off. The order is the order they are
#: listed in /config; the panel lays them out its own way.
ACTIONS = (
    "rename", "limit", "lock", "hide", "settings",
    "invite", "kick", "block", "access",
    "transfer", "waiting_room", "delete",
)

#: Seconds an empty channel survives. ``0`` deletes it right away. There is no
#: "never": a temporary channel that never goes away is a channel, and every
#: setting here exists so that the server does not fill up with dead ones.
EMPTY_DELAYS = (0, 30, 60, 300, 600, 1800, 3600)
DEFAULT_EMPTY_DELAY = 30

MAX_PER_USER_CHOICES = (1, 2, 3, 5)
OWNER_LEFT_CHOICES = ("claim", "transfer", "keep")
WAITING_ROOM_CHOICES = ("off", "optional", "auto")

CONFIG_DEFAULTS: Dict[str, Any] = {
    "creator_channel_ids": [],
    "category_id": None,
    "name_template": DEFAULT_NAME_TEMPLATE,
    "default_limit": 0,
    "max_limit": MAX_USER_LIMIT,
    "default_locked": False,
    "actions": list(ACTIONS),
    "empty_delay": DEFAULT_EMPTY_DELAY,
    "max_per_user": 1,
    "owner_left": "claim",
    "waiting_room": "optional",
    "manager_role_ids": [],
    "logs_channel_id": None,
    "log_lifecycle": True,
    "log_settings": True,
    "log_members": True,
}


def _snowflake(value: Any) -> Optional[int]:
    text = str(value if value is not None else "")
    return int(text) if text.isdigit() and int(text) > 0 else None


def _snowflakes(value: Any, cap: int) -> List[int]:
    if not isinstance(value, (list, tuple)):
        return []
    seen: List[int] = []
    for item in value:
        sid = _snowflake(item)
        if sid is not None and sid not in seen:
            seen.append(sid)
    return seen[:cap]


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _choice(value: Any, allowed, default):
    return value if value in allowed else default


def normalize_config(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A complete, trustworthy configuration from whatever is stored.

    Unknown keys are kept untouched (``state``, ``app``, anything a newer
    version wrote): they are not this function's to drop.
    """
    raw = dict(raw or {})
    out = dict(raw)
    d = CONFIG_DEFAULTS

    out["creator_channel_ids"] = _snowflakes(raw.get("creator_channel_ids"), MAX_CREATORS)
    out["category_id"] = _snowflake(raw.get("category_id"))

    template = raw.get("name_template")
    template = " ".join(str(template).split()) if isinstance(template, str) else ""
    out["name_template"] = template[:MAX_NAME_TEMPLATE] or DEFAULT_NAME_TEMPLATE

    max_limit = _int(raw.get("max_limit"), d["max_limit"], 2, MAX_USER_LIMIT)
    out["max_limit"] = max_limit
    out["default_limit"] = _int(raw.get("default_limit"), d["default_limit"], 0, max_limit)
    out["default_locked"] = _bool(raw.get("default_locked"), d["default_locked"])

    actions = raw.get("actions")
    if isinstance(actions, (list, tuple)):
        out["actions"] = [a for a in ACTIONS if a in actions]
    else:
        out["actions"] = list(ACTIONS)

    delay = raw.get("empty_delay")
    out["empty_delay"] = delay if delay in EMPTY_DELAYS else DEFAULT_EMPTY_DELAY
    out["max_per_user"] = _choice(raw.get("max_per_user"), MAX_PER_USER_CHOICES, d["max_per_user"])
    out["owner_left"] = _choice(raw.get("owner_left"), OWNER_LEFT_CHOICES, d["owner_left"])
    out["waiting_room"] = _choice(raw.get("waiting_room"), WAITING_ROOM_CHOICES, d["waiting_room"])
    out["manager_role_ids"] = _snowflakes(raw.get("manager_role_ids"), MAX_MANAGER_ROLES)
    out["logs_channel_id"] = _snowflake(raw.get("logs_channel_id"))
    for key in ("log_lifecycle", "log_settings", "log_members"):
        out[key] = _bool(raw.get(key), d[key])
    return out


def action_enabled(config: Dict[str, Any], action: str) -> bool:
    """Whether owners may use ``action`` on this server."""
    return action in (config.get("actions") or ())


def config_problems(config: Dict[str, Any]) -> List[str]:
    """Reasons a (normalized) configuration cannot be saved, as i18n keys under
    ``modules.temp_voice.errors``. Discord-side checks (do the channels exist,
    can the bot use them) are the module's job, not this file's."""
    problems: List[str] = []
    if not config.get("creator_channel_ids"):
        problems.append("creator_required")
    return problems
