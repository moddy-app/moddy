"""Is the shade being called? (PLAN §4.1 ter, §4.6 point 4). Pure, no I/O.

:func:`detect` looks at one :class:`~shades.perception.PerceivedMessage` and
answers a :class:`WakeSignal` or None. Priority: a mention of the bot, then a
reply to one of the bot's messages, then the shade's name in the text.

The name is matched on folded words (case, accents and punctuation ignored),
token by token for multi-word names. Small typos (one edit) are tolerated
only for names of at least :data:`FUZZY_MIN_LEN` letters, and never on a word
of :data:`FUZZY_EXCLUDED` (real words one edit away from "moddy").

Strength:

- ``strong`` — mention, reply, or the name used as an address: first word of
  the message, after a greeting (« salut moddy », « hey moddy »), or set off
  by a comma (« merci, moddy », « moddy, tu peux… »).
- ``ambiguous`` — the name somewhere in the middle (« j'aime bien moddy »):
  maybe talking *about* the shade. P1-04 decides whether to answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

from automod.normalize import fold_accents

KIND_MENTION = "mention"
KIND_REPLY = "reply"
KIND_NAME = "name"
KIND_TRIGGER = "trigger"  # a server wake word (P2-11, shades/triggers.py)

STRONG = "strong"
AMBIGUOUS = "ambiguous"

FUZZY_MIN_LEN = 5

#: Real words one edit away from a name, never read as a typo of it.
FUZZY_EXCLUDED = frozenset({
    "moody", "muddy", "noddy", "modo", "modos", "mode", "modes", "model", "modem",
    "mods", "daddy", "buddy", "teddy", "toddy", "roddy", "hoddy", "body", "moddi",
})

#: Words that make the next name an address.
VOCATIVES = frozenset({
    "hey", "hei", "he", "salut", "slt", "yo", "coucou", "cc", "ok", "okay", "dis",
    "merci", "mrc", "bonjour", "bjr", "bonsoir", "hello", "hi", "hola", "oi", "ola",
    "ciao", "hallo", "thanks", "thx", "ty", "please", "stp", "svp", "eh", "oh", "ah",
    "allo", "wesh", "bye", "gracias", "obrigado", "obrigada", "danke",
})

_WORD = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True)
class WakeSignal:
    kind: str       # mention | reply | name
    strength: str   # strong | ambiguous
    matched: str = ""  # the name that matched (kind "name")
    #: P2-11: a server trigger's note (kind "trigger"), or a note from the code.
    note: str = ""
    note_author: str = ""  # member id, "shade" or "code"


def fold(text: str) -> str:
    return fold_accents((text or "").casefold())


def _tokens(text: str) -> Tuple[List[Tuple[str, int, int]], str]:
    """Folded words with their character span, and the folded text."""
    folded = fold(text)
    return [(m.group(0), m.start(), m.end()) for m in _WORD.finditer(folded)], folded


def _within_one_edit(a: str, b: str) -> bool:
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = [i for i in range(la) if a[i] != b[i]]
        if len(diffs) == 1:
            return True
        # one transposition ("mdody")
        return (len(diffs) == 2 and diffs[1] == diffs[0] + 1
                and a[diffs[0]] == b[diffs[1]] and a[diffs[1]] == b[diffs[0]])
    if la > lb:
        a, b = b, a
    i = j = 0
    skipped = False
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        elif skipped:
            return False
        else:
            skipped = True
            j += 1
    return True


def _word_matches(word: str, name_word: str, fuzzy: bool) -> bool:
    if word == name_word:
        return True
    return (fuzzy and len(name_word) >= FUZZY_MIN_LEN and word not in FUZZY_EXCLUDED
            and _within_one_edit(word, name_word))


def _find_name(tokens, names: Iterable[str]) -> Optional[Tuple[int, int, str]]:
    """(first token index, last token index, name) of the first name found."""
    for name in names:
        parts = [m.group(0) for m in _WORD.finditer(fold(name))]
        if not parts:
            continue
        fuzzy = len(parts) == 1
        n = len(parts)
        for i in range(len(tokens) - n + 1):
            if all(_word_matches(tokens[i + k][0], parts[k], fuzzy) for k in range(n)):
                return i, i + n - 1, name
    return None


def _is_address(tokens, folded: str, first: int, last: int) -> bool:
    if first == 0:
        return True
    if tokens[first - 1][0] in VOCATIVES:
        return True
    before = folded[tokens[first - 1][2]:tokens[first][1]]
    after = folded[tokens[last][2]:tokens[last + 1][1]] if last + 1 < len(tokens) else folded[tokens[last][2]:]
    return "," in before or "," in after


def detect(msg, names: Sequence[str], bot_user_id: Optional[int]) -> Optional[WakeSignal]:
    """The wake signal of ``msg`` for a shade called ``names``, or None."""
    if getattr(msg, "mentions_bot", False):
        return WakeSignal(KIND_MENTION, STRONG)
    if bot_user_id is not None and getattr(msg, "reply_to_author_id", None) == bot_user_id:
        return WakeSignal(KIND_REPLY, STRONG)
    content = getattr(msg, "content", "") or ""
    if not content or not names:
        return None
    tokens, folded = _tokens(content)
    if not tokens:
        return None
    found = _find_name(tokens, names)
    if found is None:
        return None
    first, last, name = found
    strength = STRONG if _is_address(tokens, folded, first, last) else AMBIGUOUS
    return WakeSignal(KIND_NAME, strength, name)
