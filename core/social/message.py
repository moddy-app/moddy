"""Variables of a social notification message: which ones exist, and how a
template is filled. The dashboard preview mirrors :func:`fill_template`
(`app/src/lib/social-message.ts`): change both together."""

import re
from typing import Dict, List

MAX_MESSAGE_LENGTH = 1500

#: Longest ``{description}``: YouTube allows 5000 characters, which would bury the
#: rest of the message.
MAX_DESCRIPTION_LENGTH = 500

#: Below this, what is left of a description is not worth showing.
_MIN_DESCRIPTION_LENGTH = 20

#: Variables offered to the user, per platform, in display order.
#: >>> KEEP IN SYNC WITH THE BACKEND (app/routers/social_notifications.py) <<<
PLATFORM_VARIABLES: Dict[str, List[str]] = {
    "youtube": ["author", "title", "description", "url", "type", "duration", "thumbnail",
                "author_url", "platform", "timestamp"],
    "twitch": ["author", "title", "game", "viewers", "url", "thumbnail",
               "author_url", "platform", "timestamp"],
    "bluesky": ["author", "description", "url", "author_url", "platform", "timestamp"],
    "rss": ["title", "description", "url", "image", "author_url", "platform", "timestamp"],
    "instagram": ["author", "url", "author_url", "platform", "timestamp"],
}

#: Every variable that is replaced. One the platform does not provide is empty.
VARIABLES = (
    "author", "title", "description", "url", "link", "type", "duration", "game", "viewers",
    "thumbnail", "image", "author_url", "platform", "timestamp",
)

#: Without a value, the whole line goes, label included ("Game: {game}").
_DETAILS = {"description", "duration", "game", "viewers", "thumbnail", "image", "author_url"}

_VARIABLE_RE = re.compile(r"\{(" + "|".join(VARIABLES) + r")\}")
_LINE_PREFIX_RE = re.compile(r"^(?:>\s|-#\s)")


def format_duration(seconds) -> str:
    """``754`` -> ``12:34``, ``3723`` -> ``1:02:03``."""
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return ""
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def truncate_words(text: str, limit: int) -> str:
    """Cut ``text`` at a space or a line break, never inside a word."""
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    if not text[limit - 1].isspace():
        shorter = re.sub(r"\S+\Z", "", cut)
        cut = shorter if shorter.strip() else cut  # one endless word: cut it anyway
    return cut.rstrip(" \t\r\n,;:.-\\") + "…"


def _keep_line(line: str, values: Dict[str, str]) -> bool:
    names = _VARIABLE_RE.findall(line)
    if not names or any(values.get(name) for name in names):
        return True
    if any(name in _DETAILS for name in names):
        return False
    # Only punctuation or markdown left around the empty variable.
    return bool(re.search(r"\w", _VARIABLE_RE.sub("", line)))


def fill_template(template: str, values: Dict[str, str]) -> str:
    """Replace the ``{variables}`` of ``template``.

    A value is never searched for variables itself: a video titled ``{url}`` stays
    so. The description takes the room left under :data:`MAX_MESSAGE_LENGTH`.
    """
    lines = [line for line in template.split("\n") if _keep_line(line, values)]
    description = values.get("description") or ""
    uses = sum(line.count("{description}") for line in lines)
    if description and uses:
        others = {**values, "description": ""}
        room = MAX_MESSAGE_LENGTH - len(_replace("\n".join(lines), others))
        limit = min(MAX_DESCRIPTION_LENGTH, room // uses)
        description = truncate_words(description, limit) if limit >= _MIN_DESCRIPTION_LENGTH else ""
        values = {**values, "description": description}
        lines = [line for line in lines if _keep_line(line, values)]

    filled = []
    for line in lines:
        text = _replace(line, values)
        # "> {description}": every line of the description belongs to the quote.
        prefix = _LINE_PREFIX_RE.match(line)
        if prefix and "\n" in text:
            text = text.replace("\n", "\n" + prefix.group(0))
        filled.append(text)
    return "\n".join(filled).strip()


def _replace(text: str, values: Dict[str, str]) -> str:
    return _VARIABLE_RE.sub(lambda match: values.get(match.group(1)) or "", text)
