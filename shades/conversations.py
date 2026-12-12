"""Conversations: which one a message belongs to, attention, sleep, resume,
chapters, busy channels (PLAN §4.6). No AI, no SQL, nothing in Python memory.

Two layers:

- a **pure core** (:func:`decide`, :func:`is_asleep`, :func:`start_or_resume_in`,
  …) working on :class:`Conversation` objects with an injected clock;
- a **thin Redis store** (:func:`attach`, :func:`start_or_resume`,
  :func:`record_shade_message`, :func:`put_to_sleep`, :func:`on_reaction`,
  turn lock and pending list) that loads, applies the core, and saves with an
  expiry.

Redis layout (every key expires):

- ``shades:conv:{channel_id}`` — SET of the channel's conversation ids;
- ``shades:conv:{channel_id}:{conv_id}`` — the conversation, JSON (``"v": 1``);
- ``shades:busy:{channel_id}`` — present while the channel is in busy mode;
- ``shades:lock:{key}`` / ``shades:pending:{key}`` — one turn at a time per
  conversation, and the messages that arrived during it.

A conversation **starts when the shade speaks** (:func:`start_or_resume`,
called by the turn before sending, P1-05), never on a wake-up. Before that,
messages are channel context only.

"In doubt, close": every duration is short by default and lives in one frozen
:class:`ConversationSettings` (env ``SHADES_CONV_<FIELD>``) so the observation
mode (P1-09) can calibrate them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field, fields
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence, Tuple

from shades.wake import VOCATIVES, fold

logger = logging.getLogger("moddy.shades.conversations")

FORMAT_VERSION = 1
REDIS_TIMEOUT = 1.0

Addressed = Literal["yes", "maybe", "no"]


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class ConversationSettings:
    """Starting points (PLAN §4.6), to be calibrated in observation mode."""

    attention_s: float = 120.0            # a participant's attention
    busy_attention_s: float = 30.0        # … in a busy channel
    sleep_after_s: float = 900.0          # no attentive participant, no activity
    resume_within_s: float = 3600.0       # asleep for less than this → resumed
    chapter_max_turns: int = 30           # shade turns per chapter
    chapter_max_age_s: float = 7200.0     # chapter duration
    busy_enter_per_min: int = 20          # messages / minute to enter busy mode
    busy_exit_per_min: int = 12           # … and to leave it (hysteresis)
    busy_ttl_s: int = 180
    max_conversations_per_channel: int = 8
    shade_ids_max: int = 20
    message_ids_max: int = 60
    transcript_max: int = 20              # verbatim entries kept in the conversation
    entry_max_chars: int = 500            # each verbatim entry, truncated
    fold_batch: int = 6                   # messages folded into the summary at once
    fold_queue_max: int = 18              # waiting to be folded (oldest dropped beyond)
    summary_max_chars: int = 1000         # fits the 300-token summary share
    closer_max_words: int = 6
    lock_ms: int = 60_000                 # longest turn + margin
    pending_max: int = 20
    batch_window_s: float = 1.5           # wait after a wake-up before the turn (§14.2)

    @property
    def conversation_ttl_s(self) -> int:
        return int(self.sleep_after_s + self.resume_within_s + 60)

    @classmethod
    def from_env(cls, environ: Optional[Dict[str, str]] = None) -> "ConversationSettings":
        environ = os.environ if environ is None else environ
        values = {}
        for f in fields(cls):
            raw = environ.get(f"SHADES_CONV_{f.name.upper()}")
            if raw is None or raw == "":
                continue
            try:
                values[f.name] = int(raw) if f.type in ("int", int) else float(raw)
            except ValueError:
                logger.warning("Ignoring invalid SHADES_CONV_%s=%r", f.name.upper(), raw)
        return cls(**values)


@lru_cache(maxsize=1)
def default_settings() -> ConversationSettings:
    return ConversationSettings.from_env()


# --------------------------------------------------------------------------- #
# Model
# --------------------------------------------------------------------------- #

@dataclass
class Participant:
    user_id: int
    last_message_at: float
    attentive_until: float = 0.0

    def attentive(self, now: float, settings: ConversationSettings, busy: bool = False) -> bool:
        until = self.attentive_until
        if busy:  # the attention started at until - attention_s; shorten it
            until = min(until, until - settings.attention_s + settings.busy_attention_s)
        return until > now


@dataclass
class TranscriptEntry:
    message_id: int
    author_id: int
    kind: Literal["member", "shade"]
    text: str
    at: float
    origin_channel_id: int


@dataclass
class Conversation:
    id: str
    guild_id: int
    channel_id: int
    chapter: int = 1
    participants: Dict[int, Participant] = field(default_factory=dict)
    shade_message_ids: List[int] = field(default_factory=list)
    message_ids: List[int] = field(default_factory=list)
    summary: str = ""
    turn_count: int = 0
    started_at: float = 0.0
    last_activity_at: float = 0.0
    asleep_at: Optional[float] = None
    # Additions to the brief's model (see the P1-04 session log):
    transcript: List[TranscriptEntry] = field(default_factory=list)  # verbatim window
    fold_queue: List[TranscriptEntry] = field(default_factory=list)  # to fold into summary
    silenced: bool = False   # CR-08: asked to stop; nothing is resumed implicitly

    # -- serialisation ------------------------------------------------------
    def to_json(self) -> str:
        data = asdict(self)
        data["participants"] = [asdict(p) for p in self.participants.values()]
        data["v"] = FORMAT_VERSION
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> "Conversation":
        data = json.loads(raw)
        data.pop("v", None)
        data["participants"] = {int(p["user_id"]): Participant(**p)
                                for p in data.get("participants") or ()}
        data["transcript"] = [TranscriptEntry(**e) for e in data.get("transcript") or ()]
        data["fold_queue"] = [TranscriptEntry(**e) for e in data.get("fold_queue") or ()]
        return cls(**data)

    # -- helpers ------------------------------------------------------------
    @property
    def last_shade_message_id(self) -> Optional[int]:
        return self.shade_message_ids[-1] if self.shade_message_ids else None

    def owns_message(self, message_id: Optional[int]) -> bool:
        return message_id is not None and (message_id in self.message_ids
                                           or message_id in self.shade_message_ids)


@dataclass(frozen=True)
class Attachment:
    """Where a perceived message goes (PLAN §4.6 rules 1-4)."""

    conversation_id: Optional[str]   # None: channel context, or a call with no live conversation
    addressed: Addressed             # yes / maybe (the gate decides, P1-05) / no
    reason: str                      # reply_shade, reply_participant, call, call_new,
                                     # attentive, closer, stop, other_member, channel, no_redis
    busy: bool = False


@dataclass(frozen=True)
class BusyState:
    busy: bool
    rate: int

    @property
    def initiatives_allowed(self) -> bool:   # used from P2-10
        return not self.busy

    @property
    def may_drop_stale_reply(self) -> bool:  # P1-05 may skip a reply already overtaken
        return self.busy


# --------------------------------------------------------------------------- #
# Closers and stop requests (pure)
# --------------------------------------------------------------------------- #

_WORD = re.compile(r"[\w'+-]+", re.UNICODE)
_DATA = Path(__file__).with_name("data") / "closers.json"


def _phrases(section: str) -> Tuple[Tuple[str, ...], ...]:
    data = json.loads(_DATA.read_text(encoding="utf-8"))
    out = set()
    for phrases in data.get(section, {}).values():
        for phrase in phrases:
            words = tuple(_words(phrase))
            if words:
                out.add(words)
    return tuple(sorted(out, key=len, reverse=True))


def _words(text: str) -> List[str]:
    return [w.strip("'-") for w in _WORD.findall(fold(text).replace("-", " ")) if w.strip("'-")]


@lru_cache(maxsize=1)
def _closers() -> Tuple[Tuple[str, ...], ...]:
    return _phrases("closers")


@lru_cache(maxsize=1)
def _stops() -> Tuple[Tuple[str, ...], ...]:
    return _phrases("stop")


def _variants(text: str, names: Iterable[str]) -> List[List[str]]:
    """The message's words without the shade's names, then also without
    greeting words (« hey moddy stop » → « stop »)."""
    name_words = {w for n in names for w in _words(n)}
    words = [w for w in _words(text) if w not in name_words]
    bare = [w for w in words if w not in VOCATIVES]
    return [words] if bare == words or not bare else [words, bare]


def is_stop_request(text: str, names: Sequence[str] = ()) -> bool:
    """« stop », « laisse-nous », « moddy tais-toi »: the whole message, nothing else."""
    stops = set(_stops())
    return any(tuple(words) in stops for words in _variants(text, names) if words)


def is_closer(text: str, names: Sequence[str] = (),
              settings: Optional[ConversationSettings] = None) -> bool:
    """A short message that closes (« merci », « ok cool », « bonne nuit »)."""
    settings = settings or default_settings()
    if "?" in (text or ""):
        return False
    for words in _variants(text, names):
        if not words or len(words) > settings.closer_max_words:
            continue
        for phrase in _closers():
            n = len(phrase)
            if tuple(words[:n]) == phrase or tuple(words[-n:]) == phrase:
                return True
    return False


# --------------------------------------------------------------------------- #
# Pure core
# --------------------------------------------------------------------------- #

def is_asleep(conv: Conversation, now: float, settings: ConversationSettings) -> bool:
    if conv.asleep_at is not None:
        return True
    if any(p.attentive(now, settings) for p in conv.participants.values()):
        return False
    return now - conv.last_activity_at >= settings.sleep_after_s


def asleep_since(conv: Conversation, settings: ConversationSettings) -> float:
    if conv.asleep_at is not None:
        return conv.asleep_at
    last_attention = max((p.attentive_until for p in conv.participants.values()), default=0.0)
    return max(conv.last_activity_at + settings.sleep_after_s, last_attention)


def _awake(convs: Iterable[Conversation], now: float, settings) -> List[Conversation]:
    return sorted((c for c in convs if not is_asleep(c, now, settings)),
                  key=lambda c: c.last_activity_at, reverse=True)


def _cut_attention(conv: Conversation, user_id: int) -> None:
    p = conv.participants.get(user_id)
    if p is not None:
        p.attentive_until = 0.0


def _truncate(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def record_entry(conv: Conversation, entry: TranscriptEntry,
                 settings: ConversationSettings) -> None:
    """Append a verbatim entry; overflow moves the oldest to the fold queue."""
    entry.text = _truncate(entry.text, settings.entry_max_chars)
    conv.transcript.append(entry)
    while len(conv.transcript) > settings.transcript_max:
        conv.fold_queue.append(conv.transcript.pop(0))
    if len(conv.fold_queue) > settings.fold_queue_max:  # folding keeps failing: drop oldest
        del conv.fold_queue[: len(conv.fold_queue) - settings.fold_queue_max]
    ids = conv.shade_message_ids if entry.kind == "shade" else conv.message_ids
    bound = settings.shade_ids_max if entry.kind == "shade" else settings.message_ids_max
    if entry.message_id not in ids:
        ids.append(entry.message_id)
        del ids[:-bound]


def forget_user(conv: Conversation, user_id: int) -> str:
    """Remove a member from a conversation (opt-out, erasure — PLAN §9.7).

    Returns ``"unchanged"``, ``"edited"`` (their messages, participant entry
    and the rolling summary — which may describe them — are gone) or
    ``"drop"`` (they were its only participant: the caller deletes it, the
    shade's own replies to them included).
    """
    involved = user_id in conv.participants or any(
        e.author_id == user_id for e in list(conv.transcript) + list(conv.fold_queue))
    if not involved:
        return "unchanged"
    others = [uid for uid in conv.participants if uid != user_id]
    if not others:
        return "drop"
    gone = {e.message_id for e in list(conv.transcript) + list(conv.fold_queue)
            if e.kind == "member" and e.author_id == user_id}
    conv.transcript = [e for e in conv.transcript if e.message_id not in gone]
    conv.fold_queue = [e for e in conv.fold_queue if e.message_id not in gone]
    conv.message_ids = [i for i in conv.message_ids if i not in gone]
    conv.participants.pop(user_id, None)
    conv.summary = ""
    return "edited"


def decide(convs: Sequence[Conversation], msg: Any, signal: Any, now: float,
           settings: ConversationSettings, *, bot_user_id: Optional[int],
           names: Sequence[str] = (), busy: bool = False
           ) -> Tuple[Attachment, Optional[Conversation]]:
    """Apply PLAN §4.6 to one message. Mutates the matched conversation.

    Returns the attachment and the conversation that changed (to save), if any.
    """
    author = msg.author_id
    awake = _awake(convs, now, settings)
    content = getattr(msg, "content", "") or ""
    strong_call = signal is not None and getattr(signal, "strength", "") == "strong"
    reply_to = getattr(msg, "reply_to_id", None)
    reply_author = getattr(msg, "reply_to_author_id", None)
    other_mentions = [u for u in (getattr(msg, "mentions_users", ()) or ()) if u != author]

    stop = is_stop_request(content, names)
    closer = not strong_call and not stop and is_closer(content, names, settings)

    # Attention-cutting signals for the author, in every live conversation.
    talks_to_other = (reply_author not in (None, author, bot_user_id)
                      or (bool(other_mentions) and signal is None))
    if stop or closer or talks_to_other:
        for conv in awake:
            _cut_attention(conv, author)

    def attach_to(conv: Conversation, addressed: Addressed, reason: str, *,
                  join: bool) -> Tuple[Attachment, Conversation]:
        record_entry(conv, TranscriptEntry(msg.message_id, author, "member", content,
                                           now, msg.channel_id), settings)
        conv.last_activity_at = now
        p = conv.participants.get(author)
        if p is None and join:
            p = conv.participants[author] = Participant(author, now)
        if p is not None:
            p.last_message_at = now
            if addressed == "yes" and not (stop or closer):
                p.attentive_until = now + settings.attention_s
        if stop:
            conv.silenced = True
            for q in conv.participants.values():
                q.attentive_until = 0.0
            conv.asleep_at = now
        return Attachment(conv.id, addressed, reason, busy), conv

    # Rule 1: a reply to the shade, or to a participant's message.
    if reply_to is not None:
        for conv in awake:
            if reply_to in conv.shade_message_ids:
                if stop:
                    return attach_to(conv, "no", "stop", join=False)
                if closer:
                    return attach_to(conv, "no", "closer", join=False)
                return attach_to(conv, "yes", "reply_shade", join=True)
        for conv in awake:
            if reply_to in conv.message_ids:
                if signal is not None and not stop:
                    return attach_to(conv, "yes" if strong_call else "maybe", "call", join=True)
                return attach_to(conv, "no", "stop" if stop else "reply_participant", join=False)

    # Rule 2: a call (mention / name / reply to an old shade message).
    if signal is not None:
        mine = [c for c in awake if author in c.participants]
        if mine:
            conv = mine[0]
            if stop:
                return attach_to(conv, "no", "stop", join=False)
            if closer:
                return attach_to(conv, "no", "closer", join=False)
            return attach_to(conv, "yes" if strong_call else "maybe", "call", join=True)
        if stop:
            return Attachment(None, "no", "stop", busy), None
        return Attachment(None, "yes" if strong_call else "maybe", "call_new", busy), None

    # Rule 3: an attentive participant.
    for conv in awake:
        p = conv.participants.get(author)
        if p is not None and (stop or closer):
            return attach_to(conv, "no", "stop" if stop else "closer", join=False)
        if p is not None and not talks_to_other and p.attentive(now, settings, busy):
            return attach_to(conv, "maybe", "attentive", join=False)
        if p is not None and talks_to_other:
            return attach_to(conv, "no", "other_member", join=False)

    # Rule 4: channel context only.
    changed = next((c for c in awake if author in c.participants), None)
    return Attachment(None, "no", "channel", busy), changed


def start_or_resume_in(convs: Sequence[Conversation], *, guild_id: int, channel_id: int,
                       participants: Sequence[int], now: float,
                       settings: ConversationSettings,
                       conversation_id: Optional[str] = None) -> Tuple[Conversation, str]:
    """The conversation the shade is about to speak in: ``(conv, "live"|"resumed"|"new"|"chapter")``."""
    wanted = set(participants)
    conv, how = None, "new"
    if conversation_id:
        conv = next((c for c in convs if c.id == conversation_id), None)
        how = "live" if conv is not None and not is_asleep(conv, now, settings) else "resumed"
    if conv is None:
        live = [c for c in _awake(convs, now, settings) if wanted & set(c.participants)]
        if live:
            conv, how = live[0], "live"
    if conv is None:
        sleeping = sorted((c for c in convs if is_asleep(c, now, settings)
                           and wanted & set(c.participants)
                           and now - asleep_since(c, settings) < settings.resume_within_s),
                          key=lambda c: asleep_since(c, settings), reverse=True)
        if sleeping:
            conv, how = sleeping[0], "resumed"
    if conv is None:
        conv = Conversation(id=uuid.uuid4().hex[:12], guild_id=guild_id, channel_id=channel_id,
                            started_at=now, last_activity_at=now)
        how = "new"
    if how == "resumed":
        conv.asleep_at = None
        conv.silenced = False
    if (conv.turn_count >= settings.chapter_max_turns
            or now - conv.started_at >= settings.chapter_max_age_s):
        conv.chapter += 1
        conv.turn_count = 0
        conv.started_at = now
        conv.fold_queue.extend(conv.transcript)  # the summary is the new starting point
        conv.transcript = []
        del conv.fold_queue[: max(0, len(conv.fold_queue) - settings.fold_queue_max)]
        how = "chapter"
    for uid in participants:
        p = conv.participants.get(uid)
        if p is None:
            conv.participants[uid] = Participant(uid, now)
    conv.last_activity_at = now
    return conv, how


def apply_shade_message(conv: Conversation, *, message_id: int, text: str, now: float,
                        addressed_user_ids: Sequence[int], settings: ConversationSettings,
                        origin_channel_id: Optional[int] = None) -> None:
    record_entry(conv, TranscriptEntry(message_id, 0, "shade", text, now,
                                       origin_channel_id or conv.channel_id), settings)
    conv.turn_count += 1
    conv.last_activity_at = now
    conv.asleep_at = None
    for uid in addressed_user_ids:
        p = conv.participants.setdefault(uid, Participant(uid, now))
        p.attentive_until = now + settings.attention_s


def busy_transition(was_busy: bool, rate: int, settings: ConversationSettings) -> bool:
    if rate >= settings.busy_enter_per_min:
        return True
    return was_busy and rate > settings.busy_exit_per_min


# --------------------------------------------------------------------------- #
# Redis store
# --------------------------------------------------------------------------- #

def index_key(channel_id: int) -> str:
    return f"shades:conv:{channel_id}"


def conv_key(channel_id: int, conv_id: str) -> str:
    return f"shades:conv:{channel_id}:{conv_id}"


def busy_key(channel_id: int) -> str:
    return f"shades:busy:{channel_id}"


def lock_key(key: str) -> str:
    return f"shades:lock:{key}"


def pending_key(key: str) -> str:
    return f"shades:pending:{key}"


def asks_key(key: str) -> str:
    return f"shades:asks:{key}"


#: Index of the conversations with an unanswered ask (see :func:`add_ask`).
ASKS_INDEX = "shades:asks"
#: An ask older than this is dropped rather than answered (a reply minutes
#: late reads as a bot gone mad, not as an answer).
ASK_MAX_AGE_S = 300


def turn_key(attachment: Attachment, channel_id: int, author_id: int) -> str:
    """Lock / pending key: the conversation, or ``new:<channel>:<author>`` before one exists."""
    return attachment.conversation_id or f"new:{channel_id}:{author_id}"


async def _timed(coro):
    return await asyncio.wait_for(coro, timeout=REDIS_TIMEOUT)


async def load(redis, channel_id: int) -> List[Conversation]:
    ids = await _timed(redis.smembers(index_key(channel_id)))
    ids = sorted(ids or ())
    if not ids:
        return []
    raws = await _timed(redis.mget(*[conv_key(channel_id, i) for i in ids]))
    out, gone = [], []
    for cid, raw in zip(ids, raws or ()):
        if raw is None:
            gone.append(cid)
            continue
        try:
            out.append(Conversation.from_json(raw))
        except (TypeError, ValueError, KeyError):
            gone.append(cid)
    if gone:
        await _timed(redis.srem(index_key(channel_id), *gone))
    return out


async def save(redis, conv: Conversation, settings: Optional[ConversationSettings] = None,
               *, siblings: Sequence[Conversation] = ()) -> None:
    settings = settings or default_settings()
    ttl = settings.conversation_ttl_s
    pipe = redis.pipeline(transaction=False)
    pipe.set(conv_key(conv.channel_id, conv.id), conv.to_json(), ex=ttl)
    pipe.sadd(index_key(conv.channel_id), conv.id)
    pipe.expire(index_key(conv.channel_id), ttl)
    # Bounded index: drop the conversations asleep the longest beyond the cap.
    others = [c for c in siblings if c.id != conv.id]
    excess = len(others) + 1 - settings.max_conversations_per_channel
    if excess > 0:
        now = time.time()
        victims = sorted(others, key=lambda c: (not is_asleep(c, now, settings),
                                                c.last_activity_at))[:excess]
        for v in victims:
            pipe.srem(index_key(conv.channel_id), v.id)
            pipe.delete(conv_key(conv.channel_id, v.id))
    await _timed(pipe.execute())


async def busy_state(redis, channel_id: int, now: Optional[float] = None,
                     settings: Optional[ConversationSettings] = None) -> BusyState:
    """Busy mode with hysteresis, from the P1-03 rate counter. Never raises."""
    from shades import perception

    settings = settings or default_settings()
    if redis is None:
        return BusyState(False, 0)
    now = time.time() if now is None else now
    minute = int(now // 60)
    try:
        rate = max(await perception.rate(redis, channel_id, minute),
                   await perception.rate(redis, channel_id, minute - 1))
        was = bool(await _timed(redis.get(busy_key(channel_id))))
        busy = busy_transition(was, rate, settings)
        if busy:
            await _timed(redis.set(busy_key(channel_id), "1", ex=settings.busy_ttl_s))
        elif was:
            await _timed(redis.delete(busy_key(channel_id)))
        return BusyState(busy, rate)
    except Exception as exc:  # noqa: BLE001
        logger.debug("busy_state failed for channel %s: %s", channel_id, exc)
        return BusyState(False, 0)


async def attach(redis, msg: Any, signal: Any, *, now: Optional[float] = None,
                 bot_user_id: Optional[int] = None, names: Sequence[str] = (),
                 settings: Optional[ConversationSettings] = None) -> Attachment:
    """Attach a perceived message to a conversation (PLAN §4.6). Never raises."""
    settings = settings or default_settings()
    now = time.time() if now is None else now
    fallback = Attachment(None, ("yes" if getattr(signal, "strength", "") == "strong" else "maybe")
                          if signal is not None else "no", "no_redis")
    if redis is None:
        return fallback
    try:
        convs = await load(redis, msg.channel_id)
        if not convs and signal is None:
            return Attachment(None, "no", "channel")
        busy = (await busy_state(redis, msg.channel_id, now, settings)).busy
        attachment, changed = decide(convs, msg, signal, now, settings,
                                     bot_user_id=bot_user_id, names=names, busy=busy)
        if changed is not None:
            await save(redis, changed, settings, siblings=convs)
        return attachment
    except Exception as exc:  # noqa: BLE001 - Redis trouble never reaches the listener
        logger.debug("attach failed for message %s: %s", getattr(msg, "message_id", "?"), exc)
        return fallback


async def start_or_resume(redis, *, guild_id: int, channel_id: int, participants: Sequence[int],
                          now: Optional[float] = None, conversation_id: Optional[str] = None,
                          settings: Optional[ConversationSettings] = None
                          ) -> Tuple[Conversation, str]:
    """Called by the turn right before the shade speaks (P1-05). Saves it."""
    settings = settings or default_settings()
    now = time.time() if now is None else now
    convs = await load(redis, channel_id)
    conv, how = start_or_resume_in(convs, guild_id=guild_id, channel_id=channel_id,
                                   participants=participants, now=now, settings=settings,
                                   conversation_id=conversation_id)
    await save(redis, conv, settings, siblings=convs)
    return conv, how


async def _update(redis, channel_id: int, conv_id: str, fn,
                  settings: ConversationSettings) -> Optional[Conversation]:
    raw = await _timed(redis.get(conv_key(channel_id, conv_id)))
    if raw is None:
        return None
    conv = Conversation.from_json(raw)
    fn(conv)
    await save(redis, conv, settings)
    return conv


async def forget_user_in_channel(redis, channel_id: int, user_id: int,
                                 settings: Optional[ConversationSettings] = None) -> int:
    """:func:`forget_user` on every conversation of a channel; returns how many changed."""
    settings = settings or default_settings()
    touched = 0
    for conv in await load(redis, channel_id):
        verdict = forget_user(conv, user_id)
        if verdict == "drop":
            pipe = redis.pipeline(transaction=False)
            pipe.srem(index_key(channel_id), conv.id)
            pipe.delete(conv_key(channel_id, conv.id))
            await _timed(pipe.execute())
            touched += 1
        elif verdict == "edited":
            await save(redis, conv, settings)
            touched += 1
    return touched


async def get(redis, channel_id: int, conv_id: str) -> Optional[Conversation]:
    raw = await _timed(redis.get(conv_key(channel_id, conv_id)))
    return Conversation.from_json(raw) if raw else None


async def record_shade_message(redis, *, channel_id: int, conversation_id: str,
                               message_id: int, text: str,
                               addressed_user_ids: Sequence[int],
                               now: Optional[float] = None,
                               settings: Optional[ConversationSettings] = None
                               ) -> Optional[Conversation]:
    """After the shade sent ``message_id``: one more turn, attention renewed."""
    settings = settings or default_settings()
    now = time.time() if now is None else now
    return await _update(redis, channel_id, conversation_id, lambda c: apply_shade_message(
        c, message_id=message_id, text=text, now=now,
        addressed_user_ids=addressed_user_ids, settings=settings), settings)


async def put_to_sleep(redis, *, channel_id: int, conversation_id: str,
                       now: Optional[float] = None,
                       settings: Optional[ConversationSettings] = None) -> Optional[Conversation]:
    """The shade has nothing to add (PLAN §4.6): the conversation sleeps now."""
    settings = settings or default_settings()
    now = time.time() if now is None else now

    def _sleep(c: Conversation) -> None:
        c.asleep_at = now
        for p in c.participants.values():
            p.attentive_until = 0.0
    return await _update(redis, channel_id, conversation_id, _sleep, settings)


async def save_conversation(redis, conv: Conversation,
                            settings: Optional[ConversationSettings] = None) -> None:
    """Persist a conversation changed elsewhere (e.g. its summary after a fold)."""
    await save(redis, conv, settings or default_settings())


async def on_reaction(redis, *, channel_id: int, message_id: int, user_id: int,
                      now: Optional[float] = None,
                      settings: Optional[ConversationSettings] = None) -> bool:
    """A reaction on the shade's last message closes that participant's attention."""
    settings = settings or default_settings()
    if redis is None:
        return False
    try:
        for conv in await load(redis, channel_id):
            if conv.last_shade_message_id == message_id and user_id in conv.participants:
                _cut_attention(conv, user_id)
                await save(redis, conv, settings)
                return True
    except Exception as exc:  # noqa: BLE001
        logger.debug("on_reaction failed: %s", exc)
    return False


# --------------------------------------------------------------------------- #
# One turn at a time
# --------------------------------------------------------------------------- #

async def acquire_turn(redis, key: str, settings: Optional[ConversationSettings] = None
                       ) -> Optional[str]:
    """Take the turn lock; returns its token, or None if a turn is running."""
    settings = settings or default_settings()
    token = uuid.uuid4().hex
    ok = await _timed(redis.set(lock_key(key), token, nx=True, px=settings.lock_ms))
    return token if ok else None


async def release_turn(redis, key: str, token: str) -> None:
    try:
        if await _timed(redis.get(lock_key(key))) == token:
            await _timed(redis.delete(lock_key(key)))
    except Exception as exc:  # noqa: BLE001 - the lock expires on its own
        logger.debug("release_turn failed for %s: %s", key, exc)


async def add_pending(redis, key: str, message_id: int,
                      settings: Optional[ConversationSettings] = None) -> None:
    settings = settings or default_settings()
    pipe = redis.pipeline(transaction=False)
    pipe.rpush(pending_key(key), str(message_id))
    pipe.ltrim(pending_key(key), -settings.pending_max, -1)
    pipe.pexpire(pending_key(key), settings.lock_ms * 2)
    await _timed(pipe.execute())


async def take_pending(redis, key: str) -> List[int]:
    pipe = redis.pipeline(transaction=False)
    pipe.lrange(pending_key(key), 0, -1)
    pipe.delete(pending_key(key))
    raw, _ = await _timed(pipe.execute())
    out = []
    for v in raw or ():
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    return out


# --------------------------------------------------------------------------- #
# Asks: a message for the shade that arrived while a turn was running
# --------------------------------------------------------------------------- #
#
# Pending ids are context only: they join the *next* turn, which used to start
# only when someone wrote again — a question asked while the shade was busy, or
# right before a restart, was never answered. An ask is that message itself
# (the latest one per conversation): the turn holding the lock answers it right
# after releasing, and the 30 s sweep picks up asks whose turn died with its
# container. The batch window still folds what arrives before ``take_pending``
# into the running turn, so those clear the ask (already answered).

async def add_ask(redis, key: str, payload: dict) -> None:
    """Record ``payload`` (perceived + attachment + signal) as ``key``'s ask."""
    raw = json.dumps({**payload, "at": time.time()}, ensure_ascii=False,
                     separators=(",", ":"))
    pipe = redis.pipeline(transaction=False)
    pipe.set(asks_key(key), raw, px=ASK_MAX_AGE_S * 1000)
    pipe.sadd(ASKS_INDEX, key)
    await _timed(pipe.execute())


async def take_ask(redis, key: str, *, now: Optional[float] = None) -> Optional[dict]:
    """Atomically take ``key``'s ask (None when absent, already taken or too old)."""
    pipe = redis.pipeline(transaction=True)
    pipe.get(asks_key(key))
    pipe.delete(asks_key(key))
    pipe.srem(ASKS_INDEX, key)
    raw, deleted, _ = await _timed(pipe.execute())
    if not raw or not deleted:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    age = (now if now is not None else time.time()) - float(data.get("at") or 0)
    return data if age <= ASK_MAX_AGE_S else None


async def drop_ask(redis, key: str, *, author_id: Optional[int] = None) -> None:
    """The running turn batched the asked message in: nothing left to answer.
    With ``author_id``, only an ask by that member is dropped."""
    if author_id is not None:
        raw = await _timed(redis.get(asks_key(key)))
        try:
            if not raw or int(json.loads(raw).get("author_id") or 0) != int(author_id):
                return
        except (TypeError, ValueError, AttributeError):
            return
    pipe = redis.pipeline(transaction=False)
    pipe.delete(asks_key(key))
    pipe.srem(ASKS_INDEX, key)
    await _timed(pipe.execute())


async def orphan_asks(redis, *, now: Optional[float] = None) -> List[tuple]:
    """``(key, ask)`` for every ask whose conversation holds no lock: its turn
    ended (or died with its container) without answering it. Taken once."""
    out = []
    for raw_key in await _timed(redis.smembers(ASKS_INDEX)) or ():
        key = raw_key.decode() if isinstance(raw_key, bytes) else str(raw_key)
        if await _timed(redis.exists(lock_key(key))):
            continue
        ask = await take_ask(redis, key, now=now)
        if ask is not None:
            out.append((key, ask))
    return out


@asynccontextmanager
async def turn(redis, key: str, settings: Optional[ConversationSettings] = None):
    """``async with turn(redis, key) as held:`` — ``held`` False when another
    turn runs (the caller then calls :func:`add_pending`). Always released."""
    token = None
    try:
        token = await acquire_turn(redis, key, settings)
    except Exception as exc:  # noqa: BLE001 - no Redis: no turn
        logger.debug("acquire_turn failed for %s: %s", key, exc)
    try:
        yield token is not None
    finally:
        if token is not None:
            await release_turn(redis, key, token)
