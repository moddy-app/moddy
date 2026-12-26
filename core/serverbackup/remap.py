"""Module settings of one server, rewritten for the ids of another."""

from __future__ import annotations

import re
from typing import Any, Collection, Mapping

_MENTION = re.compile(r"(<(?:#|@&|a?:\w+:))(\d+)(>)")
_GONE = object()


def remap(value: Any, ids: Mapping[str, str], known: Collection[str]) -> Any:
    """``value`` with every known id replaced.

    ``ids``: source id -> id here. ``known``: every id of the source server; one
    that has no equivalent here is removed (``None``, or dropped from a list)
    rather than left pointing at another server. Any other number is untouched.
    """
    result = _walk(value, ids, known)
    return None if result is _GONE else result


def _walk(value: Any, ids: Mapping[str, str], known: Collection[str]) -> Any:
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            new_key = _walk(key, ids, known) if isinstance(key, str) and key.isdigit() else key
            if new_key is _GONE:
                continue
            item = _walk(item, ids, known)
            out[new_key] = None if item is _GONE else item
        return out
    if isinstance(value, list):
        return [v for v in (_walk(item, ids, known) for item in value) if v is not _GONE]
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return value
    text = str(value)
    if text.isdigit():
        if text in ids:
            return type(value)(ids[text])
        return _GONE if text in known else value
    if isinstance(value, str):
        return _MENTION.sub(lambda m: f"{m[1]}{ids.get(m[2], m[2])}{m[3]}", value)
    return value


def graft_messages(config: Any, live: Any) -> Any:
    """Put back the ``message_id`` of the panels already posted here, so a
    restored module edits its panel instead of posting a second one."""
    if isinstance(config, dict) and isinstance(live, dict):
        out = {k: graft_messages(v, live.get(k)) for k, v in config.items()}
        if live.get("message_id"):
            out["message_id"] = live["message_id"]
        return out
    if isinstance(config, list) and isinstance(live, list):
        by_id = {item["id"]: item for item in live if isinstance(item, dict) and "id" in item}
        return [graft_messages(item, by_id.get(item.get("id"))) if isinstance(item, dict) else item
                for item in config]
    return config
