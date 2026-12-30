"""What Discord refuses in a message or a form.

From https://docs.discord.com/developers/components/reference, plus the limits
of docs/guides/NEXT_COMPONENTS.md. Each problem is one sentence.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterator, List

V2 = 1 << 15
_SELECTS = (3, 5, 6, 7, 8)
_V2_ONLY = (9, 10, 12, 13, 14, 17, 24)
#: A text nobody meant to show: a value left empty, a word that was not replaced,
#: a translation that is missing.
_LEFTOVER = re.compile(r"\b(?:None|NaN|undefined)\b|<(?:bound method|function|coroutine|\w+\.\w+ object)"
                       r"|\[[a-z][\w]*(?:\.[\w-]+){2,}\]")
_PLACEHOLDER = re.compile(r"(?<!`)(?<!<t:)\{[a-z_]{2,24}\}(?!`)")


#: What an admin may write in a message, replaced when it is sent.
_WORDS = {"{%s}" % word for word in (
    "server", "user", "username", "display_name", "member_count", "timestamp", "number", "user_id",
    "level", "role", "count", "name", "owner", "channel", "creator", "title", "link", "category")}


def walk(node: Any) -> Iterator[Dict[str, Any]]:
    """Every component of a payload, in reading order."""
    if isinstance(node, list):
        for child in node:
            yield from walk(child)
    elif isinstance(node, dict):
        if isinstance(node.get("type"), int):
            yield node
        for key in ("components", "component", "accessory", "items", "groups", "actions"):
            if key in node:
                yield from walk(node[key])


def _length(out: List[str], node: Dict, key: str, most: int, least: int = 0) -> None:
    value = node.get(key)
    if value is None:
        return
    # Discord counts UTF-16 units, like JavaScript.
    size = len(str(value).encode("utf-16-le")) // 2
    if not least <= size <= most:
        out.append(f"{key} of {size} characters in a component {node.get('type')} "
                   f"({least} to {most}): {str(value)[:40]!r}")


def component_problems(components: List[Dict], *, modal: bool = False) -> List[str]:
    out: List[str] = []
    nodes = list(walk(components))
    if not modal and len(nodes) > 40:
        out.append(f"{len(nodes)} components (40 at most)")
    if not modal and any(n["type"] in _V2_ONLY for n in nodes):
        size = sum(len(str(n.get("content", ""))) for n in nodes if n["type"] == 10)
        if size > 4000:
            out.append(f"{size} characters of text in the message (4000 at most)")
    seen: set = set()
    for node in nodes:
        kind, ident = node["type"], node.get("custom_id")
        if ident is not None:
            _length(out, node, "custom_id", 100, 1)
            if ident in seen:
                out.append(f"custom_id used twice: {ident}")
            seen.add(ident)
        if kind == 1:
            children = node.get("components") or []
            width = sum(5 if c["type"] in _SELECTS else 1 for c in children)
            if not children or width > 5:
                out.append(f"row with {len(children)} components (1 to 5 buttons, or 1 list)")
        elif kind == 2:
            _length(out, node, "label", 80)
            style = node.get("style")
            if style == 5 and not node.get("url") or style not in (5, 6) and not ident:
                out.append(f"button without url or custom_id: {node.get('label')!r}")
            if not node.get("label") and not node.get("emoji") and style != 6:
                out.append(f"button without label nor emoji: {ident}")
        elif kind in _SELECTS:
            _length(out, node, "placeholder", 150)
            least, most = node.get("min_values", 1), node.get("max_values", 1)
            if not 0 <= least <= 25 or not 1 <= most <= 25 or least > most:
                out.append(f"list {ident}: from {least} to {most} choices")
            if kind == 3:
                options = node.get("options") or []
                if not 1 <= len(options) <= 25:
                    out.append(f"list {ident}: {len(options)} options (1 to 25)")
                elif most > len(options):
                    out.append(f"list {ident}: {most} choices for {len(options)} options")
                _options(out, options, ident, most)
            elif len(node.get("default_values") or []) > most:
                out.append(f"list {ident}: too many values already chosen")
        elif kind == 4:
            for key, most, least in (("label", 45, 1), ("placeholder", 100, 0), ("value", 4000, 0)):
                _length(out, node, key, most, least)
            value = node.get("value")
            if value and len(value) > (node.get("max_length") or 4000):
                out.append(f"field {ident}: value longer than max_length")
            if value and len(value) < (node.get("min_length") or 0):
                out.append(f"field {ident}: value shorter than min_length")
        elif kind == 9:
            if not 1 <= len(node.get("components") or []) <= 3:
                out.append("section without 1 to 3 texts")
            if not node.get("accessory"):
                out.append("section without accessory")
        elif kind == 10 and not str(node.get("content") or "").strip():
            out.append("empty text")
        elif kind == 12 and not 1 <= len(node.get("items") or []) <= 10:
            out.append("gallery without 1 to 10 pictures")
        elif kind == 17 and not node.get("components"):
            out.append("empty container")
        elif kind == 18:
            _length(out, node, "label", 45, 1)
            _length(out, node, "description", 100)
        elif kind == 21:
            options = node.get("options") or []
            if not 2 <= len(options) <= 10:
                out.append(f"radio group {ident}: {len(options)} options (2 to 10)")
            _options(out, options, ident, 1)
        elif kind == 22:
            options = node.get("options") or []
            if not 1 <= len(options) <= 10:
                out.append(f"checkbox group {ident}: {len(options)} options (1 to 10)")
            _options(out, options, ident, 10)
        elif kind == 24 and not 1 <= len(node.get("items") or []) <= 10:
            out.append("collapsible without 1 to 10 items")
    return out


def _options(out: List[str], options: List[Dict], ident: Any, most: int) -> None:
    values = [o.get("value") for o in options]
    if len(set(values)) != len(values):
        out.append(f"{ident}: two options with the same value")
    if sum(bool(o.get("default")) for o in options) > most:
        out.append(f"{ident}: more options already chosen than allowed")
    for option in options:
        for key, least in (("label", 1), ("value", 1), ("description", 0)):
            _length(out, {**option, "type": f"option of {ident}"}, key, 100, least)


def message_problems(data: Dict[str, Any], *, before: Dict[str, Any] | None = None) -> List[str]:
    """``before``: the message being edited; a part that is not sent is kept."""
    out: List[str] = []
    flags = (data.get("flags") or 0) | ((before or {}).get("flags") or 0) & V2
    content, embeds = data.get("content"), data.get("embeds")
    components = data.get("components") or []
    if flags & V2:
        if content or embeds or data.get("poll") or data.get("sticker_ids"):
            out.append("content or embeds in a Components V2 message")
        if not components and before is None:
            out.append("empty message")
    else:
        if any(n["type"] in _V2_ONLY for n in walk(components)):
            out.append("Components V2 without their flag")
        if before is None and not (content or embeds or components or data.get("attachments")
                                   or data.get("files") or data.get("poll") or data.get("sticker_ids")
                                   or data.get("message_reference", {}).get("type") == 1):
            out.append("empty message")
        if len(components) > 5:
            out.append(f"{len(components)} rows (5 at most)")
    if content and len(content) > 2000:
        out.append(f"content of {len(content)} characters (2000 at most)")
    out += _embed_problems(embeds or [])
    return out + component_problems(components)


def _embed_problems(embeds: List[Dict]) -> List[str]:
    out: List[str] = []
    if len(embeds) > 10:
        out.append(f"{len(embeds)} embeds (10 at most)")
    total = 0
    for embed in embeds:
        fields = embed.get("fields") or []
        texts = [("title", embed.get("title"), 256), ("description", embed.get("description"), 4096),
                 ("footer", (embed.get("footer") or {}).get("text"), 2048),
                 ("author", (embed.get("author") or {}).get("name"), 256)]
        for field in fields:
            texts += [("field name", field.get("name"), 256), ("field value", field.get("value"), 1024)]
            if not field.get("name") or not field.get("value"):
                out.append("embed field without name or value")
        for name, value, most in texts:
            total += len(value or "")
            if len(value or "") > most:
                out.append(f"embed {name} of {len(value)} characters ({most} at most)")
        if len(fields) > 25:
            out.append(f"embed with {len(fields)} fields (25 at most)")
    if total > 6000:
        out.append(f"embeds of {total} characters (6000 at most)")
    return out


def modal_problems(data: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    _length(out, {**data, "type": "modal"}, "title", 45, 1)
    _length(out, {**data, "type": "modal"}, "custom_id", 100, 1)
    components = data.get("components") or []
    if not 1 <= len(components) <= 5:
        out.append(f"form with {len(components)} parts (1 to 5)")
    for component in components:
        if component["type"] not in (1, 10, 18):
            out.append(f"component {component['type']} at the top of a form")
    return out + component_problems(components, modal=True)


def texts(data: Dict[str, Any]) -> List[str]:
    """Everything people read in a payload."""
    found = [data.get("content"), data.get("title")]
    for embed in data.get("embeds") or []:
        found += [embed.get("title"), embed.get("description")]
        for field in embed.get("fields") or []:
            found += [field.get("name"), field.get("value")]
    for node in walk(data.get("components") or []):
        found += [node.get(k) for k in ("content", "label", "description", "placeholder")]
        found += [o.get(k) for o in node.get("options") or [] for k in ("label", "description")]
    return [str(text) for text in found if text]


def text_problems(data: Dict[str, Any], *, typed: str = "") -> List[str]:
    """Leftovers on screen. ``typed``: what people wrote, which may say anything."""
    out = []
    # In a form or a private screen, "{user}" is explained to whoever writes a message.
    explained = "custom_id" in data or (data.get("flags") or 0) & 64
    for text in texts(data):
        for pattern in (_LEFTOVER, _PLACEHOLDER):
            match = pattern.search(text)
            if match and match.group() == "None" and _stands_alone(text, match.start()):
                continue  # the English word: an option, "nothing chosen"
            if match and explained and match.group() in _WORDS:
                continue
            # In code, or typed by someone: shown on purpose.
            if match and match.group() not in typed and not _in_code(text, match.start()):
                out.append(f"text left on screen: {match.group()!r} in {text[:80]!r}")
    return out


def _stands_alone(text: str, index: int) -> bool:
    line = text[text.rfind("\n", 0, index) + 1:].partition("\n")[0]
    return re.sub(r"[*_#>\s-]", "", line).startswith("None")


def _in_code(text: str, index: int) -> bool:
    return text.count("`", 0, index) % 2 == 1
