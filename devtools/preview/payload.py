"""Anything a cog can send -> the JSON Discord would receive.

The payload comes from discord.py's own serialisers, so the picture shows what
would really be sent, not what the source code seems to say.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List

Payload = Dict[str, Any]
_EMOJI = re.compile(r"<a?:(\w{2,32}):\d{15,21}>")


@dataclass
class Rendered:
    """One message (or modal) ready to draw."""
    data: Payload
    files: Dict[str, bytes] = field(default_factory=dict)

    @property
    def is_modal(self) -> bool:
        return "title" in self.data and "components" in self.data


def to_messages(value: Any) -> List[Rendered]:
    """Normalise whatever a target returned. A list is several messages, except
    a list of embeds, which is one message."""
    import discord

    if isinstance(value, (list, tuple)):
        if not value:
            raise ValueError("nothing to draw: the target returned an empty list")
        if all(isinstance(v, discord.Embed) for v in value):
            return [_from_kwargs({"embeds": list(value)})]
        return [message for item in value for message in to_messages(item)]
    if isinstance(value, dict):
        return [_from_kwargs(value)]
    if isinstance(value, str):
        return [Rendered({"content": value})]
    if isinstance(value, discord.Embed):
        return [_from_kwargs({"embed": value})]
    if isinstance(value, discord.ui.Modal):
        return [Rendered(value.to_dict())]
    if hasattr(value, "to_components"):
        return [_from_kwargs({"view": value})]
    if isinstance(value, discord.ui.Item):
        return [Rendered({"components": [value.to_component_dict()]})]
    raise TypeError(
        f"cannot draw a {type(value).__name__}: expected a view, a modal, an embed, a text, "
        "a dict of send() arguments, or a list of those")


def icons_used(value: Any) -> List[str]:
    """Names of the custom emojis of a target, in order of appearance."""
    found: Dict[str, None] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("id") and set(node) <= {"id", "name", "animated"} and node.get("name"):
                found[node["name"]] = None      # the emoji of a button or an option
            for child in node.values():
                walk(child)
        elif isinstance(node, (list, tuple)):
            for child in node:
                walk(child)
        elif isinstance(node, str):
            found.update(dict.fromkeys(_EMOJI.findall(node)))

    for message in to_messages(value):
        walk(message.data)
    return list(found)


def _from_kwargs(kwargs: Payload) -> Rendered:
    """``send(**kwargs)`` arguments, or a raw API payload."""
    import discord

    if kwargs.get("type") and "components" not in kwargs or kwargs.get("type") == 17:
        return Rendered({"components": [kwargs]})  # one bare component
    if "title" in kwargs and "components" in kwargs:
        return Rendered(dict(kwargs))  # a modal payload
    data: Payload = {}
    files: Dict[str, bytes] = {}
    if kwargs.get("content") is not None:
        data["content"] = str(kwargs["content"])
    embeds = list(kwargs.get("embeds") or [])
    if kwargs.get("embed") is not None:
        embeds.insert(0, kwargs["embed"])
    if embeds:
        data["embeds"] = [e.to_dict() if isinstance(e, discord.Embed) else e for e in embeds]
    components = kwargs.get("components")
    view = kwargs.get("view")
    if view is not None:
        components = view.to_components()
    if components:
        data["components"] = components
    uploads = list(kwargs.get("files") or kwargs.get("attachments") or [])
    if kwargs.get("file") is not None:
        uploads.insert(0, kwargs["file"])
    for upload in uploads:
        if isinstance(upload, discord.File):
            upload.fp.seek(0)
            files[upload.filename] = upload.fp.read()
            upload.fp.seek(0)
    if not data and not files:
        raise ValueError("nothing to draw: no content, embed, view or file "
                         f"(got the keys {sorted(kwargs)})")
    return Rendered(data, files)


def walk(node: Any):
    """Every dict nested in a payload."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from walk(value)
