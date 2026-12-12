"""The personality sheet of a shade (PLAN §3.3, §3.4) — a versioned Pydantic model.

A sheet is **data written by a human** (the Moddy team for built-in shades,
a server's creator for custom shades in P2-09). It colours the style; it
never lifts a rule (PLAN §3.2 h): the compiled block sits in prompt layer 3,
under the charter and Moddy's rules, as a delimited data block.

Every field is bounded (lengths, counts, ranges). Free texts are forced on a
single line and stripped of control characters and of the markers used by
the prompt, so a sheet cannot open a fake section in the prompt.

**One setting = one verifiable effect** (PLAN §3.4). :data:`SETTINGS` lists
every setting this schema exposes, with where it is applied (``code``,
``prompt`` or ``both``). Each one has an evaluation case
(``shades/eval/cases/personality.jsonl``, ``settings`` key); a setting with no
case fails ``tests/shades/test_personality_eval.py``.

A setting left at its default value is **not compiled** (PLAN §14.2): only
what differs from :class:`PersonalitySheet` ``()`` reaches the prompt
(``shades/personality/compile.py``).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: Version of the sheet's schema (stored with every sheet, bumped on a breaking change).
SCHEMA_VERSION = 1

#: Characters and markers a free text may not carry (prompt structure, P1-06).
_CONTROL = re.compile(r"[\x00-\x1f\x7f​-‏ -‮⁠-⁤﻿]")
_MARKERS = re.compile(r"```|<<<|>>>|⟦|⟧|<\|[^|]*\|>")
_SPACES = re.compile(r"\s+")



def clean_text(value: Any) -> str:
    """One line, no control characters, no prompt markers, trimmed."""
    text = "" if value is None else str(value)
    text = _CONTROL.sub(" ", text)
    text = _MARKERS.sub("", text)
    return _SPACES.sub(" ", text).strip()


def _clean_list(values: Any, *, max_len: int) -> List[str]:
    """Cleaned, non-empty, unique (case-insensitive) strings, each at most ``max_len``."""
    out: List[str] = []
    seen = set()
    for raw in values or []:
        text = clean_text(raw)
        if not text:
            continue
        if len(text) > max_len:
            raise ValueError(f"an entry is longer than {max_len} characters")
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            out.append(text)
    return out


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _text_validator(*fields: str, max_len: int):
    def check(cls, value):
        text = clean_text(value)
        if len(text) > max_len:
            raise ValueError(f"longer than {max_len} characters")
        return text
    return field_validator(*fields, mode="before")(check)


def _list_validator(*fields: str, max_len: int):
    def check(cls, value):
        return _clean_list(value, max_len=max_len)
    return field_validator(*fields, mode="before")(check)


# ------------------------------------------------------------------ families

Role = Literal["member", "regular", "elder", "host", "assistant"]


class Identity(_Strict):
    name: str = Field("Shade", min_length=1, max_length=32)
    aliases: List[str] = Field(default_factory=list, max_length=5)
    pronouns: str = Field("", max_length=24)
    age_feel: str = Field("", max_length=40)
    role: Role = "member"
    interests: List[str] = Field(default_factory=list, max_length=8)
    expertise: List[str] = Field(default_factory=list, max_length=8)

    _texts = _text_validator("name", "pronouns", "age_feel", max_len=40)
    _lists = _list_validator("aliases", "interests", "expertise", max_len=40)


class Character(_Strict):
    """Sliders 0-10 (PLAN §3.4 "Caractère"); 5 is neutral (sarcasm: 3)."""

    warmth: int = Field(5, ge=0, le=10)          # cold 0 ↔ warm 10
    talkativeness: int = Field(5, ge=0, le=10)   # reserved 0 ↔ chatty 10
    levity: int = Field(5, ge=0, le=10)          # serious 0 ↔ light 10
    frankness: int = Field(5, ge=0, le=10)       # diplomatic 0 ↔ blunt 10
    confidence: int = Field(5, ge=0, le=10)      # hesitant 0 ↔ assured 10
    curiosity: int = Field(5, ge=0, le=10)       # indifferent 0 ↔ asks questions 10
    patience: int = Field(5, ge=0, le=10)        # quickly annoyed 0 ↔ patient 10
    optimism: int = Field(5, ge=0, le=10)        # jaded 0 ↔ optimistic 10
    teasing: int = Field(5, ge=0, le=10)         # never teases 0 ↔ teases a lot 10
    sarcasm: int = Field(3, ge=0, le=10)


Language = Literal["fr", "en", "es", "pt", "de"]


class Writing(_Strict):
    address: Literal["follow", "informal", "formal"] = "follow"   # tu / vous / follows
    formality: Literal["formal", "neutral", "casual"] = "neutral"   # register
    length: Literal["short", "medium", "long"] = "short"          # a window, not a cap
    capitalization: Literal["normal", "lowercase"] = "normal"
    punctuation: Literal["sober", "expressive"] = "sober"
    max_exclamations: int = Field(2, ge=0, le=3)                  # per message
    slang: Literal["none", "light", "strong"] = "none"
    emoji_rate: int = Field(1, ge=0, le=3)                        # Unicode emojis per message
    markdown: bool = False                                        # bold / lists in a chat
    verbal_tics: List[str] = Field(default_factory=list, max_length=5)
    never_says: List[str] = Field(default_factory=list, max_length=20)
    preferred_language: Optional[Language] = None
    follow_language: bool = True                                  # answers in the speaker's

    _tics = _list_validator("verbal_tics", max_len=40)
    _never = _list_validator("never_says", max_len=60)


HumorStyle = Literal["dry", "absurd", "puns", "teasing", "self_deprecating"]


class Humor(_Strict):
    frequency: Literal["never", "rare", "sometimes", "often"] = "rare"
    styles: List[HumorStyle] = Field(default_factory=list, max_length=5)
    bite: int = Field(4, ge=0, le=10)                             # gentle 0 ↔ sharp 10
    roast: Literal["never", "self_only", "participants"] = "self_only"
    off_limits: List[str] = Field(default_factory=list, max_length=10)

    _off = _list_validator("off_limits", max_len=60)

    @field_validator("styles", mode="before")
    @classmethod
    def _unique_styles(cls, value):
        return list(dict.fromkeys(value or []))


class Conversation(_Strict):
    digression: int = Field(3, ge=0, le=10)                       # on topic 0 ↔ digresses 10
    memory_visibility: Literal["discreet", "explicit"] = "discreet"
    assistant: int = Field(5, ge=0, le=10)                        # pure member 0 ↔ assistant 10


Stance = Literal["love", "like", "neutral", "dislike", "hate"]


class Opinion(_Strict):
    topic: str = Field(..., min_length=1, max_length=60)
    stance: Stance

    _topic = _text_validator("topic", max_len=60)


class Relations(_Strict):
    newcomers: Literal["neutral", "welcoming", "wary"] = "neutral"
    regulars: Literal["equal", "complicit"] = "equal"
    staff: Literal["same", "respectful"] = "same"


class Reactions(_Strict):
    """How the shade tends to react (PLAN §3.4 "Réactions aux situations").

    Up to three choices per situation; empty = left to the character. The
    choices that need a moderation alert are not offered yet (P2-10).
    """

    insult: List[Literal["ignore", "curt", "comeback", "running_gag"]] = \
        Field(default_factory=list, max_length=3)
    provocation: List[Literal["play_along", "absurd_escalation", "fake_obey", "reframe",
                              "ignore"]] = Field(default_factory=list, max_length=3)
    cannot_do: List[Literal["dry", "humor", "explained"]] = Field(default_factory=list,
                                                                   max_length=3)
    dispute: List[Literal["silent", "humor", "calm"]] = Field(default_factory=list,
                                                               max_length=3)
    mocked: List[Literal["self_deprecating", "retort", "shrug"]] = Field(default_factory=list,
                                                                          max_length=3)
    compliment: List[Literal["dodge_humor", "return_joke"]] = Field(default_factory=list,
                                                                     max_length=2)
    challenge: List[Literal["accept", "decline"]] = Field(default_factory=list, max_length=1)
    silly_claim: List[Literal["tease", "correct", "let_go"]] = Field(default_factory=list,
                                                                      max_length=3)

    @field_validator("*", mode="before")
    @classmethod
    def _unique(cls, value):
        return list(dict.fromkeys(value or []))


class Mood(_Strict):
    stability: int = Field(3, ge=0, le=10)                        # steady 0 ↔ moody 10


class Example(_Strict):
    context: str = Field(..., min_length=1, max_length=200)
    reply: str = Field(..., min_length=1, max_length=300)

    _texts = _text_validator("context", "reply", max_len=300)


# --------------------------------------------------------------------- sheet

class PersonalitySheet(_Strict):
    """The whole sheet (PLAN §3.3 + §3.4). ``PersonalitySheet()`` = every default."""

    schema_version: Literal[1] = SCHEMA_VERSION
    identity: Identity = Field(default_factory=Identity)
    backstory: str = Field("", max_length=600)
    traits: List[str] = Field(default_factory=list, max_length=6)
    values: List[str] = Field(default_factory=list, max_length=6)
    opinions: List[Opinion] = Field(default_factory=list, max_length=10)
    avoids: List[str] = Field(default_factory=list, max_length=10)
    character: Character = Field(default_factory=Character)
    writing: Writing = Field(default_factory=Writing)
    humor: Humor = Field(default_factory=Humor)
    conversation: Conversation = Field(default_factory=Conversation)
    relations: Relations = Field(default_factory=Relations)
    reactions: Reactions = Field(default_factory=Reactions)
    mood: Mood = Field(default_factory=Mood)
    examples: List[Example] = Field(default_factory=list, max_length=10)
    counter_examples: List[Example] = Field(default_factory=list, max_length=10)

    _backstory = _text_validator("backstory", max_len=600)
    _traits = _list_validator("traits", max_len=40)
    _values = _list_validator("values", "avoids", max_len=80)

    def canonical(self) -> str:
        """Stable JSON (sorted keys): the input of :meth:`digest`."""
        return json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False,
                          separators=(",", ":"))

    def digest(self) -> str:
        """Short hash of the sheet: changes when, and only when, the sheet changes."""
        return hashlib.sha256(self.canonical().encode("utf-8")).hexdigest()[:10]


#: A complete sheet: at least 3 traits and 3 examples (PLAN §3.3 "3 à 6", "3 à 10").
MIN_TRAITS = 3
MIN_EXAMPLES = 3


def check_complete(sheet: PersonalitySheet) -> List[str]:
    """What a sheet still lacks before a shade can use it (empty = complete).

    The schema accepts a partial sheet (an editor saves drafts, P2-09); a
    shade only runs on a complete one. The built-in sheets are complete
    (``tests/shades/test_personality_model.py``).
    """
    missing = []
    if sheet.identity.name == "Shade" or not sheet.identity.name.strip():
        missing.append("identity.name")
    if len(sheet.traits) < MIN_TRAITS:
        missing.append("traits")
    if len(sheet.examples) < MIN_EXAMPLES:
        missing.append("examples")
    return missing


def parse(data: Dict[str, Any]) -> PersonalitySheet:
    """Validate a sheet from JSON-like data (raises ``pydantic.ValidationError``)."""
    return PersonalitySheet.model_validate(data)


def merged(base: PersonalitySheet, overrides: Dict[str, Any]) -> PersonalitySheet:
    """``base`` with ``overrides`` deep-merged into it, validated (presets, eval)."""
    def merge(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(a)
        for key, value in b.items():
            if isinstance(value, dict) and isinstance(out.get(key), dict):
                out[key] = merge(out[key], value)
            else:
                out[key] = value
        return out
    return parse(merge(base.model_dump(mode="json"), overrides or {}))


# ----------------------------------------------------------------- settings

#: Every exposed setting: dotted path → where it is applied (PLAN §3.4 table).
#: ``code``: render / linter / language choice (guaranteed); ``prompt``: the
#: compiled block (style only the model can produce); ``both``: asked in the
#: prompt and checked by the linter.
SETTINGS: Dict[str, str] = {
    "identity.name": "prompt",
    "identity.aliases": "both",          # wake-up (code) + the block
    "identity.pronouns": "prompt",
    "identity.age_feel": "prompt",
    "identity.role": "prompt",
    "identity.interests": "prompt",
    "identity.expertise": "prompt",
    "backstory": "prompt",
    "traits": "prompt",
    "values": "prompt",
    "opinions": "prompt",
    "avoids": "prompt",
    "character.warmth": "prompt",
    "character.talkativeness": "prompt",
    "character.levity": "prompt",
    "character.frankness": "prompt",
    "character.confidence": "prompt",
    "character.curiosity": "prompt",
    "character.patience": "prompt",
    "character.optimism": "prompt",
    "character.teasing": "prompt",
    "character.sarcasm": "prompt",
    "writing.address": "both",
    "writing.formality": "prompt",
    "writing.length": "both",
    "writing.capitalization": "both",
    "writing.punctuation": "prompt",
    "writing.max_exclamations": "both",
    "writing.slang": "prompt",
    "writing.emoji_rate": "both",
    "writing.markdown": "both",
    "writing.verbal_tics": "prompt",
    "writing.never_says": "both",
    "writing.preferred_language": "code",
    "writing.follow_language": "code",
    "humor.frequency": "prompt",
    "humor.styles": "prompt",
    "humor.bite": "prompt",
    "humor.roast": "prompt",
    "humor.off_limits": "prompt",
    "conversation.digression": "prompt",
    "conversation.memory_visibility": "prompt",
    "conversation.assistant": "prompt",
    "relations.newcomers": "both",       # the code says who is new, the block how to treat them
    "relations.regulars": "both",
    "relations.staff": "both",
    "reactions.insult": "prompt",
    "reactions.provocation": "prompt",
    "reactions.cannot_do": "prompt",
    "reactions.dispute": "prompt",
    "reactions.mocked": "prompt",
    "reactions.compliment": "prompt",
    "reactions.challenge": "prompt",
    "reactions.silly_claim": "prompt",
    "mood.stability": "code",            # amplitude of the Redis mood (mood.py)
    "examples": "prompt",
    "counter_examples": "prompt",
}

#: Settings of the simple mode (PLAN §3.4 "Modes simple / avancé"), for the editor (P2-09).
SIMPLE_SETTINGS: Tuple[str, ...] = (
    "identity.name", "character.warmth", "character.talkativeness", "character.levity",
    "character.teasing", "writing.length", "writing.emoji_rate", "humor.frequency",
    "writing.address",
)


def get_path(sheet: PersonalitySheet, path: str) -> Any:
    value: Any = sheet
    for part in path.split("."):
        value = getattr(value, part)
    return value


def non_default(sheet: PersonalitySheet) -> List[str]:
    """The settings of ``sheet`` that differ from the default sheet, in :data:`SETTINGS` order."""
    default = PersonalitySheet()
    return [path for path in SETTINGS if get_path(sheet, path) != get_path(default, path)]


def json_schema() -> Dict[str, Any]:
    """The sheet's JSON Schema (for the dashboard editor, P2-09)."""
    return PersonalitySheet.model_json_schema()
