"""The text file the team keeps of a transfer: every setting before and after.

Pure: what goes in is already read, what comes out is a string. Members' data
(balances, sanctions, applications, ticket messages…) is counted, never copied:
this file lives in a staff channel, out of reach of /privacy.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

#: Parts of a Manage export that are about members, not settings.
MEMBER_DATA = {
    "tickets": ("open",), "modmail": ("open",), "sanctions": ("items",),
    "levels": ("members",), "economy": ("members",), "recruitment": ("applications",),
    "voice": ("channels",),
}
#: Longer than any real setting: a picture stored as text.
MAX_TEXT = 6000
_ID = re.compile(r"\b\d{17,20}\b")


def settings_only(key: str, data: Any) -> Any:
    """The settings of one exported Manage module."""
    if not isinstance(data, Mapping):
        return data
    hidden = MEMBER_DATA.get(key, ())
    return {name: f"({len(value)} not copied: members' data)"
            if name in hidden and isinstance(value, (list, dict)) else value
            for name, value in data.items()}


def _shorten(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _shorten(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_shorten(v) for v in value]
    if isinstance(value, str) and len(value) > MAX_TEXT:
        return f"{value[:80]}… ({len(value)} characters)"
    return value


def _block(name: str, value: Any) -> str:
    body = "(nothing)" if value in (None, {}, []) else json.dumps(
        _shorten(value), ensure_ascii=False, indent=2, default=str)
    return f"--- {name} ---\n{body}"


def _section(title: str, blocks: Iterable[str]) -> str:
    line = "=" * 70
    return f"{line}\n{title}\n{line}\n\n" + ("\n\n".join(blocks) or "(nothing)")


def build(*, header: List[str], results: Mapping[str, List[str]],
          export: Optional[Mapping[str, Any]], before: Mapping[str, Any],
          after: Mapping[str, Any], name_of: Callable[[int], Optional[str]]) -> str:
    """``results``: lines per module. ``export``: the export's ``modules``, None when
    nothing was read from Manage. ``before`` / ``after``: what Moddy stored. ``name_of``
    names an id when it is a channel or a role of the server."""
    parts = ["\n".join(header),
             _section("RESULT", [f"{title}\n" + "\n".join(f"  - {line}" for line in lines)
                                 for title, lines in results.items()])]
    if export is not None:
        parts.append(_section("BEFORE: SETTINGS ON MANAGE", [
            _block(key, "(unreadable)" if part.get("error")
                   else settings_only(key, part.get("data")))
            for key, part in export.items() if isinstance(part, Mapping)]))
    parts.append(_section("BEFORE: SETTINGS ON MODDY",
                          [_block(key, value) for key, value in sorted(before.items())]))
    changed: Dict[str, Any] = {key: after.get(key) for key in sorted({*before, *after})
                               if before.get(key) != after.get(key)}
    same = sorted(key for key in after if key not in changed)
    blocks = [_block(key, value) for key, value in changed.items()]
    if same:
        blocks.append("Unchanged: " + ", ".join(same))
    parts.append(_section("AFTER: SETTINGS ON MODDY", blocks))

    text = "\n\n".join(parts)
    names = {raw: name for raw in dict.fromkeys(_ID.findall(text)) if (name := name_of(int(raw)))}
    if names:
        text += "\n\n" + _section("CHANNELS AND ROLES",
                                  ["\n".join(f"{raw}  {name}" for raw, name in names.items())])
    return text + "\n"
