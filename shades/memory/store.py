"""Memory side effects (PLAN §9.2-§9.4, §9.7, §14.2): write, recall, erase, expire.

- :func:`write` — the one write path (``memory.remember`` calls it, the
  sleep-time extraction goes through ``memory.remember`` too): schema
  validation, server switches, blind channels, opt-out, moderation at write
  (fail-closed), per-subject caps, then the upsert; the embedding is computed
  in the background.
- :func:`usable_notes` / :func:`recall` — the notes a turn may use: one
  bounded query, scopes recomputed now (``scopes.usable_here``), the local
  confidentiality filter given by the caller, then a few notes ranked by
  similarity within the reserved context share. Never raises; any failure =
  no memory this turn.
- :func:`erase_user` — registered with ``shades.privacy.register_eraser``:
  every note about the member, their scope, and their name on the server
  notes they wrote.
- :func:`member_left` / :func:`member_returned` — departures shorten the
  expiry of the notes born on that server (PLAN §9.4).
- :func:`consolidate` — the nightly batch: expired notes, caps, missing
  embeddings.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from shades.context import ContextChunk
from shades.memory import retrieve, scopes
from shades.memory.schema import (
    DEPARTED_TTL_DAYS,
    MAX_PER_SUBJECT,
    SUBJECT_TYPE,
    TTL_DAYS,
    Checked,
    Draft,
    Note,
    Refusal,
    new_id,
    validate,
)

logger = logging.getLogger("moddy.shades.memory")

DB_TIMEOUT_S = 2.0
EMBED_TIMEOUT_S = 4.0
EMBED_CACHE_TTL_S = 3600
EMBED_MODEL = "text-embedding-3-small"
#: Nightly consolidation bounds.
NIGHT_EMBED_MAX = 500
NIGHT_EMBED_BATCH = 50
NIGHT_DELETE_BATCHES = 20


def repo(bot):
    db = getattr(bot, "db", None)
    return getattr(db, "memories", None) if db is not None else None


def _settings(bot, guild_id: Optional[int]):
    try:
        from modules.shades import cached_settings
        return cached_settings(bot, guild_id)
    except Exception:  # noqa: BLE001
        return None


def _memory(settings):
    return getattr(settings, "memory", None)


async def _timed(coro, timeout: float = DB_TIMEOUT_S):
    return await asyncio.wait_for(coro, timeout)


def _spawn(bot, coro, name: str) -> None:
    spawn = getattr(bot, "spawn", None)
    if spawn is None:
        from utils import background
        spawn = background.spawn
    spawn(coro, name=name)


# --------------------------------------------------------------------------- #
# Embeddings (gateway, cached by fingerprint)
# --------------------------------------------------------------------------- #

def embed_key(text: str) -> str:
    digest = hashlib.sha256((text or "").strip().casefold().encode("utf-8")).hexdigest()[:32]
    return f"shades:mem:emb:{digest}"


def _pack(vector: Sequence[float]) -> str:
    return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode("ascii")


def _unpack(raw: Any) -> List[float]:
    if isinstance(raw, bytes):
        raw = raw.decode("ascii")
    data = base64.b64decode(raw)
    return list(struct.unpack(f"<{len(data) // 4}f", data))


async def embed(bot, texts: Sequence[str], *, guild_id: Optional[int] = None
                ) -> Optional[List[List[float]]]:
    """One vector per text through ``bot.gateway.ai.embed``, Redis cache first.

    None when the gateway is missing or fails (callers fall back to recency).
    """
    if not texts:
        return []
    redis = getattr(bot, "redis", None)
    out: List[Optional[List[float]]] = [None] * len(texts)
    if redis is not None:
        for i, text in enumerate(texts):
            try:
                cached = await _timed(redis.get(embed_key(text)), 0.5)
                if cached:
                    out[i] = _unpack(cached)
            except Exception:  # noqa: BLE001
                break
    missing = [i for i, v in enumerate(out) if v is None]
    if missing:
        ai = getattr(getattr(bot, "gateway", None), "ai", None)
        if ai is None:
            return None
        try:
            vectors = await _timed(ai.embed([texts[i] for i in missing], model=EMBED_MODEL,
                                            call_type="shades.memory_embed",
                                            metadata={"guild_id": guild_id}),
                                   EMBED_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001
            logger.info("Shades memory embedding failed: %s", type(exc).__name__)
            return None
        for i, vector in zip(missing, vectors or ()):
            out[i] = list(vector)
            if redis is not None:
                try:
                    await _timed(redis.set(embed_key(texts[i]), _pack(vector),
                                           ex=EMBED_CACHE_TTL_S), 0.5)
                except Exception:  # noqa: BLE001
                    pass
    if any(v is None for v in out):
        return None
    return out  # type: ignore[return-value]


async def _embed_note(bot, note_id: str, text: str, guild_id: int) -> None:
    store = repo(bot)
    vectors = await embed(bot, [text], guild_id=guild_id)
    if store is None or not vectors:
        return  # the nightly consolidation retries
    try:
        await store.set_embedding(note_id, vectors[0])
    except Exception as exc:  # noqa: BLE001
        logger.debug("Shades memory embedding store failed: %s", exc)


# --------------------------------------------------------------------------- #
# Write
# --------------------------------------------------------------------------- #

@dataclass
class WriteResult:
    ok: bool
    code: Optional[str] = None
    detail: Optional[str] = None
    note: Optional[Dict[str, Any]] = None
    updated: bool = False


def _parent_id(channel) -> Optional[int]:
    return getattr(channel, "parent_id", None)


def _public(channel) -> bool:
    from shades import confidentiality

    try:
        audience = confidentiality.audiences.get(channel)
    except Exception:  # noqa: BLE001
        return False
    return bool(audience is not None and audience.known and audience.public)


async def _moderate(bot, text: str, *, guild_id: int, user_id: Optional[int]) -> Optional[str]:
    """None when allowed, else ``moderation`` / ``moderation_unavailable`` (fail-closed)."""
    llm = getattr(getattr(bot, "gateway", None), "llm", None)
    if llm is None:
        return "moderation_unavailable"
    try:
        verdict = await llm.moderate(text, guild_id=guild_id, user_id=user_id,
                                     feature="shades.memory_write")
    except Exception as exc:  # noqa: BLE001
        logger.info("Shades memory moderation failed (%s)", type(exc).__name__)
        return "moderation_unavailable"
    return "moderation" if getattr(verdict, "flagged", False) else None


async def write(bot, *, guild, channel, author_id: int, draft: Draft, shade_id: str,
                other_names: Sequence[str] = (), message_id: Optional[int] = None,
                source: str = "action") -> WriteResult:
    """Validate and store one note. Member notes are always about ``author_id``."""
    store = repo(bot)
    if store is None or guild is None or channel is None:
        return WriteResult(False, "failed")
    settings = _settings(bot, guild.id)
    memory = _memory(settings)
    if settings is None or memory is None:
        return WriteResult(False, "disabled")
    checked = validate(draft, other_names=other_names)
    if isinstance(checked, Refusal):
        return WriteResult(False, checked.code, checked.detail)
    assert isinstance(checked, Checked)
    if (checked.level == "guild" and not memory.guild) or (
            checked.level == "channel" and not memory.channel):
        return WriteResult(False, "disabled")
    if settings.is_blind(channel.id, _parent_id(channel)):
        return WriteResult(False, "disabled")  # never a source of anything (§8.8)
    if checked.level == "member":
        from shades import privacy
        if await privacy.is_opted_out(author_id, guild.id, bot=bot):
            return WriteResult(False, "opted_out")  # RL-16
    moderation = await _moderate(bot, f"{checked.key}: {checked.value}", guild_id=guild.id,
                                 user_id=author_id)
    if moderation:
        return WriteResult(False, moderation)
    # External guardrails (P2-16, PLAN §8.9 point 4): a note that looks like a
    # disguised instruction is refused (active mode); a failed configured
    # detector refuses too (restricted: no memory write), in both modes.
    from shades import guardrails
    if await guardrails.refusal(bot, f"{checked.key}: {checked.value}", "memory_write",
                                guild_id=guild.id, user_id=author_id):
        return WriteResult(False, "guard")

    # A thread's channel note belongs to its parent channel.
    subject_id = {"member": author_id, "guild": guild.id,
                  "channel": _parent_id(channel) or channel.id}[checked.level]
    subject_type = SUBJECT_TYPE[checked.level]
    try:
        exists = await _timed(store.has_key(checked.level, subject_type, subject_id, guild.id,
                                            checked.key))
        if not exists:
            count = await _timed(store.count_subject(checked.level, subject_type, subject_id,
                                                     guild.id))
            if count >= MAX_PER_SUBJECT[checked.level]:
                return WriteResult(False, "cap")
        public = _public(channel)
        scope = None
        if checked.level == "member":
            scope = await _timed(store.get_scope(author_id))
        visibility = (scopes.effective_visibility(scope, scopes.export_cap(settings), public)
                      if checked.level == "member" else "origin_guild")
        ttl = TTL_DAYS.get(checked.level)
        expires = (datetime.now(timezone.utc) + timedelta(days=ttl)) if ttl else None
        row = await _timed(store.upsert(
            id=new_id(), level=checked.level, subject_type=subject_type, subject_id=subject_id,
            category=checked.category, key=checked.key, value=checked.value,
            confidence=checked.confidence, guild_id=guild.id, channel_id=channel.id,
            shade_id=shade_id, message_id=message_id, public_channel=public,
            visibility=visibility, author_id=author_id, source=source, expires_at=expires))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades memory write failed in %s: %s", guild.id, exc)
        return WriteResult(False, "failed")
    _spawn(bot, _embed_note(bot, row["id"], f"{checked.key} {checked.value}", guild.id),
           name=f"shades-mem-embed-{row['id']}")
    return WriteResult(True, note=row, updated=not row.get("inserted", True))


async def forget(bot, *, guild, channel, user_id: int, level: str, key: str) -> int:
    """Delete the ``key`` note(s): the requester's own (every server), or this
    server's / channel's. Permissions are checked by the action."""
    from shades.memory.schema import normalize_key

    store = repo(bot)
    norm = normalize_key(key)
    if store is None or not norm:
        return 0
    if level == "member":
        return await _timed(store.delete_key(level="member", subject_type="user",
                                             subject_id=user_id, key=norm))
    if level == "guild":
        return await _timed(store.delete_key(level="guild", subject_type="guild",
                                             subject_id=guild.id, key=norm, guild_id=guild.id))
    subject = _parent_id(channel) or channel.id
    return await _timed(store.delete_key(level="channel", subject_type="channel",
                                         subject_id=subject, key=norm, guild_id=guild.id))


# --------------------------------------------------------------------------- #
# Recall
# --------------------------------------------------------------------------- #

LocalFilter = Callable[[List[ContextChunk]], List[ContextChunk]]


def _origin_state(bot, note: Note) -> Tuple[Optional[str], bool]:
    """(origin server cap now, origin channel public now) for a note of another server."""
    settings = _settings(bot, note.guild_id)
    if settings is None:
        return None, False  # unknown config: nothing leaves that server
    channel = None
    get_channel = getattr(bot, "get_channel", None)
    if callable(get_channel) and note.channel_id:
        channel = get_channel(note.channel_id)
    if channel is None:
        return scopes.export_cap(settings), False
    parent = _parent_id(channel)
    if settings.is_blind(channel.id, parent) or settings.is_confidential(channel.id, parent):
        return scopes.export_cap(settings), False
    return scopes.export_cap(settings), _public(channel)


async def usable_notes(bot, *, guild, channel, requester_id: int, shade_id: str,
                       local_filter: Optional[LocalFilter] = None) -> List[Note]:
    """Every note this turn may use (unranked). Never raises: [] on any failure."""
    store = repo(bot)
    if store is None or guild is None or channel is None:
        return []
    settings = _settings(bot, guild.id)
    memory = _memory(settings)
    if settings is None or memory is None:
        return []
    parent = _parent_id(channel)
    try:
        rows = await _timed(store.candidates(user_id=requester_id, guild_id=guild.id,
                                             channel_ids=(channel.id, parent),
                                             limit=retrieve.MAX_CANDIDATES))
    except Exception as exc:  # noqa: BLE001
        logger.info("Shades memory recall failed in %s: %s", guild.id, exc)
        return []
    local: List[Note] = []
    foreign: List[Note] = []
    for row in rows:
        try:
            note = Note.from_row(row)
        except Exception:  # noqa: BLE001 - a malformed row is skipped
            continue
        if note.guild_id == guild.id:
            cap, public = None, False
        else:
            cap, public = _origin_state(bot, note)
        if not scopes.usable_here(note, guild_id=guild.id, channel_id=channel.id,
                                  parent_id=parent, shade_id=shade_id,
                                  requester_id=requester_id, origin_cap=cap,
                                  origin_public_now=public, memory_guild=memory.guild,
                                  memory_channel=memory.channel):
            continue
        (local if note.guild_id == guild.id else foreign).append(note)
    if local and local_filter is not None:
        chunks = retrieve.to_chunks(local, max_tokens=10 ** 9)
        kept_ids = {id(c) for c in local_filter(chunks)}
        local = [n for n, c in zip(local, chunks) if id(c) in kept_ids]
    elif local_filter is None:
        local = []  # no confidentiality check possible: nothing from this server
    return local + foreign


async def recall(bot, *, guild, channel, requester_id: int, request_text: str,
                 max_tokens: int, shade_id: str,
                 local_filter: Optional[LocalFilter] = None) -> List[ContextChunk]:
    """The memory chunks of one turn, within ``max_tokens``. Never raises."""
    if max_tokens <= 0:
        return []
    try:
        notes = await usable_notes(bot, guild=guild, channel=channel,
                                   requester_id=requester_id, shade_id=shade_id,
                                   local_filter=local_filter)
        if not notes:
            return []
        query = None
        if len(retrieve.dedupe(notes)) > retrieve.MAX_NOTES and (request_text or "").strip():
            vectors = await embed(bot, [request_text[:1000]], guild_id=guild.id)
            query = vectors[0] if vectors else None
        picked = retrieve.select(notes, query)
        return retrieve.to_chunks(picked, max_tokens)
    except Exception as exc:  # noqa: BLE001 - memory is never worth a failed turn
        logger.info("Shades memory recall error: %s", exc)
        return []


# --------------------------------------------------------------------------- #
# Scope, erasure, departures, consolidation
# --------------------------------------------------------------------------- #

async def get_scope(bot, user_id: int) -> Optional[str]:
    """The member's scope (default when none stored), None when unreadable."""
    store = repo(bot)
    if store is None:
        return None
    try:
        return scopes.member_scope(await _timed(store.get_scope(user_id)))
    except Exception:  # noqa: BLE001
        return None


