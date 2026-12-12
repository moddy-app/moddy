"""Discord archive of expired Shades conversations (PLAN §9.6, P2-20).

Imported lazily by ``shades/retention.py`` (only when an archive webhook is
configured) and by the ``archives`` eraser of ``shades/privacy.py``.

Flow of one retention pass (:func:`archive_due`):

1. read the due turns (``repo.archivable_turns``: unflagged turns past their
   ``expires_at``, flagged turns past ``SHADES_FLAGGED_RETENTION_DAYS``, so a
   flagged turn is archived only once the team had its time to handle it);
2. group them by conversation, then by conversation type (the ``kind`` of its
   first turn), and pack each type into files of at most :data:`MAX_FILE_BYTES`
   after compression, never cutting a conversation;
3. post each file through the type's webhook (one file = one message), write
   the index (one row per user × conversation × message, plus a user-0 marker
   per conversation), then delete the archived turns. A failed post deletes
   nothing: the next pass retries. Turns erased while the file was in flight
   are removed from the file at once (:func:`rewrite`).

Past :data:`CAP_HOURS` after a turn became due, it is deleted anyway, without
archive, and the team is alerted (privacy wins over debugging).

Destinations are team-owned channels; their webhook URLs come from the
environment (``SHADES_ARCHIVE_WEBHOOK_<KIND>``, ``SHADES_ARCHIVE_WEBHOOK_DEFAULT``).
With none set the archive is off and retention keeps deleting (P1-07).

The archive holds what the model really received, its output and the verdicts,
plus the ids needed to index it; never more.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger("moddy.shades.archive")

KINDS = ("reply", "initiative", "wakeup", "event", "trigger")
ENV_PREFIX = "SHADES_ARCHIVE_WEBHOOK_"
DEFAULT_ENV = ENV_PREFIX + "DEFAULT"

#: Discord upload limit the brief fixes: 8 MiB after compression.
MAX_FILE_BYTES = 8 * 1024 * 1024
#: Hours after a turn became due before it is deleted without archive.
CAP_HOURS = 72.0
CONVERSATIONS_PER_BATCH = 200
TURNS_PER_BATCH = 2000
MAX_BATCHES = 5
ERASE_ROUNDS = 5
FORMAT_VERSION = 1
SEND_TIMEOUT = 60
USERNAME = "Moddy • Shades Archives"

#: Per archive message: [lock, users]. Every rewrite / deletion of one
#: message is serialised (two erasures on one file must not both republish).
_locks: Dict[int, list] = {}


# --------------------------------------------------------------------- config

def webhook_urls() -> Dict[str, str]:
    """kind -> webhook URL, for every kind with a destination."""
    default = os.environ.get(DEFAULT_ENV, "").strip()
    urls = {}
    for kind in KINDS:
        url = os.environ.get(ENV_PREFIX + kind.upper(), "").strip() or default
        if url:
            urls[kind] = url
    return urls


def enabled() -> bool:
    return bool(webhook_urls())


def retention_days() -> float:
    """Days an archive message is kept on Discord (``SHADES_ARCHIVE_RETENTION_DAYS``,
    180 by default, 0 = keep). Most restrictive reading, to validate (§19)."""
    try:
        value = float(os.environ.get("SHADES_ARCHIVE_RETENTION_DAYS", 180))
    except ValueError:
        return 180.0
    return max(value, 0.0)


# ------------------------------------------------------------------ pure core

def _decode(blob: Any) -> Any:
    if blob is None:
        return None
    if isinstance(blob, (bytes, bytearray, memoryview)):
        try:
            blob = bytes(blob).decode("utf-8")
        except UnicodeDecodeError:
            return None
    if isinstance(blob, str):
        try:
            return json.loads(blob)
        except ValueError:
            return blob
    return blob


def _iso(value: Any) -> Optional[str]:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    return None if value is None else str(value)


def entry(turn: Dict[str, Any]) -> Dict[str, Any]:
    """What is archived of one turn: ids, input received, output, verdicts."""
    return {
        "id": int(turn["id"]),
        "guild_id": turn.get("guild_id"),
        "channel_id": turn.get("channel_id"),
        "conversation_id": str(turn.get("conversation_id") or ""),
        "chapter": turn.get("chapter"),
        "turn_index": turn.get("turn_index"),
        "kind": turn.get("kind"),
        "outcome": turn.get("outcome"),
        "shade_id": turn.get("shade_id"),
        "requester_id": turn.get("requester_id"),
        "participants": sorted({int(p) for p in (turn.get("participants") or ())}),
        "model": turn.get("model"),
        "prompt_version": turn.get("prompt_version"),
        "flagged": bool(turn.get("flagged")),
        "flag_reason": turn.get("flag_reason"),
        "created_at": _iso(turn.get("created_at")),
        "input": _decode(turn.get("input")),
        "output": _decode(turn.get("output")),
        "verdicts": _decode(turn.get("verdicts")),
    }


def group(turns: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Archived entries grouped by conversation, in first-seen order."""
    convs: Dict[str, Dict[str, Any]] = {}
    for turn in turns:
        item = entry(turn)
        conv = convs.setdefault(item["conversation_id"], {
            "conversation_id": item["conversation_id"], "guild_id": item["guild_id"],
            "channel_id": item["channel_id"], "kind": item["kind"] or "reply", "turns": []})
        conv["turns"].append(item)
    return list(convs.values())


