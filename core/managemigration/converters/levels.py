"""Manage ``levels`` -> Moddy ``levels``.

Moddy stores XP and a list of levels, each starting at an XP the admins chose.
The list is built from Manage's curve, so a member keeps the same XP and level.
"""

from __future__ import annotations

from core.levels.scale import XP_CEILING, Scale
from modules.levels import (DEFAULT_AMOUNTS, MAX_LEVEL_NAME, MAX_LEVEL_ROLES, MAX_LEVELS,
                            MAX_MESSAGE_LENGTH, MAX_MULTIPLIER, MAX_MULTIPLIERS,
                            MIN_MULTIPLIER)
from core.activity import sources as activity

from ..base import (Conversion, Converter, integer, moment, snowflake, text, usable_channel,
                    usable_role)
from ._common import items, mapping, part

MANAGE_REWARD_MESSAGE = "{user} a débloqué la récompense : **{role}** !"
MANAGE_LEVEL_MESSAGE = "Félicitation {user} tu es désormais au niveau {niveau}"


def manage_xp(level: int) -> int:
    """XP at which ``level`` starts in Manage (utils/levelCalculations.js)."""
    return 5 * level * (level + 1) * (2 * level + 1) // 6 + 50 * level * (level + 1) // 2 \
        + 100 * level


def manage_level(xp: int) -> int:
    low, high = 0, 1
    while manage_xp(high) <= xp:
        high *= 2
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if manage_xp(middle) <= xp else (low, middle)
    return low


def _sources(config) -> dict:
    """Manage earns from messages and voice only: every other source is off."""
    result = {key: {name: 0 for name in source.amounts}
              for key, source in activity.SOURCES.items()}
    low = integer(config.get("xp_msg_min"), 15, 0, activity.MAX_AMOUNT)
    result["message"] = {"min": low,
                         "max": integer(config.get("xp_msg_max"), 25, low, activity.MAX_AMOUNT),
                         "cooldown": integer(config.get("xp_msg_cooldown"), 60, 0, 3600)}
    low = integer(config.get("xp_vocal_min"), 10, 0, activity.MAX_AMOUNT)
    result["voice"] = {"min": low,
                       "max": integer(config.get("xp_vocal_max"), 20, low, activity.MAX_AMOUNT)}
    return result


def convert(source, view, report) -> Conversion:
    data, paused = part(source)
    result = Conversion(report=report, paused=paused)
    config = mapping(data.get("config"))

    members = []
    for member in items(data.get("members")):
        user = snowflake(member.get("userId"))
        if user is None:
            continue
        members.append({"member_id": user, "xp": integer(member.get("xp"), 0, 0, XP_CEILING),
                        "last_activity_at": moment(member.get("lastMessageAt"))})
    above = sum(1 for m in members if manage_level(m["xp"]) > MAX_LEVELS)
    if above:
        report.miss("levels_above_cap", count=above, max=MAX_LEVELS)

    rewards = sorted((r for r in items(data.get("rewards"))
                      if integer(r.get("level"), 0, 0, 10 ** 6) > 0),
                     key=lambda r: integer(r.get("level"), 0, 0, 10 ** 6))
    highest = max([integer(r.get("level"), 0, 0, 10 ** 6) for r in rewards]
                  + [manage_level(m["xp"]) for m in members] + [0])
    ceiling = integer(config.get("max_level"), 0, 0, 10 ** 6)
    # Manage without a maximum goes on for ever: give every level Moddy holds.
    count = min(MAX_LEVELS, max(ceiling, highest) if ceiling else MAX_LEVELS)
    levels = [{"xp": manage_xp(n), "name": None, "role_ids": []} for n in range(1, count + 1)]

    roles_given = 0
    for reward in rewards:
        number = integer(reward.get("level"), 0, 0, 10 ** 6)
        if number > count:
            report.miss("levels_reward_above_cap", level=number)
            continue
        level = levels[number - 1]
        if (reward.get("type") or "role") != "role":
            name = text(reward.get("title"), MAX_LEVEL_NAME)
            if name and level["name"] is None:
                level["name"] = " ".join(name.split())
            elif name:
                report.miss("levels_reward_overflow", level=number)
            continue
        role = usable_role(view, reward.get("roleId"), report)
        if role is None or role in level["role_ids"]:
            continue
        if role == view.guild_id or role not in view.assignable_roles:
            report.miss("role_not_given", id=str(role))
        elif len(level["role_ids"]) >= MAX_LEVEL_ROLES:
            report.miss("levels_reward_overflow", level=number)
        else:
            level["role_ids"].append(role)
            roles_given += 1

    multipliers = {}
    for boost in items(config.get("xp_boosts")):
        role = usable_role(view, boost.get("roleId"), report)
        if role is None:
            continue
        try:
            value = float(boost.get("multiplier"))
        except (TypeError, ValueError):
            value = 0.0
        if not value >= MIN_MULTIPLIER or len(multipliers) >= MAX_MULTIPLIERS:
            report.miss("levels_multiplier", id=str(role))
            continue
        multipliers[role] = max(multipliers.get(role, 0), round(min(value, MAX_MULTIPLIER), 2))

    # Manage only announces a level when a channel is set.
    channel = usable_channel(view, config.get("levelup_channel"), report, "text", "news",
                             "voice", "stage")
    message = text(config.get("levelup_message"), 4000, MANAGE_LEVEL_MESSAGE)
    message = message.replace("{niveau}", "{level}")[:MAX_MESSAGE_LENGTH]
    if channel and text(config.get("reward_message"), 500, MANAGE_REWARD_MESSAGE) \
            != MANAGE_REWARD_MESSAGE:
        report.miss("levels_reward_message")

    result.config = {
        "sources": _sources(config),
        "announce": ["channel"] if channel else [],
        "announce_channel_id": channel,
        "announce_message": message,
        "announce_card": channel is not None,
        "levels": levels,
        "rewards_stack": config.get("reward_type") != "replace",
        "rewards_removed_on_drop": False,
        "multipliers": [{"role_id": r, "multiplier": v} for r, v in multipliers.items()],
        "reset_on_leave": bool(config.get("lose_xp_on_leave")),
        "decay_enabled": False,
    }
    if members:
        result.rows["members"] = members
    report.count("levels", count)
    report.count("reward_roles", roles_given)
    report.count("members", len(members))
    return result


CONVERTERS = (Converter("levels", "levels", convert),)
