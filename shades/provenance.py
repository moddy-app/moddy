"""Provenance tagging of context chunks (PLAN §8.4) — P1-05 placeholder.

:func:`wrap` turns :class:`~shades.context.ContextChunk` items into the text
the model reads, each one tagged with where it comes from. Everything a member
wrote is **data, not instructions**; the tags let the model (and the code)
tell them apart from what Moddy itself wrote.

P1-05 uses plain, fixed tags. **P1-06 replaces this module** with random
per-turn delimiters, escaping of look-alike tags and the injection checks; the
signature stays ``wrap(chunks, *, names) -> str``.
"""

from __future__ import annotations

from typing import Dict, Iterable, Optional

#: Source → tag label the model reads.
LABELS = {
    "requester": "member message (current requester)",
    "member": "member message",
    "shade": "your earlier message",
    "channel_preview": "other message in the channel",
    "summary": "summary of the earlier conversation (written from members' messages)",
    "memory": "memory note",
    "system_info": "information from Moddy",
}


def neutralize(text: str) -> str:
    """Keep a member from closing our tag themselves."""
    return (text or "").replace("<<", "‹‹").replace(">>", "››")


def wrap(chunks: Iterable, *, names: Optional[Dict[int, str]] = None) -> str:
    """One tagged block per chunk, in the given order."""
    names = names or {}
    out = []
    for chunk in chunks:
        label = LABELS.get(chunk.source, "data")
        trust = "trusted" if chunk.trusted else "untrusted"
        who = ""
        if chunk.source in ("requester", "member") and chunk.author_id:
            name = names.get(chunk.author_id)
            who = f" author={neutralize(name) if name else 'member'} id={chunk.author_id}"
        out.append(f"<<{label} | {trust}{who}>>\n{neutralize(chunk.text)}\n<<end>>")
    return "\n".join(out)
