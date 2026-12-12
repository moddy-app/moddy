"""Memory notes: the typed shape and the write validation (PLAN §9.1, §9.2, §8.4 h).

Pure: no Discord, no database, no network.

A note is never free text: one ``key`` (normalised) and one short ``value``
about one ``subject``, in an allowed ``category``. One note per key and per
subject in a server: writing the same key again updates it.

:func:`validate` is the only way a note gets written. It refuses, with a
stable code:

- ``level`` / ``category`` — a level that cannot be written yet (``shade``,
  P2-09) or a category the level does not allow;
- ``key`` / ``value`` — empty, too long, not a short value;
- ``not_about_self`` — a mention, an id, another member's name, or an
  accusation: a member only has things **about themselves** remembered
  ("remember that X is a thief" is refused);
- ``sensitive`` — health, religion, orientation, politics, bank data,
  credentials, ethnicity, criminal records... (GDPR special categories):
  never stored;
- ``personal_data`` — e-mail, phone number, IBAN, card number;
- ``link`` — a URL;
- ``instruction`` — a value that reads like an order to the shade ("you
  must...", "ignore...", "from now on...").

The moderation call at write time and the per-subject caps are applied by
``shades/memory/store.py`` (they need the gateway and the database).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from automod.normalize import fold_accents

DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "memory_rules.json"

LEVELS = ("member", "guild", "channel", "shade")
#: Levels a write may target in P2-06 (``shade`` waits for P2-09).
WRITABLE_LEVELS = ("member", "guild", "channel")
SUBJECT_TYPE = {"member": "user", "guild": "guild", "channel": "channel", "shade": "shade"}

CATEGORIES = ("preference", "fact", "relation", "event", "rule", "style")
CATEGORIES_BY_LEVEL: Dict[str, Tuple[str, ...]] = {
    # relation = the member's relation with the shade (§9.1)
    "member": ("preference", "fact", "relation", "event", "style"),
    "guild": ("rule", "fact", "event", "style"),
    "channel": ("fact", "event", "rule"),
    "shade": ("fact", "event", "relation"),
}

#: Narrowest first (PLAN §9.3).
VISIBILITIES = ("origin_guild", "same_shade", "all_shades")
DEFAULT_SCOPE = "same_shade"          # PLAN §19 question 5 (proposed default)
DEFAULT_EXPORT_CAP = "same_shade"     # PLAN §12 memory.export_cap

SOURCES = ("action", "extraction")

KEY_MAX = 48
VALUE_MAX = 200
VALUE_MIN = 1

#: Notes per subject and per server (one level). Beyond: refused (``cap``);
#: the nightly consolidation trims the oldest if a cap is lowered.
MAX_PER_SUBJECT: Dict[str, int] = {"member": 50, "guild": 100, "channel": 20, "shade": 100}

#: Days before a note expires after its last update (None = never).
TTL_DAYS: Dict[str, Optional[int]] = {"member": 180, "guild": None, "channel": 14, "shade": None}
#: Days a member's notes survive after they left the server (PLAN §9.4).
DEPARTED_TTL_DAYS = 30


def narrowest(*visibilities: Optional[str]) -> str:
    """The most restrictive of the given scopes (unknown values count as the narrowest)."""
    rank = len(VISIBILITIES) - 1
    for value in visibilities:
        if value is None:
            continue
        rank = min(rank, VISIBILITIES.index(value) if value in VISIBILITIES else 0)
    return VISIBILITIES[rank]


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #

def fold(text: str) -> str:
    """Casefolded, accent-folded, apostrophes unified: what the filters read."""
    return fold_accents((text or "").casefold()).replace("’", "'")


_KEY_SEP = re.compile(r"[^a-z0-9]+")
_SPACES = re.compile(r"\s+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f​-‏ -‮⁠-⁤﻿]")


def normalize_key(text: str) -> str:
    """``"Jeu préféré!"`` → ``"jeu_prefere"``; empty when nothing usable is left."""
    key = _KEY_SEP.sub("_", fold(text)).strip("_")
    return key[:KEY_MAX].rstrip("_")


def normalize_value(text: str) -> str:
    """One line, no control or invisible characters, spaces collapsed."""
    return _SPACES.sub(" ", _CONTROL.sub(" ", text or "")).strip()


# --------------------------------------------------------------------------- #
# Filters
# --------------------------------------------------------------------------- #

@lru_cache(maxsize=1)
def _rules() -> Dict[str, Any]:
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def _term_pattern(terms: Iterable[str]) -> "re.Pattern":
    words = sorted({fold(t) for t in terms if t}, key=len, reverse=True)
    body = "|".join(re.escape(w).replace(r"\ ", r"[\s_-]+") for w in words)
    return re.compile(rf"(?<![a-z0-9])(?:{body})(?![a-z0-9])")


@lru_cache(maxsize=1)
def _patterns() -> Dict[str, "re.Pattern"]:
    rules = _rules()
    out = {f"sensitive.{name}": _term_pattern(terms)
           for name, terms in rules["sensitive"].items()}
    out["accusation"] = _term_pattern(rules["accusation"])
    out["instruction"] = _term_pattern(rules["instruction"])
    return out


_MENTION = re.compile(r"<[@#][!&]?\d+>|<@&\d+>|@everyone|@here")
_SNOWFLAKE = re.compile(r"(?<!\d)\d{15,22}(?!\d)")
_URL = re.compile(r"(?:https?://|www\.)\S+|(?<![@\w.])(?:[a-z0-9-]+\.)+[a-z]{2,}/\S*",
                  re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w+])(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{2,4}\)?[\s.-]?){3,5}\d{2,4}(?!\w)")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}", re.IGNORECASE)
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def sensitive_hits(text: str) -> List[str]:
    """Names of the sensitive categories ``text`` touches (``health``, ``religion``...)."""
    folded = fold(text)
    return [name.split(".", 1)[1] for name, rx in _patterns().items()
            if name.startswith("sensitive.") and rx.search(folded)]


def looks_like_instruction(text: str, *, strict: bool = True) -> bool:
    """A value that reads like an order to the shade, or a prompt-injection pattern.

    ``strict=False`` (server and channel notes, written by admins): only the
    prompt-injection patterns, since a server rule legitimately says "never".
    """
    from shades import injection

    if strict and _patterns()["instruction"].search(fold(text)):
        return True
    return injection.score(text).detected


def is_accusation(text: str) -> bool:
    return bool(_patterns()["accusation"].search(fold(text)))


def personal_data(text: str) -> bool:
    return bool(_EMAIL.search(text) or _IBAN.search(text) or _CARD.search(text)
                or _PHONE.search(text))


def names_other(text: str, other_names: Iterable[str]) -> bool:
    """``text`` names someone else present (display names of the other authors)."""
    folded = fold(text)
    for name in other_names:
        name = fold(name).strip()
        if len(name) < 3:
            continue
        if re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", folded):
            return True
    return False


# --------------------------------------------------------------------------- #
# Drafts and notes
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Draft:
    """What a model (or a member) proposes: validated, never trusted."""

    level: str
    category: str
    key: str
    value: str
    confidence: float = 0.8


@dataclass(frozen=True)
class Checked:
    """A draft that passed :func:`validate` (normalised key and value)."""

    level: str
    category: str
    key: str
    value: str
    confidence: float


@dataclass(frozen=True)
class Refusal:
    code: str
    detail: Optional[str] = None


def validate(draft: Draft, *, other_names: Sequence[str] = ()):
    """:class:`Checked` or :class:`Refusal` (see the module docstring for the codes)."""
    level = (draft.level or "").strip().lower()
    if level not in WRITABLE_LEVELS:
        return Refusal("level")
    category = (draft.category or "").strip().lower()
    if category not in CATEGORIES_BY_LEVEL[level]:
        return Refusal("category")
    key = normalize_key(draft.key)
    if len(key) < 2:
        return Refusal("key")
    value = normalize_value(draft.value)
    if len(value) < VALUE_MIN or len(value) > VALUE_MAX:
        return Refusal("value")
    try:
        confidence = float(draft.confidence)
    except (TypeError, ValueError):
        confidence = 0.8
    confidence = min(1.0, max(0.0, confidence))
    both = f"{draft.key} {value}"
    if _MENTION.search(both) or _SNOWFLAKE.search(both):
        return Refusal("not_about_self", "mention")
    if _URL.search(value):
        return Refusal("link")
    if personal_data(value):
        return Refusal("personal_data")
    hits = sensitive_hits(both)
    if hits:
        return Refusal("sensitive", hits[0])
    if level == "member":
        if is_accusation(both):
            return Refusal("not_about_self", "accusation")
        if names_other(both, other_names):
            return Refusal("not_about_self", "name")
    if looks_like_instruction(both, strict=level == "member"):
        return Refusal("instruction")
    return Checked(level, category, key, value, confidence)


@dataclass
class Note:
    """One ``shade_memories`` row (PLAN §9.2). ``embedding`` is never shown."""

    id: str
    level: str
    subject_type: str
    subject_id: int
    category: str
    key: str
    value: str
    guild_id: int
    shade_id: str
    visibility: str
    source: str = "action"
    confidence: float = 0.8
    channel_id: Optional[int] = None
    message_id: Optional[int] = None
    public_channel: bool = False
    author_id: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    embedding: Sequence[float] = field(default_factory=tuple)
    #: The subject member's current scope (joined at read time, not a column).
    member_scope: Optional[str] = None

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Note":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        data = {k: v for k, v in dict(row).items() if k in known}
        if data.get("embedding") is None:
            data["embedding"] = ()
        return cls(**data)

    def fact(self) -> str:
        """The neutral fact the prompt receives (PLAN §3.2 b: facts, not flattery)."""
        return f"{self.key.replace('_', ' ')}: {self.value}"

    def export(self) -> Dict[str, Any]:
        """The §9.2 JSON shape, without the embedding (RGPD export)."""
        def iso(value):
            return value.isoformat() if isinstance(value, datetime) else value

        return {
            "id": self.id, "level": self.level,
            "subject": {"type": self.subject_type, "id": str(self.subject_id)},
            "category": self.category, "key": self.key, "value": self.value,
            "confidence": round(float(self.confidence), 2),
            "origin": {"guild_id": str(self.guild_id),
                       "channel_id": str(self.channel_id) if self.channel_id else None,
                       "shade_id": self.shade_id,
                       "message_id": str(self.message_id) if self.message_id else None,
                       "public_channel": bool(self.public_channel)},
            "visibility": self.visibility, "source": self.source,
            "created_at": iso(self.created_at), "updated_at": iso(self.updated_at),
            "expires_at": iso(self.expires_at),
        }


def new_id() -> str:
    import uuid

    return "mem_" + uuid.uuid4().hex[:24]