def turn_users(item: Dict[str, Any]) -> Set[int]:
    users = {int(p) for p in item.get("participants") or ()}
    if item.get("requester_id"):
        users.add(int(item["requester_id"]))
    users.discard(0)
    return users


def conversation_users(conv: Dict[str, Any]) -> Set[int]:
    users: Set[int] = set()
    for item in conv.get("turns", ()):
        users |= turn_users(item)
    return users


def _document(kind: str, convs: List[Dict[str, Any]]) -> bytes:
    doc = {"version": FORMAT_VERSION, "kind": kind, "conversations": convs}
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")


def _compress(raw: bytes) -> Tuple[bytes, str]:
    from utils.compression import compress

    return compress(raw)


def pack(kind: str, convs: List[Dict[str, Any]], max_bytes: int = MAX_FILE_BYTES
         ) -> Tuple[List[Tuple[bytes, str, List[Dict[str, Any]]]], List[Dict[str, Any]]]:
    """Files of whole conversations, each ≤ ``max_bytes`` compressed.

    Returns ``(files, oversize)``: ``files`` = ``(payload, codec, convs)``;
    ``oversize`` = conversations too large alone (never split). CPU bound:
    run it in a thread.
    """
    files: List[Tuple[bytes, str, List[Dict[str, Any]]]] = []
    oversize: List[Dict[str, Any]] = []

    def emit(chunk: List[Dict[str, Any]]) -> None:
        if not chunk:
            return
        payload, codec = _compress(_document(kind, chunk))
        if len(payload) <= max_bytes:
            files.append((payload, codec, chunk))
        elif len(chunk) == 1:
            oversize.append(chunk[0])
        else:  # the estimate was off: split in two, still never inside one
            half = len(chunk) // 2
            emit(chunk[:half])
            emit(chunk[half:])

    # zlib level 1 per conversation over-estimates the final compressed size
    # of a file (zstd 19 / zlib 9 on the concatenation), cheaply.
    current: List[Dict[str, Any]] = []
    size = 0
    for conv in convs:
        estimate = len(zlib.compress(_document(kind, [conv]), 1))
        if current and size + estimate > max_bytes:
            emit(current)
            current, size = [], 0
        current.append(conv)
        size += estimate
    emit(current)
    return files, oversize


def strip(doc: Dict[str, Any], drop: Callable[[Dict[str, Any]], bool]) -> Tuple[Dict[str, Any], bool]:
    """Remove every turn for which ``drop`` is true (whole turns, never a
    rewritten prompt, as for the database: P1-07), and conversations left
    empty. Returns ``(doc, changed)``."""
    changed = False
    convs = []
    for conv in doc.get("conversations") or ():
        kept = [item for item in conv.get("turns") or () if not drop(item)]
        if len(kept) != len(conv.get("turns") or ()):
            changed = True
        if kept:
            convs.append({**conv, "turns": kept})
    return {**doc, "conversations": convs}, changed


def index_rows(convs: List[Dict[str, Any]], *, message_id: int, channel_id: int,
               kind: str, archived_at: Any = None) -> List[Dict[str, Any]]:
    rows = []
    for conv in convs:
        base = dict(message_id=message_id, channel_id=channel_id, kind=kind,
                    conversation_id=conv["conversation_id"], guild_id=conv.get("guild_id"),
                    archived_at=archived_at)
        rows.append({**base, "user_id": 0})  # marker: archive retention finds every message
        rows.extend({**base, "user_id": uid} for uid in sorted(conversation_users(conv)))
    return rows


