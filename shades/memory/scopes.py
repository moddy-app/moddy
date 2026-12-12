"""Where a memory note may be used (PLAN §9.3, §8.8). Pure.

A member chooses a scope in ``/preferences`` (default ``same_shade``):

- ``origin_guild`` — only on the server where the note was taken;
- ``same_shade``   — on every server, but only this shade;
- ``all_shades``   — on every server, every shade (Moddy included).

The effective scope is the **narrowest** of the member's scope and the origin
server's cap (``memory.export_cap``), both read **at use time** (they can
change). A note born in a non-public channel never leaves its server,
whatever the scope; whether the origin channel is public is **recomputed at
use** too (permissions change). On its own server a note follows the channel
confidentiality rule (``shades/confidentiality.py``): the service filters
the memory chunks like any other context chunk.

Server and channel notes never leave their server; a channel note is only
used in its channel (or a thread of it). ``shade`` notes are not written in
P2-06 (P2-09).
"""

from __future__ import annotations

from typing import Optional

from shades.memory.schema import DEFAULT_EXPORT_CAP, DEFAULT_SCOPE, VISIBILITIES, Note, narrowest


def member_scope(value: Optional[str]) -> str:
    return value if value in VISIBILITIES else DEFAULT_SCOPE


def export_cap(settings) -> str:
    """The server cap from a ``ShadesConfig`` (None / unknown → the default cap)."""
    memory = getattr(settings, "memory", None)
    cap = getattr(memory, "export_cap", None)
    return cap if cap in VISIBILITIES else DEFAULT_EXPORT_CAP


def effective_visibility(scope: Optional[str], cap: Optional[str], public_now: bool) -> str:
    """Stored as ``visibility`` at write time; recomputed by :func:`usable_here`."""
    if not public_now:
        return "origin_guild"
    return narrowest(member_scope(scope), cap or DEFAULT_EXPORT_CAP)


def usable_here(note: Note, *, guild_id: int, channel_id: Optional[int],
                parent_id: Optional[int], shade_id: str, requester_id: int,
                origin_cap: Optional[str], origin_public_now: bool,
                memory_guild: bool = True, memory_channel: bool = True) -> bool:
    """May ``note`` enter a turn of ``requester_id`` in this channel?

    ``origin_cap``: the origin server's ``export_cap`` **now** (None when the
    bot cannot read that server's config: then nothing leaves it).
    ``origin_public_now``: the origin channel is visible to ``@everyone``
    **now** (False when unknown). ``memory_guild`` / ``memory_channel``: this
    server's switches.
    """
    if note.level == "member":
        if note.subject_type != "user" or note.subject_id != requester_id:
            return False  # RL-05: never another member's memory
        if note.guild_id == guild_id:
            return True   # then the confidentiality filter decides
        if origin_cap is None or not note.public_channel or not origin_public_now:
            return False
        visibility = effective_visibility(note.member_scope, origin_cap, True)
        if visibility == "all_shades":
            return True
        if visibility == "same_shade":
            return note.shade_id == shade_id
        return False
    if note.guild_id != guild_id:
        return False
    if note.level == "guild":
        return memory_guild and note.subject_id == guild_id
    if note.level == "channel":
        return memory_channel and note.subject_id in {c for c in (channel_id, parent_id) if c}
    return False  # shade notes: P2-09
