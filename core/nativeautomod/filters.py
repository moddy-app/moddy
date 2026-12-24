"""
The rules Moddy applies itself in the Discord AutoMod module — pure (no Discord,
no database).

Discord's AutoMod cannot count messages over time, read attachments or measure a
share of capitals, and a server only has six keyword rules. These rules read the
message instead; ``services/discord_automod_filters.py`` removes it.

This file also holds what every rule of the module shares, Discord's or Moddy's:
its **action** and its own **exemptions**.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

# --------------------------------------------------------------------------- #
# Actions and exemptions (shared by every rule)
# --------------------------------------------------------------------------- #

DELETE = "delete"          # the message is removed / blocked, nothing else
WARN = "warn"
MUTE = "mute"
KICK = "kick"
BAN = "ban"
#: Weakest first.
ACTIONS = (DELETE, WARN, MUTE, KICK, BAN)
TIMED_ACTIONS = (MUTE, BAN)

DEFAULT_MUTE_SECONDS = 3600
MAX_MUTE_SECONDS = 28 * 86400
MAX_BAN_SECONDS = 365 * 86400
#: Offered by /config (a value set elsewhere stays selectable). Ban: 0 = permanent.
MUTE_CHOICES = (60, 300, 600, 3600, 86400, 604800)
BAN_CHOICES = (0, 86400, 604800, 30 * 86400)

MAX_EXEMPT_ROLES = 20
MAX_EXEMPT_CHANNELS = 50


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _ids(raw: Any, cap: int) -> List[int]:
    if not isinstance(raw, list):
        return []
    ids: List[int] = []
    for value in raw:
        if str(value).isdigit() and int(value) not in ids:
            ids.append(int(value))
    return ids[:cap]


def normalize_sanction(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """``action``, ``duration_seconds`` and the rule's own exemptions."""
    action = raw.get("action") if raw.get("action") in ACTIONS else DELETE
    duration = 0
    if action == MUTE:
        duration = _int(raw.get("duration_seconds"), 0, 0, MAX_MUTE_SECONDS) \
            or DEFAULT_MUTE_SECONDS
    elif action == BAN:
        duration = _int(raw.get("duration_seconds"), 0, 0, MAX_BAN_SECONDS)
    return {
        "action": action,
        "duration_seconds": duration,
        "exempt_role_ids": _ids(raw.get("exempt_role_ids"), MAX_EXEMPT_ROLES),
        "exempt_channel_ids": _ids(raw.get("exempt_channel_ids"), MAX_EXEMPT_CHANNELS),
    }


def severity(action: str, duration_seconds: int = 0) -> Tuple[int, float]:
    """Orders two sanctions; a ban without a duration is the longest."""
    length = float("inf") if action == BAN and not duration_seconds else float(duration_seconds or 0)
    return ACTIONS.index(action), length


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #

FLOOD = "flood"
DUPLICATE = "duplicate"
CAPS = "caps"
EMOJIS = "emojis"
REPEATED = "repeated"
TOKENS = "tokens"
FILES = "files"

#: Display order.
FILTERS = (FLOOD, DUPLICATE, CAPS, EMOJIS, REPEATED, TOKENS, FILES)
#: Rules that read a message on its own: also applied to an edited message.
CONTENT_FILTERS = (CAPS, EMOJIS, REPEATED, TOKENS)

#: rule -> {threshold: (default, lowest, highest)}
THRESHOLDS: Dict[str, Dict[str, Tuple[int, int, int]]] = {
    FLOOD: {"messages": (6, 3, 30), "seconds": (5, 2, 60)},
    DUPLICATE: {"messages": (3, 2, 20), "seconds": (30, 5, 600)},
    CAPS: {"percent": (70, 50, 100), "min_length": (10, 5, 500)},
    EMOJIS: {"max": (10, 1, 100)},
    REPEATED: {"max": (10, 3, 100)},
    TOKENS: {},
    FILES: {},
}

#: Longest history any rule can ask for, in seconds.
MAX_WINDOW = THRESHOLDS[DUPLICATE]["seconds"][2]

DANGEROUS_EXTENSIONS = (
    ".exe", ".scr", ".bat", ".cmd", ".vbs", ".jar", ".msi", ".com", ".pif", ".ps1",
)


