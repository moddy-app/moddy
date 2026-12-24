"""The protections Moddy sets up in Discord's own AutoMod (pure).

A *protection* is one thing an admin switches on in ``/config``; each one maps
to at most one Discord AutoMod rule. :func:`build_spec` describes that rule as
plain data; ``services/discord_automod_service.py`` turns it into API calls.

Discord's limits (rules per trigger type, keyword and regex lengths) are
declared here so that a config is refused before Discord has to refuse it.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Mapping, Optional, Sequence

from core.nativeautomod import antiraid, filters

# --------------------------------------------------------------------------- #
# Protections
# --------------------------------------------------------------------------- #

WORDS = "words"
INVITES = "invites"
LINKS = "links"
SCAMS = "scams"
MENTIONS = "mentions"
SPAM = "spam"
PRESETS = "presets"
PROFILES = "profiles"

#: Display order.
PROTECTIONS = (WORDS, INVITES, LINKS, SCAMS, MENTIONS, SPAM, PRESETS, PROFILES)

#: Discord trigger type of each protection.
TRIGGERS: Dict[str, str] = {
    WORDS: "keyword", INVITES: "keyword", LINKS: "keyword", SCAMS: "keyword",
    MENTIONS: "mention_spam", SPAM: "spam", PRESETS: "keyword_preset",
    PROFILES: "member_profile",
}

#: Rules a server may hold per trigger type, Moddy's and everyone else's.
TRIGGER_LIMITS: Dict[str, int] = {
    "keyword": 6, "mention_spam": 1, "spam": 1, "keyword_preset": 1,
    "member_profile": 1,
}

#: A blocked message can carry an explanation; a blocked profile cannot.
MESSAGE_PROTECTIONS = (WORDS, INVITES, LINKS, SCAMS, MENTIONS, SPAM, PRESETS)

PRESET_CATEGORIES = ("profanity", "sexual_content", "slurs")

TIMEOUT_MAX_SECONDS = 28 * 86400

MAX_WORDS = 1000
MAX_PROFILE_WORDS = 1000
MAX_WORD_LENGTH = 58          # Discord: 60, minus the two ``*`` of partial mode
MAX_ALLOWED = 100
MAX_ALLOWED_LENGTH = 58
MAX_DOMAINS = 25              # each takes four allow-list entries
MAX_MENTION_LIMIT = 50
DEFAULT_MENTION_LIMIT = 5
MAX_MESSAGE_LENGTH = 150
MAX_EXEMPT_ROLES = filters.MAX_EXEMPT_ROLES
MAX_EXEMPT_CHANNELS = filters.MAX_EXEMPT_CHANNELS
MAX_REGEX_PATTERNS = 10
MAX_REGEX_LENGTH = 260

# --------------------------------------------------------------------------- #
# Escalation
# --------------------------------------------------------------------------- #

ESCALATION_ACTIONS = ("warn", "mute", "kick", "ban")
WINDOW_CHOICES = (10, 60, 360, 1440, 10080)     # minutes
DEFAULT_WINDOW = 60
MAX_STEPS = 5
MAX_STEP_COUNT = 50
#: Actions whose duration is meaningful (ban: none = permanent).
TIMED_ACTIONS = ("mute", "ban")

# --------------------------------------------------------------------------- #
# Fixed lists
# --------------------------------------------------------------------------- #

#: Known IP grabbers and look-alike Discord / Steam domains.
SCAM_DOMAINS = (
    "grabify.link", "iplogger.org", "iplogger.com", "iplogger.ru", "iplogger.co",
    "2no.co", "yip.su", "blasze.com", "blasze.tk", "spottyclub.ru", "ps3cfw.com",
    "stopdiddyparty.com", "leancoding.co", "ipgrabber.ru", "ezstat.ru",
    "dlscord.com", "discorcl.com", "discrod.com", "discord-nitro.com",
    "discordgift.site", "discord-gift.site", "discord-nitro.site", "discordnitro.gift",
    "steamcommunity.ru", "steamcommunlty.com", "steancommunity.com",
    "steamcomminuty.com",
)

INVITE_REGEX = r"(?i)(?:discord(?:app)?\.com/invite|discord\.gg)/[a-z0-9-]+"
LINK_REGEX = r"(?i)https?://[^\s<>]+"

#: Letters and the characters commonly written instead of them.
_LOOKALIKES = {
    "a": "a4@àâä", "c": "cç", "e": "e3éèêë", "i": "i1!îï", "o": "o0ôö",
    "s": "s5$", "t": "t7+", "u": "uùûü",
}


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

def default_protection(pid: str) -> Dict[str, Any]:
    base: Dict[str, Any] = {"enabled": False}
    if pid in MESSAGE_PROTECTIONS:
        base["message"] = ""
    if pid == WORDS:
        base.update(words=[], allowed=[], partial=False, anti_bypass=False)
    elif pid in (INVITES, LINKS):
        base.update(allowed=[])
    elif pid == MENTIONS:
        base.update(limit=DEFAULT_MENTION_LIMIT, raid_protection=True)
    elif pid == PRESETS:
        base.update(categories=list(PRESET_CATEGORIES), allowed=[])
    elif pid == PROFILES:
        base.update(words=[], allowed=[])
    base.update(filters.normalize_sanction({}))
    return base


def default_config() -> Dict[str, Any]:
    return {
        "alert_channel_id": None,
        "exempt_role_ids": [],
        "exempt_channel_ids": [],
        "protections": {pid: default_protection(pid) for pid in PROTECTIONS},
        "escalation": {"window_minutes": DEFAULT_WINDOW, "steps": []},
        "antiraid": antiraid.default_config(),
        "filters": filters.normalize(None),
    }


def clean_entries(raw: Any, *, cap: int, length: int) -> List[str]:
    """Trimmed, lower-cased, deduplicated words. Accepts a pasted block."""
    if isinstance(raw, str):
        raw = re.split(r"[\n,;]+", raw)
    if not isinstance(raw, list):
        return []
    entries: List[str] = []
    seen = set()
    for item in raw:
        text = " ".join(str(item).split()).strip("*").strip().lower()[:length]
        if text and text not in seen:
            seen.add(text)
            entries.append(text)
    return entries[:cap]


def clean_domains(raw: Any) -> List[str]:
    """``https://www.YouTube.com/watch`` -> ``youtube.com``."""
    domains: List[str] = []
    for entry in clean_entries(raw, cap=MAX_DOMAINS * 4, length=200):
        host = re.sub(r"^[a-z]+://", "", entry).split("/")[0].split("?")[0]
        host = host[4:] if host.startswith("www.") else host
        if "." in host and len(host) <= 40 and host not in domains:
            domains.append(host)
    return domains[:MAX_DOMAINS]