def filename(kind: str, codec: str, n: int = 0) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"shades-{kind}-{stamp}-{n}.json.{codec}"


def codec_of(name: str) -> str:
    return name.rsplit(".", 1)[-1]


# ------------------------------------------------------------------ transport

class GoneError(Exception):
    """The archive message no longer exists on Discord."""


class WebhookTransport:
    """Team archive channels through their webhooks (``discord.Webhook``)."""

    def __init__(self, urls: Dict[str, str], session):
        self._urls = urls
        self._session = session

    def has(self, kind: str) -> bool:
        return kind in self._urls

    def _hook(self, kind: str):
        import discord

        return discord.Webhook.from_url(self._urls[kind], session=self._session)

    async def send(self, kind: str, name: str, payload: bytes) -> Tuple[int, int]:
        import discord

        message = await asyncio.wait_for(self._hook(kind).send(
            file=discord.File(io.BytesIO(payload), filename=name), username=USERNAME,
            allowed_mentions=discord.AllowedMentions.none(), wait=True), timeout=SEND_TIMEOUT)
        return int(message.id), int(message.channel.id)

    async def fetch(self, kind: str, message_id: int) -> Tuple[str, bytes]:
        import discord

        try:
            message = await asyncio.wait_for(self._hook(kind).fetch_message(message_id),
                                             timeout=SEND_TIMEOUT)
        except discord.NotFound as exc:
            raise GoneError(message_id) from exc
        if not message.attachments:
            raise GoneError(message_id)
        attachment = message.attachments[0]
        async with self._session.get(attachment.url) as response:
            response.raise_for_status()
            return attachment.filename, await response.read()

    async def delete(self, kind: str, message_id: int) -> None:
        import discord

        try:
            await asyncio.wait_for(self._hook(kind).delete_message(message_id),
                                   timeout=SEND_TIMEOUT)
        except discord.NotFound:
            return  # already gone: the goal is reached


class _Session:
    """``async with`` giving a transport (one aiohttp session per pass)."""

    def __init__(self, transport=None):
        self._given = transport
        self._session = None

    async def __aenter__(self):
        if self._given is not None:
            return self._given
        import aiohttp

        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120))
        return WebhookTransport(webhook_urls(), self._session)

    async def __aexit__(self, *exc):
        if self._session is not None:
            await self._session.close()


class _lock:
    """``async with _lock(message_id)``: one holder per message, entry freed
    when nobody waits any more (bounded)."""

    def __init__(self, message_id: int):
        self._id = message_id

    async def __aenter__(self):
        slot = _locks.setdefault(self._id, [asyncio.Lock(), 0])
        slot[1] += 1
        self._slot = slot
        await slot[0].acquire()

    async def __aexit__(self, *exc):
        slot = self._slot
        slot[0].release()
        slot[1] -= 1
        if slot[1] <= 0 and _locks.get(self._id) is slot:
            _locks.pop(self._id, None)


# -------------------------------------------------------------------- rewrite

async def rewrite(repo, transport, *, message_id: int, kind: str,
                  drop: Callable[[Dict[str, Any]], bool]) -> str:
    """Remove the turns matching ``drop`` from one archive message.

    Download, decompress, strip, recompress, republish, switch **every** index
    row of the old message to the new one, delete the old message. A file left
    with nothing useful is deleted without being republished. Returns
    ``"unchanged" | "rewritten" | "deleted" | "gone"``. Raises on failure (the
    caller counts the erasure incomplete; nothing is lost).
    """
    async with _lock(message_id):
        old_rows = await repo.archive_index_for_message(message_id)
        if not old_rows:
            return "gone"  # already rewritten by a concurrent request
        try:
            name, payload = await transport.fetch(kind, message_id)
        except GoneError:
            await repo.replace_archive_message(message_id, ())
            return "gone"
        from utils.compression import decompress

        doc = json.loads(await asyncio.to_thread(decompress, payload, codec_of(name)))
        doc, changed = strip(doc, drop)
        since = min((r["archived_at"] for r in old_rows if r.get("archived_at")), default=None)
        if not changed:
            # Resync the index (a stale row would send every later
            # erasure here again).
            await repo.replace_archive_message(message_id, index_rows(
                doc["conversations"], message_id=message_id,
                channel_id=int(old_rows[0]["channel_id"]), kind=kind, archived_at=since))
            return "unchanged"
        if not doc["conversations"]:
            await transport.delete(kind, message_id)
            await repo.replace_archive_message(message_id, ())
            return "deleted"
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        new_payload, codec = await asyncio.to_thread(_compress, raw)
        new_id, channel_id = await transport.send(kind, filename(kind, codec), new_payload)
        await repo.replace_archive_message(message_id, index_rows(
            doc["conversations"], message_id=new_id, channel_id=channel_id, kind=kind,
            archived_at=since))
        try:
            await transport.delete(kind, message_id)
        except Exception:
            # Keep the old message findable so a retry deletes it.
            await repo.add_archive_index(old_rows)
            raise
        return "rewritten"