def default_filter(rule: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {"enabled": False}
    out.update({name: bounds[0] for name, bounds in THRESHOLDS[rule].items()})
    out.update(normalize_sanction({}))
    return out


def normalize(raw: Any) -> Dict[str, Dict[str, Any]]:
    """Every rule, complete and bounded, from whatever is stored."""
    raw = raw if isinstance(raw, Mapping) else {}
    out: Dict[str, Dict[str, Any]] = {}
    for rule in FILTERS:
        stored = raw.get(rule)
        stored = stored if isinstance(stored, Mapping) else {}
        entry: Dict[str, Any] = {"enabled": stored.get("enabled") is True}
        for name, (default, low, high) in THRESHOLDS[rule].items():
            entry[name] = _int(stored.get(name), default, low, high)
        entry.update(normalize_sanction(stored))
        out[rule] = entry
    return out


def any_enabled(config: Mapping[str, Any]) -> bool:
    return any(config[rule]["enabled"] for rule in FILTERS)


# --------------------------------------------------------------------------- #
# Detection
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Sent:
    """A message already seen from the same member, newest last."""
    at: float                   # seconds, any monotonic clock
    message_id: int
    channel_id: int
    text: str                   # normalised, "" when the message had none


@dataclass
class Hit:
    rule: str
    #: (channel_id, message_id) to remove, the triggering message included.
    messages: List[Tuple[int, int]] = field(default_factory=list)


_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
_URL = re.compile(r"https?://\S+")
_MARKUP = re.compile(r"<(?:a?:\w+:\d+|[@#][!&]?\d+|t:-?\d+(?::\w)?|/[\w -]+:\d+)>")
_CUSTOM_EMOJI = re.compile(r"<a?:\w+:\d+>")
_PICTOGRAPH = (
    "[\U0001F300-\U0001F3FA\U0001F400-\U0001FAFF\u2600-\u27BF\u2B1B\u2B1C\u2B50\u2B55]"
)
_MODIFIERS = "\uFE0F?[\U0001F3FB-\U0001F3FF]?"
_UNICODE_EMOJI = re.compile(
    "[\U0001F1E6-\U0001F1FF]{2}"                        # flags
    "|[0-9#*]\uFE0F?\u20E3"                             # keycaps
    f"|{_PICTOGRAPH}{_MODIFIERS}(?:\u200D{_PICTOGRAPH}{_MODIFIERS})*"
)
_TOKEN = re.compile(r"\b(mfa\.[\w-]{60,}|[\w-]{20,30}\.[\w-]{6,10}\.[\w-]{20,50})\b")


def fingerprint(text: str) -> str:
    """What makes two messages "the same one"."""
    return " ".join((text or "").casefold().split())


def _prose(text: str) -> str:
    """The text somebody typed: no code, links or mentions."""
    return _MARKUP.sub(" ", _URL.sub(" ", _CODE.sub(" ", text or "")))


def caps_percent(text: str, min_length: int) -> int:
    """Share of capitals among the cased letters; 0 under ``min_length`` letters."""
    letters = [c for c in _prose(text) if c.isupper() or c.islower()]
    if len(letters) < min_length:
        return 0
    return round(100 * sum(c.isupper() for c in letters) / len(letters))


def count_emojis(text: str) -> int:
    text = _CODE.sub(" ", text or "")
    return len(_CUSTOM_EMOJI.findall(text)) + len(_UNICODE_EMOJI.findall(_CUSTOM_EMOJI.sub(" ", text)))


def has_repeated(text: str, limit: int) -> bool:
    """One character more than ``limit`` times in a row."""
    return re.search(rf"(\S)\1{{{limit},}}", _prose(text).casefold()) is not None


def has_token(text: str) -> bool:
    """A Discord token: three parts, the first one an account id in base64."""
    for match in _TOKEN.findall(text or ""):
        if match.startswith("mfa."):
            return True
        head = match.split(".", 1)[0]
        try:
            decoded = base64.urlsafe_b64decode(head + "=" * (-len(head) % 4))
        except (binascii.Error, ValueError):
            continue
        if decoded.isdigit() and len(decoded) >= 15:
            return True
    return False


def dangerous_file(names: Sequence[str]) -> Optional[str]:
    return next((n for n in names if n.lower().endswith(DANGEROUS_EXTENSIONS)), None)


def evaluate(config: Mapping[str, Any], *, text: str, filenames: Sequence[str],
             history: Sequence[Sent], current: Sent,
             rules: Sequence[str] = FILTERS) -> List[Hit]:
    """The enabled ``rules`` this message trips. ``history`` includes ``current``."""
    hits: List[Hit] = []
    alone = [(current.channel_id, current.message_id)]
    for rule in rules:
        spec = config[rule]
        if not spec["enabled"]:
            continue
        if rule in (FLOOD, DUPLICATE):
            recent = [s for s in history if 0 <= current.at - s.at <= spec["seconds"]]
            if rule == DUPLICATE:
                recent = [s for s in recent if current.text and s.text == current.text]
            if len(recent) >= spec["messages"]:
                hits.append(Hit(rule, [(s.channel_id, s.message_id) for s in recent]))
        elif rule == CAPS:
            if caps_percent(text, spec["min_length"]) >= spec["percent"]:
                hits.append(Hit(rule, alone))
        elif rule == EMOJIS:
            if count_emojis(text) > spec["max"]:
                hits.append(Hit(rule, alone))
        elif rule == REPEATED:
            if has_repeated(text, spec["max"]):
                hits.append(Hit(rule, alone))
        elif rule == TOKENS:
            if has_token(text):
                hits.append(Hit(rule, alone))
        elif rule == FILES:
            if dangerous_file(filenames):
                hits.append(Hit(rule, alone))
    return hits


def strongest(hits: Sequence[Hit], config: Mapping[str, Any]) -> Optional[Hit]:
    """One message, one sanction: the hit whose rule asks for the most. The
    other hits' messages are removed with it."""
    if not hits:
        return None
    best = max(hits, key=lambda h: severity(config[h.rule]["action"],
                                            config[h.rule]["duration_seconds"]))
    messages: List[Tuple[int, int]] = []
    for hit in hits:
        messages += [m for m in hit.messages if m not in messages]
    return Hit(best.rule, messages)