def clean_invites(raw: Any) -> List[str]:
    """An invite link or a bare code -> the code."""
    codes: List[str] = []
    for entry in clean_entries(raw, cap=MAX_ALLOWED, length=200):
        code = entry.rstrip("/").split("/")[-1]
        if re.fullmatch(r"[a-z0-9-]{2,32}", code) and code not in codes:
            codes.append(code)
    # Two allow-list entries per code (see build_spec).
    return codes[:MAX_ALLOWED // 2]


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(number, low), high)


def _ids(raw: Any, cap: int) -> List[int]:
    if not isinstance(raw, list):
        return []
    ids: List[int] = []
    for value in raw:
        if str(value).isdigit() and int(value) not in ids:
            ids.append(int(value))
    return ids[:cap]


def normalize_protection(pid: str, raw: Any) -> Dict[str, Any]:
    raw = raw if isinstance(raw, Mapping) else {}
    out = default_protection(pid)
    out["enabled"] = raw.get("enabled") is True
    # Configs saved before rules had an action: a Discord timeout is a mute.
    legacy = _int(raw.get("timeout_seconds"), 0, 0, TIMEOUT_MAX_SECONDS)
    sanction = raw if "action" in raw or not legacy else {
        **raw, "action": filters.MUTE, "duration_seconds": legacy}
    out.update(filters.normalize_sanction(sanction))
    if "message" in out:
        out["message"] = str(raw.get("message") or "").strip()[:MAX_MESSAGE_LENGTH]
    if pid == WORDS:
        out["words"] = clean_entries(raw.get("words"), cap=MAX_WORDS, length=MAX_WORD_LENGTH)
        out["allowed"] = clean_entries(raw.get("allowed"), cap=MAX_ALLOWED, length=MAX_ALLOWED_LENGTH)
        out["partial"] = raw.get("partial") is True
        out["anti_bypass"] = raw.get("anti_bypass") is True
    elif pid == INVITES:
        out["allowed"] = clean_invites(raw.get("allowed"))
    elif pid == LINKS:
        out["allowed"] = clean_domains(raw.get("allowed"))
    elif pid == MENTIONS:
        out["limit"] = _int(raw.get("limit"), DEFAULT_MENTION_LIMIT, 1, MAX_MENTION_LIMIT)
        out["raid_protection"] = raw.get("raid_protection", True) is True
    elif pid == PRESETS:
        chosen = raw.get("categories", list(PRESET_CATEGORIES))
        chosen = chosen if isinstance(chosen, list) else []
        out["categories"] = [c for c in PRESET_CATEGORIES if c in chosen]
        out["allowed"] = clean_entries(raw.get("allowed"), cap=MAX_ALLOWED, length=MAX_ALLOWED_LENGTH)
    elif pid == PROFILES:
        out["words"] = clean_entries(raw.get("words"), cap=MAX_PROFILE_WORDS, length=MAX_WORD_LENGTH)
        out["allowed"] = clean_entries(raw.get("allowed"), cap=MAX_ALLOWED, length=MAX_ALLOWED_LENGTH)
    return out


