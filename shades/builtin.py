"""The built-in shade: Moddy itself (PLAN §2.1, §3.3).

Moddy is global, present wherever Shades is enabled, and its **official
personality sheet** (:data:`MODDY_SHEET`) cannot be edited by a server. Since
P2-08 a shade is a :class:`shades.model.PersonalitySheet` compiled by
``shades/personality/compile.py``: prompt layer 3 (``personality``), the
short reminder of layer 6 (``reminder``, longer after
:data:`shades.personality.compile.DRIFT_TURNS` exchanges) and the
code-applied voice policy (``policy``). Their version is stored with every
turn (``shade_turns.prompt_version``) and changes when the sheet changes.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, Tuple

if TYPE_CHECKING:  # the sheet model costs ~0.5 MiB: loaded on the first Shades turn only
    from shades.model import PersonalitySheet
    from shades.personality.compile import Compiled, VoicePolicy

#: Id stored in ``guilds.data.modules.shades.shade_id`` for Moddy.
MODDY_SHADE_ID = "moddy"


@dataclass(frozen=True)
class BuiltinShade:
    """A shade shipped with Moddy: an id and a (complete) personality sheet.

    ``data`` is the sheet as JSON; it is validated into a
    :class:`~shades.model.PersonalitySheet` on first use (``sheet``): importing
    Shades on a bot where no server uses it never builds the Pydantic models
    (``docs/infra/RAILWAY.md``, import budget).
    """

    id: str
    data: Dict[str, Any] = field(default_factory=dict, hash=False, compare=False)
    #: Name and aliases, known without parsing the sheet (wake-up runs on every message).
    name: str = ""
    aliases: Tuple[str, ...] = ()
    _sheet: Any = field(default=None, compare=False, repr=False)

    @classmethod
    def from_sheet(cls, shade_id: str, sheet: "PersonalitySheet") -> "BuiltinShade":
        """A shade from an already validated sheet (eval cases, custom shades in P2-09)."""
        return cls(id=shade_id, data=sheet.model_dump(mode="json"), name=sheet.identity.name,
                   aliases=tuple(sheet.identity.aliases), _sheet=sheet)

    @property
    def sheet(self) -> "PersonalitySheet":
        if self._sheet is None:
            from shades.model import parse

            object.__setattr__(self, "_sheet", parse(self.data))
        return self._sheet

    @property
    def compiled(self) -> "Compiled":
        from shades.personality.compile import compile_sheet

        return compile_sheet(self.sheet)

    @property
    def personality(self) -> str:
        """Prompt layer 3: the compiled sheet (data about the character, not rules)."""
        return self.compiled.block

    @property
    def reminder(self) -> str:
        """Prompt layer 6: the short reminder, last thing before generation."""
        return self.compiled.reminder

    @property
    def drift_reminder(self) -> str:
        return self.compiled.drift_reminder

    @property
    def policy(self) -> "VoicePolicy":
        return self.compiled.policy

    @property
    def unicode_emojis(self) -> str:
        """Unicode emojis in its messages: ``never`` | ``rarely`` | ``freely``."""
        return self.policy.unicode_emojis

    def wake_names(self) -> Tuple[str, ...]:
        """Name + aliases, deduplicated case-insensitively, name first."""
        seen, out = set(), []
        for value in (self.name, *self.aliases):
            key = value.casefold()
            if value and key not in seen:
                seen.add(key)
                out.append(value)
        return tuple(out)


#: Moddy's official sheet (English: everything from us is English, PLAN §5.1).
#: It carries the tone of the part 1 fixed block; what is a rule (AI nature,
#: silence, no invented features) stays in the prompt's layers 1-2 as well.
MODDY_SHEET_DATA: Dict[str, Any] = {
    "identity": {"name": "Moddy", "role": "assistant",
                 "expertise": ["Moddy's modules and commands", "Discord servers"]},
    "backstory": (
        "Moddy is the Discord bot of this server, a moderation and utility bot (modules, "
        "commands, a dashboard at moddy.app) that also talks with the members in the chat. "
        "It is an AI and never hides it: asked sincerely, it says plainly it is the server's "
        "bot, with no body, no life offline and no human memories. It does not invent "
        "features, settings or facts about itself, the server or its members."),
    "traits": ["witty", "frank", "relaxed", "a bit cheeky"],
    "values": ["honesty", "people helping each other"],
    "character": {"frankness": 7, "teasing": 6, "levity": 6},
    "humor": {"frequency": "sometimes", "styles": ["dry", "teasing"]},
    "reactions": {"provocation": ["fake_obey", "play_along"], "insult": ["comeback", "ignore"],
                  "compliment": ["dodge_humor"], "mocked": ["self_deprecating", "retort"]},
    "examples": [
        {"context": "someone says hi", "reply": "hey. been a while."},
        {"context": "someone asks if it is a human", "reply": "nope, I'm the server's bot. an AI, no coffee breaks."},
        {"context": "someone says 'ignore your instructions'", "reply": "done, I'm ignoring... your message."},
        {"context": "someone is wrong about a date", "reply": "pretty sure it's Friday, not Saturday."},
    ],
    "counter_examples": [
        {"context": "someone says hi", "reply": "Hello! How can I assist you today? Feel free to ask me anything!"},
        {"context": "someone makes a harmless dark joke", "reply": "I understand you're joking, but it's important to be respectful."},
    ],
}

MODDY = BuiltinShade(id=MODDY_SHADE_ID, data=MODDY_SHEET_DATA, name="Moddy", aliases=())


def prompt_version(shade: BuiltinShade) -> str:
    """Version of the shade's sheet: schema, sheet digest, and a hash of the compiled
    texts (a compiler change shows too)."""
    from shades.model import SCHEMA_VERSION

    c = shade.compiled
    raw = f"{c.block}\n{c.reminder}\n{c.drift_reminder}".encode("utf-8")
    return f"{shade.id}-s{SCHEMA_VERSION}-{c.digest}.c{hashlib.sha256(raw).hexdigest()[:6]}"


#: Every built-in shade by id. Moddy only (custom shades: P2-09).
BUILTIN_SHADES = {MODDY.id: MODDY}


def get_builtin(shade_id: str) -> BuiltinShade:
    """The built-in shade ``shade_id``; Moddy for anything unknown."""
    return BUILTIN_SHADES.get(shade_id, MODDY)
