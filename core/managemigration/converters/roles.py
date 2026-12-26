"""Manage ``autorole`` + ``tagrole`` -> Moddy ``auto_role`` (merged)."""

from __future__ import annotations

from ..base import Conversion, Converter, snowflake, snowflakes, usable_role
from ._common import mapping, part

MODULE = "auto_role"
LISTS = ("member_roles", "bot_roles", "tag_roles")
MAX_ROLES = 25


def _given(view, value, report):
    """A role Moddy can really give: auto_role refuses any other one."""
    role = usable_role(view, value, report)
    if role is None:
        return None
    if role == view.guild_id or role not in view.assignable_roles:
        report.miss("role_not_given", id=str(role))
        return None
    return role


def _merge(view, report, additions, paused) -> Conversion:
    """The stored roles plus ours. Whether a part switched off in Manage may be
    written over an active one is the writer's choice (it knows the state)."""
    stored = mapping(view.modules.get(MODULE))
    lists = {key: snowflakes(stored.get(key)) for key in LISTS}
    result = Conversion(report=report, paused=paused)
    if not any(additions.values()):
        return result
    for key, roles in additions.items():
        lists[key] = list(dict.fromkeys(lists[key] + roles))[:MAX_ROLES]
    result.config = lists
    report.count("roles", sum(len(roles) for roles in additions.values()))
    return result


def convert_autorole(source, view, report) -> Conversion:
    data, paused = part(source)
    additions = {}
    for field, key in (("members", "member_roles"), ("bots", "bot_roles")):
        role = _given(view, data.get(field), report)
        if role is not None:
            additions[key] = [role]
    boost = snowflake(data.get("boost"))
    if boost is not None:
        report.miss("autorole_boost", id=str(boost))
    return _merge(view, report, additions, paused)


def convert_tagrole(source, view, report) -> Conversion:
    data, paused = part(source)
    role = _given(view, data.get("roleId"), report)
    return _merge(view, report, {"tag_roles": [role]} if role else {}, paused)


CONVERTERS = (
    Converter("autorole", MODULE, convert_autorole, merges=("tagrole",)),
    Converter("tagrole", MODULE, convert_tagrole, merges=("autorole",)),
)