# --------------------------------------------------------------- retention

@dataclass
class ArchiveResult:
    archived: int = 0
    files: int = 0
    failed: int = 0
    unarchived: int = 0      # no destination for that type: deleted, as in part 1
    oversize: int = 0        # one conversation > 8 MiB compressed: deleted + alert
    overdue: int = 0         # past the 72 h cap: deleted + alert
    expired_messages: int = 0
    errors: List[str] = field(default_factory=list)

    @property
    def removed(self) -> int:
        return self.archived + self.unarchived + self.oversize + self.overdue

    def as_dict(self) -> Dict[str, int]:
        return dict(archived=self.archived, files=self.files, failed=self.failed,
                    unarchived=self.unarchived, oversize=self.oversize, overdue=self.overdue,
                    expired_messages=self.expired_messages)


def _ids(convs: Iterable[Dict[str, Any]]) -> List[int]:
    return [item["id"] for conv in convs for item in conv["turns"]]


async def _post(repo, transport, kind: str, payload: bytes, codec: str,
                convs: List[Dict[str, Any]], n: int, result: ArchiveResult) -> bool:
    ids = _ids(convs)
    try:
        message_id, channel_id = await transport.send(kind, filename(kind, codec, n), payload)
    except Exception as exc:  # noqa: BLE001 - nothing deleted, retried next pass
        result.failed += len(ids)
        result.errors.append(f"send {kind}: {type(exc).__name__}")
        return False
    try:
        await repo.add_archive_index(index_rows(convs, message_id=message_id,
                                                channel_id=channel_id, kind=kind))
    except Exception as exc:  # noqa: BLE001 - an unindexed archive must not stay
        result.failed += len(ids)
        result.errors.append(f"index {kind}: {type(exc).__name__}")
        try:
            await transport.delete(kind, message_id)
        except Exception:  # noqa: BLE001
            logger.warning("Shades archive: unindexed message %s left in %s", message_id, kind)
        return False
    deleted = set(await repo.delete_turns(ids))
    result.archived += len(deleted)
    result.files += 1
    missing = set(ids) - deleted
    if missing:  # erased while in flight: take them out of the file now
        await rewrite(repo, transport, message_id=message_id, kind=kind,
                      drop=lambda item: item["id"] in missing)
    return True


async def archive_due(bot, repo, *, flagged_age_days: float, transport=None) -> ArchiveResult:
    """One retention pass: archive → check the post → delete; then the 72 h cap
    and the archive retention. Every step is guarded (rule 13)."""
    result = ArchiveResult()
    async with _Session(transport) as tr:
        for _ in range(MAX_BATCHES):
            try:
                turns = await repo.archivable_turns(flagged_age_days=flagged_age_days,
                                                    conversations=CONVERSATIONS_PER_BATCH,
                                                    limit=TURNS_PER_BATCH)
            except Exception as exc:  # noqa: BLE001
                result.errors.append(f"read: {type(exc).__name__}")
                break
            if not turns:
                break
            convs = group(turns)
            if len(turns) >= TURNS_PER_BATCH and len(convs) > 1:
                convs = convs[:-1]  # possibly cut by the LIMIT: next pass
            ok = await _archive_batch(bot, repo, tr, convs, result)
            if not ok or len(turns) < TURNS_PER_BATCH:
                break  # a failure retries next pass, never in a tight loop
        await _cap(bot, repo, flagged_age_days, result)
        await _expire_archives(repo, tr, result)
    if result.errors:
        logger.warning("Shades archive pass errors: %s", result.errors[:5])
    return result


