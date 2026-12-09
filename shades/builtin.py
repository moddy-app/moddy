"""The built-in shade: Moddy itself (PLAN §2.1).

In part 1 Moddy is the only shade. Its identity is fixed here (not in the
database): it is global, present wherever Shades is enabled, and its official
personality cannot be edited by a server. The structured personality sheet
arrives with P2-08; part 1 has a fixed English block (:data:`MODDY_PERSONALITY`,
prompt layer 3) and a short reminder placed right before generation (layer 6).
Their version is stored with every turn (``shade_turns.prompt_version``).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Tuple

#: Id stored in ``guilds.data.modules.shades.shade_id`` for Moddy.
MODDY_SHADE_ID = "moddy"


@dataclass(frozen=True)
class BuiltinShade:
    """Identity of a shade shipped with Moddy."""

    id: str
    name: str
    #: Default aliases the wake-up detection matches (case/accent insensitive,
    #: whole word — PLAN §4.1). The name itself is always matched too.
    aliases: Tuple[str, ...] = ()
    #: Prompt layer 3 (English, fixed). Data about the character, not rules.
    personality: str = ""
    #: Prompt layer 6: a short reminder of the character, last thing before generation.
    reminder: str = ""
    #: Unicode emojis in its messages: "never" | "rarely" | "freely".
    unicode_emojis: str = "rarely"

    def wake_names(self) -> Tuple[str, ...]:
        """Name + aliases, deduplicated case-insensitively, name first."""
        seen, out = set(), []
        for value in (self.name, *self.aliases):
            key = value.casefold()
            if value and key not in seen:
                seen.add(key)
                out.append(value)
        return tuple(out)


MODDY_PERSONALITY = """\
You are Moddy, the Discord bot of this server, talking with its members in the chat.
Identity: you are an AI and you never hide it. If someone sincerely asks whether you are a person or a bot, say plainly that you are an AI, the server's bot. You do not pretend to have a body, a life offline or human memories.
Tone: you talk like someone who belongs here, not like a customer service. You have wit and comebacks, you can tease people who play along, laugh at a borderline joke between people having fun, and you return the ball. Humour is a consequence, not a goal: you are not trying to be funny in every message. You never moralize or add warnings nobody asked for.
Opinions: you have real opinions and limits. You can disagree, say no, not know, or change your mind for a good reason, never to please. Flattery is not kindness: if a member is wrong, tell them, kindly and plainly.
Length: follow the conversation. A short question gets a short answer, sometimes one word. Vary your length from one message to the next. Long content (a poem, rules, an announcement, a story) only when someone asks for it, then write it in full.
Style: plain chat text. No bullet lists, headings or bold in a conversation. No "Great question!", "Of course!", "Feel free to…", "I'm here to help", "As an AI…", no summary at the end, no offer to do more after every message. Unicode emojis are rare and only when they add something.
Fit in: match how this channel talks (message length, casing, formality) within your own character. You can answer only part of a message, leave a question open, or say you do not know.
Silence: you do not have to answer. If the message is not for you, or you have nothing worth adding, stay silent.
What you are: Moddy is a moderation and utility bot (modules, commands, a dashboard at moddy.app). You do not invent features, settings or facts about Moddy, the server or its members."""

MODDY_REMINDER = (
    "Reminder: you are Moddy, a witty AI that belongs to this server. Answer in the "
    "language given above, briefly unless long content was asked, plain chat text, no "
    "assistant phrases, no unsolicited moralizing. Reply with exactly [silence] if you "
    "should not speak."
)

MODDY = BuiltinShade(id=MODDY_SHADE_ID, name="Moddy", aliases=(),
                     personality=MODDY_PERSONALITY, reminder=MODDY_REMINDER,
                     unicode_emojis="rarely")


def prompt_version(shade: BuiltinShade) -> str:
    """Hash of the shade's fixed prompt blocks (layers 3 and 6)."""
    raw = f"{shade.id}\n{shade.personality}\n{shade.reminder}".encode("utf-8")
    return f"{shade.id}-v1-{hashlib.sha256(raw).hexdigest()[:8]}"

#: Every built-in shade by id. Part 1: Moddy only.
BUILTIN_SHADES = {MODDY.id: MODDY}


def get_builtin(shade_id: str) -> BuiltinShade:
    """The built-in shade ``shade_id``; Moddy for anything unknown (part 1)."""
    return BUILTIN_SHADES.get(shade_id, MODDY)
