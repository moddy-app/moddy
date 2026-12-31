"""Variables of a social notification message: which ones exist, and how a
template is filled. The dashboard preview mirrors :func:`fill_template`
(`app/src/lib/social-message.ts`): change both together."""

import re
from typing import Dict, List, Optional

MAX_MESSAGE_LENGTH = 1500

#: Longest ``{description}``, chosen per subscription. By default 500: YouTube allows
#: 5000 characters, which would bury the rest of the message. Under the minimum, what
#: is left is not worth showing.
#: >>> KEEP IN SYNC WITH THE BACKEND (app/modules/specs/social_notifications.py) <<<
MIN_DESCRIPTION_LENGTH = 20
DEFAULT_DESCRIPTION_LENGTH = 500
MAX_DESCRIPTION_LENGTH = MAX_MESSAGE_LENGTH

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


def normalize_description_length(value: Optional[int]) -> int:
    """The stored length (``None`` = the default). Raises ``ValueError`` out of bounds."""
    if value is None:
        return DEFAULT_DESCRIPTION_LENGTH
    if isinstance(value, bool) or not isinstance(value, int) \
            or not MIN_DESCRIPTION_LENGTH <= value <= MAX_DESCRIPTION_LENGTH:
        raise ValueError(f"invalid description length: {value!r}")
    return value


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


def fill_template(template: str, values: Dict[str, str],
                  description_length: int = DEFAULT_DESCRIPTION_LENGTH) -> str:
    """Replace the ``{variables}`` of ``template``.

    A value is never searched for variables itself: a video titled ``{url}`` stays
    so. The description has at most ``description_length`` characters, less when the
    message would go over :data:`MAX_MESSAGE_LENGTH`.
    """
    lines = [line for line in template.split("\n") if _keep_line(line, values)]
    description = values.get("description") or ""
    uses = sum(line.count("{description}") for line in lines)
    if description and uses:
        others = {**values, "description": ""}
        room = MAX_MESSAGE_LENGTH - len(_replace("\n".join(lines), others))
        limit = min(description_length, room // uses)
        description = truncate_words(description, limit) if limit >= MIN_DESCRIPTION_LENGTH else ""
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
