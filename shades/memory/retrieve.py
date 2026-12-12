"""Which notes enter a turn (PLAN §4.6, §5.1 layer 4, §9.2). Pure.

A few notes only, inside the context share reserved for memory
(``ContextBudget.memory_tokens``). When there are more candidates than room,
they are ranked by cosine similarity between the request and the note
(embeddings computed through the gateway, cached by fingerprint); without an
embedding, the most recently updated notes win. One note per (level, key):
the newest wins (two servers may hold the same key of a member).

The chunks are ``source="memory"``, with the note's origin channel, so the
service's confidentiality filter treats them like any other context chunk.
"""

from __future__ import annotations

import math
from typing import List, Optional, Sequence

from shades.context import ContextChunk, chunk_tokens
from shades.memory.schema import Note

#: At most this many notes per turn, whatever the budget.
MAX_NOTES = 8
#: Candidate rows read per turn (bounded query).
MAX_CANDIDATES = 200
#: Below this similarity a note is not worth its tokens (when ranking).
MIN_SIMILARITY = 0.15


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _ts(note: Note) -> float:
    value = note.updated_at or note.created_at
    try:
        return value.timestamp() if value is not None else 0.0
    except AttributeError:
        return float(value or 0)


def dedupe(notes: Sequence[Note]) -> List[Note]:
    """One note per (level, key), the newest kept."""
    best = {}
    for note in notes:
        slot = (note.level, note.key)
        if slot not in best or _ts(note) > _ts(best[slot]):
            best[slot] = note
    return list(best.values())


def select(notes: Sequence[Note], query: Optional[Sequence[float]], k: int = MAX_NOTES
           ) -> List[Note]:
    """The ``k`` notes worth sending, best first."""
    notes = dedupe(notes)
    k = max(0, min(k, MAX_NOTES))
    if len(notes) <= k or not query:
        return sorted(notes, key=_ts, reverse=True)[:k]
    scored = [(cosine(query, n.embedding), _ts(n), n) for n in notes]
    ranked = sorted(scored, key=lambda s: (s[0], s[1]), reverse=True)
    kept = [n for score, _, n in ranked if score >= MIN_SIMILARITY or not n.embedding]
    return kept[:k]


def label(note: Note) -> str:
    if note.level == "member":
        return "about the requester"
    if note.level == "guild":
        return "about this server"
    return "about this channel"


def to_chunks(notes: Sequence[Note], max_tokens: int) -> List[ContextChunk]:
    """Neutral facts, within ``max_tokens`` (best notes first, then dropped)."""
    out: List[ContextChunk] = []
    used = 0
    for note in notes:
        text = f"{label(note)} ({note.category}) {note.fact()}"
        cost = chunk_tokens(text)
        if used + cost > max_tokens:
            continue
        used += cost
        author = note.subject_id if note.level == "member" else None
        out.append(ContextChunk("memory", author, note.channel_id, None, text, trusted=False))
    return out
