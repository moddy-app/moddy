"""A message that asks nothing: a greeting, the shade's name, thanks, emojis (P2-22).

Such a message is answered with words only: the model gets **no tool**, so a
greeting can never become an action (a stale "mute him" in the conversation,
a confused model) and the turn costs no tool schemas. Local, no AI call.

"Yes", "ok", "go ahead" are **not** greetings: they answer a question the
shade asked ("shall I create the channel?") and need the tools. A message with
no text at all (a voice message, an image) is not bare either.

The words are data describing chat, in the five languages Moddy speaks.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

#: Greetings, calls, thanks, small talk — nothing that could be an order.
_WORDS = (
    # fr
    "salut", "bonjour", "bonsoir", "coucou", "cc", "slt", "bjr", "bsr", "hey", "yo", "wesh",
    "re", "rebonjour", "merci", "mercii", "merci beaucoup", "ça va", "ca va", "cv", "tu vas bien",
    "comment ça va", "comment ca va", "quoi de neuf", "bonne nuit", "bonne journée",
    "bonne journee", "bonne soirée", "bonne soiree", "à plus", "a plus", "a+", "bisous", "mdr",
    "lol", "ptdr", "haha", "hihi",
    # en
    "hi", "hello", "hiya", "howdy", "sup", "whats up", "what's up", "wassup", "thanks", "thank you",
    "thx", "ty", "how are you", "how r u", "good morning", "good night", "good evening",
    "gm", "gn", "lmao", "bye", "see you", "cya",
    # es
    "hola", "buenas", "buenos días", "buenos dias", "buenas noches", "buenas tardes", "gracias",
    "qué tal", "que tal", "cómo estás", "como estas", "jaja", "adiós", "adios",
    # pt
    "oi", "olá", "ola", "eae", "bom dia", "boa noite", "boa tarde", "obrigado", "obrigada",
    "valeu", "tudo bem", "tudo bom", "kkk", "kkkk", "tchau",
    # de
    "hallo", "moin", "servus", "guten morgen", "guten tag", "guten abend", "gute nacht", "danke",
    "danke schön", "danke schon", "wie gehts", "wie geht's", "wie geht es dir", "tschüss",
    "tschuss",
    # addressed to the bot
    "toi", "you", "tu", "du", "mon pote", "buddy", "bro", "frère", "frere", "mec",
)

_MENTION = re.compile(r"<(?:@[!&]?|#)\d+>|<a?:\w+:\d+>|@(?:everyone|here)")
_KEEP = re.compile(r"[^\w\s']", re.UNICODE)


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold().replace("’", "'")
    text = _MENTION.sub(" ", text)
    text = _KEEP.sub(" ", text)
    return " ".join(text.split())


_PHRASES = sorted({_norm(w) for w in _WORDS}, key=len, reverse=True)


def is_bare(text: str, names: Iterable[str] = ()) -> bool:
    """True when ``text`` is only greetings, names, thanks, mentions and emojis."""
    if not (text or "").strip():
        return False
    rest = f" {_norm(text)} "
    for name in names:
        name = _norm(name or "")
        if len(name) >= 2:
            rest = rest.replace(f" {name} ", " ")
    for phrase in _PHRASES:
        rest = rest.replace(f" {phrase} ", " ")
        while f" {phrase} " in rest:
            rest = rest.replace(f" {phrase} ", " ")
    # A word stretched for effect ("saluuut", "heyyy") is still a greeting.
    words = [w for w in rest.split() if not _stretched(w)]
    return not words


def is_call_only(text: str, names: Iterable[str] = ()) -> bool:
    """True when ``text`` is only mentions, the shade's names and punctuation
    ("@Moddy", "moddy ?"): no greeting, no thanks. Right after a request it is
    a nudge ("so?"), not a hello, and needs the tools (see :func:`is_nudge`)."""
    if not (text or "").strip():
        return False
    rest = f" {_norm(text)} "
    for name in names:
        name = _norm(name or "")
        if len(name) >= 2:
            rest = rest.replace(f" {name} ", " ")
    return not rest.split()


def is_nudge(text: str, names: Iterable[str], earlier_requests: Iterable[str]) -> bool:
    """A call alone that follows the requester's own request (their last
    earlier message in the conversation asked something): "@Moddy" after
    "give kymra the role" means "answer that", so the turn keeps its tools."""
    if not is_call_only(text, names):
        return False
    earlier = [t for t in earlier_requests if (t or "").strip()]
    return bool(earlier) and not is_bare(earlier[-1], names)


def _stretched(word: str) -> bool:
    squeezed = re.sub(r"(.)\1+", r"\1", word)
    return squeezed != word and squeezed in _PHRASES_SET


_PHRASES_SET = frozenset(p for p in _PHRASES if " " not in p) | frozenset(
    re.sub(r"(.)\1+", r"\1", p) for p in _PHRASES if " " not in p)