async def set_scope(bot, user_id: int, scope: str) -> bool:
    from shades.memory.schema import VISIBILITIES

    store = repo(bot)
    if store is None or scope not in VISIBILITIES:
        return False
    try:
        await _timed(store.set_scope(user_id, scope))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades memory scope write failed: %s", exc)
        return False


ERASE_BATCHES = 20


async def erase_user(bot, user_id: int) -> Dict[str, int]:
    """The ``memory`` eraser of ``shades.privacy.erase_my_data`` (PLAN §9.7)."""
    store = repo(bot)
    if store is None:
        return {}
    notes = 0
    for _ in range(ERASE_BATCHES):
        deleted = await store.delete_user_notes(user_id)
        notes += deleted
        if deleted < 5000:
            break
    else:
        raise RuntimeError("memory erasure incomplete")  # privacy marks it partial
    authored = await store.forget_author(user_id)
    await store.delete_scope(user_id)
    return {"notes": notes, "authored": authored}


def register() -> None:
    from shades import privacy

    privacy.register_eraser("memory", erase_user)


async def member_left(bot, guild_id: int, user_id: int) -> None:
    store = repo(bot)
    if store is None:
        return
    try:
        await _timed(store.set_departed(user_id, guild_id, DEPARTED_TTL_DAYS))
    except Exception as exc:  # noqa: BLE001
        logger.debug("Shades memory departure failed: %s", exc)