async def _archive_batch(bot, repo, tr, convs, result: ArchiveResult) -> bool:
    by_kind: Dict[str, List[Dict[str, Any]]] = {}
    for conv in convs:
        by_kind.setdefault(conv["kind"] if conv["kind"] in KINDS else "reply", []).append(conv)
    ok = True
    for kind, kconvs in by_kind.items():
        try:
            if not tr.has(kind):
                result.unarchived += len(await repo.delete_turns(_ids(kconvs)))
                continue
            files, oversize = await asyncio.to_thread(pack, kind, kconvs)
            if oversize:
                result.oversize += len(await repo.delete_turns(_ids(oversize)))
                await _alert(bot, "Shades archive: conversation too large",
                             [f"**Type:** `{kind}`", f"**Conversations:** `{len(oversize)}`",
                              "Deleted without archive (one conversation > 8 MiB compressed)."])
            for n, (payload, codec, fconvs) in enumerate(files):
                ok = await _post(repo, tr, kind, payload, codec, fconvs, n, result) and ok
        except Exception as exc:  # noqa: BLE001 - one type never stops the others
            ok = False
            result.errors.append(f"{kind}: {type(exc).__name__}")
    return ok


async def _cap(bot, repo, flagged_age_days: float, result: ArchiveResult) -> None:
    try:
        for _ in range(MAX_BATCHES):
            n = int(await repo.delete_overdue_turns(flagged_age_days=flagged_age_days,
                                                    cap_hours=CAP_HOURS, limit=1000) or 0)
            result.overdue += n
            if n < 1000:
                break
    except Exception as exc:  # noqa: BLE001
        result.errors.append(f"cap: {type(exc).__name__}")
    if result.overdue:
        await _alert(bot, "Shades archive: turns deleted without archive",
                     [f"**Turns:** `{result.overdue}`",
                      f"Not archived {int(CAP_HOURS)} h after expiry: deleted anyway (privacy first)."])


async def _expire_archives(repo, tr, result: ArchiveResult) -> None:
    days = retention_days()
    if days <= 0:
        return
    try:
        messages = await repo.expired_archive_messages(days, limit=100)
    except Exception as exc:  # noqa: BLE001
        result.errors.append(f"expire read: {type(exc).__name__}")
        return
    for msg in messages:
        try:
            if not tr.has(msg["kind"]):
                continue
            async with _lock(int(msg["message_id"])):
                await tr.delete(msg["kind"], int(msg["message_id"]))
                await repo.replace_archive_message(int(msg["message_id"]), ())
            result.expired_messages += 1
        except Exception as exc:  # noqa: BLE001 - retried next pass
            result.errors.append(f"expire: {type(exc).__name__}")


async def _alert(bot, title: str, lines: List[str]) -> None:
    tech = getattr(bot, "tech_logger", None)
    if tech is None or not hasattr(tech, "log_shades_error"):
        return
    try:
        await tech.log_shades_error(title, lines)
    except Exception:  # noqa: BLE001
        logger.debug("Shades archive alert failed", exc_info=True)


# -------------------------------------------------------------------- erasure

async def erase_user(bot, user_id: int, *, transport=None) -> Dict[str, int]:
    """``privacy.erase_my_data`` extension: every archive message indexed for
    ``user_id`` is rewritten without their turns, or deleted. Raises when a
    message could not be handled (the erasure is then reported incomplete and
    the index still points to it, so a new request finishes it)."""
    repo = getattr(getattr(bot, "db", None), "shades", None)
    if repo is None or not hasattr(repo, "archive_messages_for_user"):
        return {}
    messages = await repo.archive_messages_for_user(user_id)
    out = {"archives_rewritten": 0, "archives_deleted": 0}
    if not messages:
        return out
    uid = int(user_id)
    failed: Set[int] = set()
    async with _Session(transport) as tr:
        # A concurrent rewrite (another member's erasure) may move a file to a
        # new message after the lookup: look again until the index is clean.
        for _ in range(ERASE_ROUNDS):
            for msg in messages:
                kind = msg["kind"]
                mid = int(msg["message_id"])
                try:
                    if not tr.has(kind):
                        raise RuntimeError(f"no archive webhook for {kind}")
                    status = await rewrite(repo, tr, message_id=mid, kind=kind,
                                           drop=lambda item: uid in turn_users(item))
                except Exception as exc:  # noqa: BLE001 - next message, then report
                    failed.add(mid)
                    logger.warning("Shades archive erasure failed for message %s: %s",
                                   mid, type(exc).__name__)
                    continue
                if status == "rewritten":
                    out["archives_rewritten"] += 1
                elif status == "deleted":
                    out["archives_deleted"] += 1
            messages = [m for m in await repo.archive_messages_for_user(user_id)
                        if int(m["message_id"]) not in failed]
            if not messages:
                break
    if failed or messages:
        raise RuntimeError(f"{len(failed) + len(messages)} archive message(s) not erased")
    return out
