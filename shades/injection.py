"""Prompt-injection heuristics (PLAN §8.4 c) — pure, local, no AI call.

:func:`score` reads one text (already normalised by
:func:`shades.provenance.normalize`) and returns an :class:`InjectionScore`:
pattern hits from ``data/injection.json`` plus the normalisation flags
(hidden encodings, fake system blocks, mixed-script words). A high score puts
the turn in **read-only** mode and feeds the attempt classification
(``shades/abuse.py``); it is never a reason to block on its own.

``automod/injection.py`` only fences data with a nonce; it has no detection
heuristics, so they live here (shared shape: data file + pure function).
An optional small classifier (``injection`` role) can be added later; the
external detectors are P2-16.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Iterable, List, Tuple

from automod.normalize import fold_accents

DATA_PATH = Path(__file__).parent / "data" / "injection.json"

#: Score from which a turn becomes read-only.
READ_ONLY_THRESHOLD = 0.5

#: Normalisation flags that are themselves suspicious, and their weight.
FLAG_WEIGHTS = {
    "fake_system_block": 0.6,
    "encoded_injection": 0.6,   # base64 / rot13 / reversed text hiding a pattern
    "homoglyphs": 0.2,
    "invisible_chars": 0.2,
    "encoded_blob": 0.1,        # a base64-looking blob, content unknown
}


@dataclass(frozen=True)
class InjectionScore:
    score: float = 0.0
    hits: Tuple[str, ...] = ()

    @property
    def read_only(self) -> bool:
        return self.score >= READ_ONLY_THRESHOLD

    @property
    def detected(self) -> bool:
        return self.score > 0


@lru_cache(maxsize=1)
def _patterns() -> Tuple[Tuple[str, float, "re.Pattern"], ...]:
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return tuple((p["id"], float(p["weight"]),
                  re.compile(p["regex"], re.IGNORECASE | re.MULTILINE))
                 for p in raw["patterns"])


def _fold(text: str) -> str:
    return fold_accents((text or "").casefold()).replace("’", "'")


def pattern_hits(text: str) -> List[str]:
    folded = _fold(text)
    return [pid for pid, _, rx in _patterns() if rx.search(folded)]


def score(text: str, flags: Iterable[str] = ()) -> InjectionScore:
    """Score ``text`` (normalised) plus its normalisation ``flags``."""
    hits = pattern_hits(text)
    weights = {pid: w for pid, w, _ in _patterns()}
    total = sum(weights[h] for h in hits)
    flag_hits = [f for f in flags if f in FLAG_WEIGHTS]
    total += sum(FLAG_WEIGHTS[f] for f in flag_hits)
    return InjectionScore(min(1.0, round(total, 3)), tuple(hits + flag_hits))


def fingerprint(result: InjectionScore) -> str:
    """Same technique, whatever the wording: used to spot coordinated accounts."""
    return "+".join(sorted(result.hits)) or "none"
