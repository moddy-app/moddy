"""A Discord server template (``discord.new/<code>``) as a snapshot.

A template is Discord's own export: roles, channels, permissions and a few
settings, with small placeholder ids (0 is @everyone). Discord only uses it to
create a NEW server, and no longer lets a bot do so; turned into a snapshot, it
goes through the same restoration as a Moddy backup, on an existing server.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping

from core.serverbackup import snapshot
from core.serverbackup.elements import TEMPLATE_ELEMENTS

EVERYONE = "0"


def to_snapshot(payload: Mapping[str, Any]) -> Dict[str, Any]:
    source = payload["serialized_source_guild"]
    # Roles carry no position: the list order is the hierarchy, lowest first.
    roles = [{**r, "position": index} for index, r in enumerate(source.get("roles") or ())]
    data = snapshot.build(
        guild={**source, "id": EVERYONE}, roles=roles, channels=source.get("channels") or (),
        elements=TEMPLATE_ELEMENTS)
    # The real server id would make its members' ids look usable here; a
    # template never holds a picture either.
    data["settings"]["images"] = {}
    for role in data["roles"]:
        role["icon"] = None
    return data