def normalize_steps(raw: Any) -> List[Dict[str, Any]]:
    """Valid steps, one per block count (the last one written wins), sorted."""
    by_count: Dict[int, Dict[str, Any]] = {}
    for step in raw if isinstance(raw, list) else []:
        if not isinstance(step, Mapping) or step.get("action") not in ESCALATION_ACTIONS:
            continue
        count = _int(step.get("count"), 0, 0, MAX_STEP_COUNT)
        if not count:
            continue
        action = step["action"]
        duration = 0
        if action in TIMED_ACTIONS:
            duration = _int(step.get("duration_seconds"), 0, 0, 365 * 86400)
        if action == "mute":
            duration = min(duration or 3600, TIMEOUT_MAX_SECONDS)
        by_count[count] = {
            "id": str(step.get("id") or f"at{count}")[:64],
            "count": count, "action": action, "duration_seconds": duration,
        }
    return [by_count[c] for c in sorted(by_count)][:MAX_STEPS]


def normalize_config(raw: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    raw = raw or {}
    protections = raw.get("protections") if isinstance(raw.get("protections"), Mapping) else {}
    escalation = raw.get("escalation") if isinstance(raw.get("escalation"), Mapping) else {}
    channel = raw.get("alert_channel_id")
    window = _int(escalation.get("window_minutes"), DEFAULT_WINDOW, 1, WINDOW_CHOICES[-1])
    return {
        "alert_channel_id": int(channel) if str(channel or "").isdigit() else None,
        "exempt_role_ids": _ids(raw.get("exempt_role_ids"), MAX_EXEMPT_ROLES),
        "exempt_channel_ids": _ids(raw.get("exempt_channel_ids"), MAX_EXEMPT_CHANNELS),
        "protections": {
            pid: normalize_protection(pid, protections.get(pid)) for pid in PROTECTIONS},
        "escalation": {
            "window_minutes": window,
            "steps": normalize_steps(escalation.get("steps")),
        },
        "antiraid": antiraid.normalize(raw.get("antiraid")),
        "filters": filters.normalize(raw.get("filters")),
    }


def merged_ids(config: Mapping[str, Any], rule: Mapping[str, Any], key: str) -> List[int]:
    """The module's exemptions plus the rule's own, without repeats."""
    ids = list(config.get(key) or [])
    return ids + [i for i in rule.get(key) or [] if i not in ids]


def is_empty(pid: str, protection: Mapping[str, Any]) -> bool:
    """Switched on but with nothing to match: no rule can be created."""
    if pid in (WORDS, PROFILES):
        return not protection.get("words")
    if pid == PRESETS:
        return not protection.get("categories")
    return False


# --------------------------------------------------------------------------- #
# Anti-bypass
# --------------------------------------------------------------------------- #

def bypass_pattern(word: str) -> str:
    """``merde`` -> a pattern that also reads ``m3rd€`` or ``m-e-r-d-e``.

    Empty when the word is too short to be matched safely.
    """
    plain = unicodedata.normalize("NFD", word.lower())
    letters = [c for c in plain if c.isalnum()]
    if len(letters) < 3:
        return ""
    parts = []
    for char in letters:
        choices = _LOOKALIKES.get(char)
        parts.append(f"[{re.escape(choices)}]+" if choices else f"{re.escape(char)}+")
    return r"[\W_]*".join(parts)


def bypass_patterns(words: Sequence[str], *, partial: bool) -> List[str]:
    """Pack as many words as fit into Discord's ten regex patterns.

    Words that do not fit stay matched exactly by the keyword filter.
    """
    head, tail = ("(?i)(?:", ")") if partial else (r"(?i)\b(?:", r")\b")
    room = MAX_REGEX_LENGTH - len(head) - len(tail)
    groups: List[List[str]] = []
    used = 0
    for word in words:
        pattern = bypass_pattern(word)
        if not pattern or len(pattern) > room:
            continue
        if groups and used + 1 + len(pattern) <= room:
            groups[-1].append(pattern)
            used += 1 + len(pattern)
        elif len(groups) < MAX_REGEX_PATTERNS:
            groups.append([pattern])
            used = len(pattern)
    return [f"{head}{'|'.join(group)}{tail}" for group in groups]


# --------------------------------------------------------------------------- #
# Rule specification
# --------------------------------------------------------------------------- #

def build_spec(pid: str, config: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """The Discord rule ``pid`` should be under this (normalised) config, or
    None when it should not exist. Name and default block message are words:
    the caller adds them in the server's language.
    """
    protection = config["protections"][pid]
    if not protection["enabled"] or is_empty(pid, protection):
        return None
    trigger = TRIGGERS[pid]
    spec: Dict[str, Any] = {
        "trigger": trigger,
        "keyword_filter": [], "regex_patterns": [], "allow_list": [], "presets": [],
        "mention_limit": None, "raid_protection": None,
        "message": protection.get("message") or "",
        "alert_channel_id": config.get("alert_channel_id"),
        "exempt_role_ids": merged_ids(config, protection, "exempt_role_ids")[:MAX_EXEMPT_ROLES],
        "exempt_channel_ids": merged_ids(
            config, protection, "exempt_channel_ids")[:MAX_EXEMPT_CHANNELS],
    }
    if pid == WORDS:
        words = protection["words"]
        partial = protection["partial"]
        spec["keyword_filter"] = [f"*{w}*" if partial else w for w in words]
        spec["allow_list"] = list(protection["allowed"])
        if protection["anti_bypass"]:
            spec["regex_patterns"] = bypass_patterns(words, partial=partial)
    elif pid == INVITES:
        spec["regex_patterns"] = [INVITE_REGEX]
        spec["allow_list"] = [
            entry for code in protection["allowed"]
            for entry in (f"*discord.gg/{code}", f"*.com/invite/{code}")]
    elif pid == LINKS:
        spec["regex_patterns"] = [LINK_REGEX]
        spec["allow_list"] = [
            entry for domain in protection["allowed"]
            for entry in (f"https://{domain}", f"https://{domain}/*",
                          f"https://www.{domain}", f"https://www.{domain}/*")]
    elif pid == SCAMS:
        spec["keyword_filter"] = [f"*{domain}*" for domain in SCAM_DOMAINS]
    elif pid == MENTIONS:
        spec["mention_limit"] = protection["limit"]
        spec["raid_protection"] = protection["raid_protection"]
    elif pid == PRESETS:
        spec["presets"] = list(protection["categories"])
        spec["allow_list"] = list(protection["allowed"])
    elif pid == PROFILES:
        spec["keyword_filter"] = [f"*{w}*" for w in protection["words"]]
        spec["allow_list"] = list(protection["allowed"])
    return spec


# --------------------------------------------------------------------------- #
# Escalation decision
# --------------------------------------------------------------------------- #

def step_for(steps: Sequence[Mapping[str, Any]], count: int) -> Optional[Mapping[str, Any]]:
    """The step reached by exactly this many blocks."""
    return next((s for s in steps if s["count"] == count), None)