async def member_returned(bot, guild_id: int, user_id: int) -> None:
    store = repo(bot)
    if store is None:
        return
    try:
        await _timed(store.set_returned(user_id, guild_id, TTL_DAYS["member"]))
    except Exception as exc:  # noqa: BLE001
        logger.debug("Shades memory return failed: %s", exc)


async def consolidate(bot) -> Dict[str, int]:
    """Nightly batch (PLAN §14.2): no LLM call, only bounded database work + embeddings."""
    store = repo(bot)
    out = {"expired": 0, "trimmed": 0, "embedded": 0}
    if store is None:
        return out
    for _ in range(NIGHT_DELETE_BATCHES):
        deleted = await store.delete_expired()
        out["expired"] += deleted
        if deleted < 5000:
            break
    for level, cap in MAX_PER_SUBJECT.items():
        out["trimmed"] += await store.trim_over_cap(level, cap)
    while out["embedded"] < NIGHT_EMBED_MAX:
        rows = await store.missing_embeddings(NIGHT_EMBED_BATCH)
        if not rows:
            break
        vectors = await embed(bot, [f"{r['key']} {r['value']}" for r in rows])
        if not vectors:
            break
        for row, vector in zip(rows, vectors):
            await store.set_embedding(row["id"], vector)
        out["embedded"] += len(rows)
        if len(rows) < NIGHT_EMBED_BATCH:
            break
    return out


async def export(bot, user_id: int) -> Optional[Dict[str, Any]]:
    """Everything about ``user_id`` as JSON (RGPD access right), or None on failure."""
    store = repo(bot)
    if store is None:
        return None
    try:
        rows = await _timed(store.for_user(user_id, limit=1000), 5.0)
        scope = await _timed(store.get_scope(user_id))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades memory export failed: %s", exc)
        return None
    return {"user_id": str(user_id), "scope": scopes.member_scope(scope),
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "notes": [Note.from_row(r).export() for r in rows]}
