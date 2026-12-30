"""Manage's private voice channels -> the ``temp_voice`` module (MDY-158).

The module is not in every version of Moddy: nothing of it is imported, the
stored shape is written as plain data (core/tempvoice/config.py). Channels that
are live at the time of the transfer become rows of ``temp_voice_channels``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping

from core.managemigration.base import (Conversion, Converter, GuildView, ModuleReport, integer,
                                       moment, snowflake, snowflakes, text, usable_channel)

MODULE_ID = "temp_voice"

ACTIONS = ("rename", "limit", "lock", "hide", "settings", "invite", "kick", "block", "access",
           "transfer", "waiting_room", "delete")
EMPTY_DELAYS = (0, 30, 60, 300, 600, 1800, 3600)
MAX_PER_USER = (1, 2, 3, 5)
_TOGGLES = (("allowRename", "rename"), ("allowLimit", "limit"), ("allowLock", "lock"),
            ("allowHide", "hide"), ("allowKick", "kick"), ("allowBan", "block"),
            ("allowTransfer", "transfer"))


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _template(value: Any, report: ModuleReport) -> str:
    name = " ".join(str(value or "").split())
    if "{userid}" in name:
        report.miss("voice_name_userid")
        name = name.replace("{userid}", "").strip()
    name = name.replace("{user}", "@{username}").replace("{displayname}", "{display_name}")
    return name[:80]


def convert(data: Mapping[str, Any], view: GuildView, report: ModuleReport) -> Conversion:
    data = _map(data)
    cfg = _map(data.get("config"))
    creator = usable_channel(view, cfg.get("creationChannelId"), report, "voice")
    category = usable_channel(view, cfg.get("categoryId"), report, "category") \
        if cfg.get("categoryMode") != "none" else None

    top = integer(cfg.get("maxLimit"), 20, 0, 10 ** 6)
    max_limit = min(max(top, 2), 99) if top > 0 else 99
    default_limit = min(integer(cfg.get("defaultLimit"), 5, 0, 99), max_limit)

    owner_only = bool(cfg.get("ownerOnly"))
    off = {action for key, action in _TOGGLES if cfg.get(key) is not None and not cfg.get(key)}
    if owner_only:
        off.update(("lock", "hide"))
    waiting = "off"
    if cfg.get("waitingRoomEnabled"):
        waiting = "auto" if cfg.get("waitingRoomAuto") else "optional"
    else:
        off.add("waiting_room")

    delay = integer(cfg.get("deleteDelay"), 30, -1, 10 ** 9)
    if delay < 0:
        report.miss("voice_never_deleted")
        empty_delay = EMPTY_DELAYS[-1]
    else:
        empty_delay = min(EMPTY_DELAYS, key=lambda d: (abs(d - delay), -d))
        if empty_delay != delay:
            report.miss("voice_delete_delay", seconds=empty_delay)
    wanted = integer(cfg.get("maxChannelsPerUser"), 1, -1, 10 ** 6)
    if wanted <= 0:
        per_user = MAX_PER_USER[-1]
    else:
        per_user = max((n for n in MAX_PER_USER if n <= wanted), default=1)
    if per_user != wanted:
        report.miss("voice_per_user", count=per_user)
    owner_left = cfg.get("ownerLeaveBehavior") or "delete"
    if owner_left not in ("transfer", "keep"):
        report.miss("voice_owner_leave")
        owner_left = "claim"

    managers = [r for r in snowflakes(cfg.get("adminRoleIds")) if r in view.roles]
    if len(managers) > 5:
        report.miss("voice_managers_limited")
    logs = usable_channel(view, cfg.get("logsChannelId"), report, "text", "news") \
        if cfg.get("logsEnabled") else None
    if _map(cfg.get("roleLimits")):
        report.miss("voice_role_limits")
    if cfg.get("creationCooldownSeconds"):
        report.miss("voice_cooldown")
    if cfg.get("panelBackground"):
        report.miss("voice_panel_background")

    def flag(*keys: str) -> bool:
        return any(cfg.get(k, True) for k in keys)

    if creator is None:
        # Nobody can create a channel without it, and Moddy refuses such a config.
        report.miss("voice_no_creator")
        return Conversion(report)
    config = {
        "creator_channel_ids": [creator],
        "category_id": category,
        "name_template": _template(cfg.get("defaultName") or "🔊・{displayname}", report) or "{user}",
        "default_limit": default_limit,
        "max_limit": max_limit,
        "default_locked": bool(cfg.get("defaultLocked")),
        "actions": [a for a in ACTIONS if a not in off],
        "empty_delay": empty_delay,
        "max_per_user": per_user,
        "owner_left": owner_left,
        "waiting_room": waiting,
        "manager_role_ids": managers[:5],
        "logs_channel_id": logs,
        "log_lifecycle": flag("logCreation", "logDeletion"),
        "log_settings": flag("logRename", "logPermissions"),
        "log_members": flag("logMembers"),
    }

    rows: List[Dict[str, Any]] = []
    for raw in _list(data.get("channels")):
        raw = _map(raw)
        channel = usable_channel(view, raw.get("channelId"), report, "voice")
        owner = snowflake(raw.get("ownerId"))
        if channel is None or owner is None:
            continue
        members = []
        for member in _list(raw.get("members")):
            user = snowflake(_map(member).get("userId"))
            kind = _map(member).get("permission")
            if kind == "manager":
                report.miss("voice_channel_manager")
                kind = "allow"
            if user and user != owner and kind in ("allow", "deny", "temp"):
                members.append({"user_id": user, "kind": kind})
        waiting_channel = snowflake(raw.get("waitingChannelId"))
        rows.append({
            "channel_id": channel, "owner_id": owner,
            "name": text(raw.get("name"), 100) or "?",
            "user_limit": integer(raw.get("userLimit"), 0, 0, 99),
            "locked": bool(raw.get("locked")), "hidden": bool(raw.get("hidden")),
            "creator_channel_id": creator,
            "waiting_channel_id": waiting_channel if waiting_channel in view.channels else None,
            "created_at": moment(raw.get("createdAt")),
            "members": members,
        })
    report.count("voice_channels", len(rows))
    return Conversion(report, config=config, rows={"channels": rows},
                      paused=cfg.get("enabled") in (False, 0, None))


CONVERTERS = (Converter("voice", MODULE_ID, convert),)
