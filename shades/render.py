"""Sending a shade's words to Discord (PLAN §4.4, §10, §10.2 bis, §10.3).

- **Plain text** (accepted exception to CLAUDE.md rules 1 and 3: a shade's
  conversation messages are not Components V2 cards, and may carry Unicode or
  server emojis).
- :func:`split_for_discord` — a chat answer may become 2-3 short messages at
  paragraph boundaries; any text is split under Discord's 2 000 characters,
  never inside a word or a code block (a code block longer than a message is
  closed and reopened with its language).
- :func:`send` — ``allowed_mentions`` is fixed by the code on **every** send:
  :meth:`discord.AllowedMentions.none` (no user, role, @everyone/@here, and
  no ping of the replied-to author: ``REPLY_PINGS_AUTHOR = False``). Link
  previews are suppressed. Permissions are checked where Discord checks them
  (``send_messages`` / ``send_messages_in_threads``, ``read_message_history``
  for a reply); a missing one means silence + debug log. ``Forbidden`` /
  ``NotFound`` / ``HTTPException`` are caught even after the check.
- :class:`TypingIndicator` — the **real** "is typing": started when the full
  turn starts (never during the gate), renewed while the turn works, stopped
  as soon as the answer leaves or the shade decides to stay silent.
- :func:`is_stale` — in a busy channel, an answer the discussion has moved
  past is dropped.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Iterable, List, Optional, Sequence, Set

import discord

from utils.bot_permissions import channel_missing

logger = logging.getLogger("moddy.shades.render")

DISCORD_LIMIT = 2000
CHAT_MAX_PARTS = 3
#: A chat answer is split in paragraphs only from this length.
CHAT_SPLIT_FROM = 400
#: Hard cap on messages for one answer (anti-spam); the output token cap keeps
#: real answers well below it.
MAX_PARTS = 6
#: Mention the replied-to author? No: a reply is visible enough.
REPLY_PINGS_AUTHOR = False
#: Busy channel: newer unrelated messages after which an answer is stale.
STALE_AFTER = 5
TYPING_EVERY_S = 8.0

FENCE = "```"


# --------------------------------------------------------------------------- #
# Splitting
# --------------------------------------------------------------------------- #

def _blocks(text: str) -> List[str]:
    """Paragraphs and whole code blocks, in order."""
    blocks, current, in_code = [], [], False
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith(FENCE):
            if not in_code:
                if current:
                    blocks.append("\n".join(current).strip("\n"))
                current, in_code = [line], True
                if stripped.count(FENCE) >= 2 and len(stripped) > 3:  # ```x``` on one line
                    blocks.append(line)
                    current, in_code = [], False
                continue
            current.append(line)
            blocks.append("\n".join(current))
            current, in_code = [], False
            continue
        if in_code:
            current.append(line)
        elif not stripped:
            if current:
                blocks.append("\n".join(current).strip("\n"))
            current = []
        else:
            current.append(line)
    if current:
        if in_code:  # unclosed fence: close it
            current.append(FENCE)
        blocks.append("\n".join(current).strip("\n"))
    return [b for b in blocks if b.strip()]


def _split_words(line: str, limit: int) -> List[str]:
    out, current = [], ""
    for word in line.split(" "):
        while len(word) > limit:  # one "word" longer than a message
            if current:
                out.append(current)
                current = ""
            out.append(word[:limit])
            word = word[limit:]
        candidate = f"{current} {word}" if current else word
        if len(candidate) <= limit:
            current = candidate
        else:
            out.append(current)
            current = word
    if current:
        out.append(current)
    return out


def _split_lines(lines: Sequence[str], limit: int) -> List[str]:
    out, current = [], ""
    for line in lines:
        pieces = [line] if len(line) <= limit else _split_words(line, limit)
        for piece in pieces:
            candidate = f"{current}\n{piece}" if current else piece
            if len(candidate) <= limit:
                current = candidate
            else:
                if current:
                    out.append(current)
                current = piece
    if current:
        out.append(current)
    return out


def _split_block(block: str, limit: int) -> List[str]:
    if block.lstrip().startswith(FENCE):
        lines = block.split("\n")
        opener = lines[0].strip()
        body = lines[1:-1] if lines[-1].strip() == FENCE else lines[1:]
        room = limit - len(opener) - len(FENCE) - 2
        return [f"{opener}\n{chunk}\n{FENCE}" for chunk in _split_lines(body, room)]
    return _split_lines(block.split("\n"), limit)


def _pack(blocks: Iterable[str], limit: int) -> List[str]:
    out, current = [], ""
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            out.append(current)
            current = ""
        if len(block) <= limit:
            current = block
        else:
            pieces = _split_block(block, limit)
            out.extend(pieces[:-1])
            current = pieces[-1]
    if current:
        out.append(current)
    return out


def split_for_discord(text: str, *, long_request: bool = False,
                      limit: int = DISCORD_LIMIT) -> List[str]:
    """Messages to send for ``text`` (each ≤ ``limit``), in order."""
    text = (text or "").strip()
    if not text:
        return []
    blocks = _blocks(text)
    if not long_request and len(text) >= CHAT_SPLIT_FROM and 1 < len(blocks):
        # A long chat answer: two or three short messages at paragraph boundaries.
        target = max(1, -(-len(text) // CHAT_MAX_PARTS))
        groups, current = [], []
        for block in blocks:
            current.append(block)
            if sum(len(b) for b in current) >= target and len(groups) < CHAT_MAX_PARTS - 1:
                groups.append(current)
                current = []
        if current:
            groups.append(current)
        parts: List[str] = []
        for group in groups:
            parts.extend(_pack(group, limit))
    else:
        parts = _pack(blocks, limit)
    if len(parts) > MAX_PARTS:
        logger.info("Shades answer of %d messages cut to %d", len(parts), MAX_PARTS)
        parts = parts[:MAX_PARTS]
    return parts


# --------------------------------------------------------------------------- #
# Typing indicator
# --------------------------------------------------------------------------- #

class TypingIndicator:
    """Real typing indicator, renewed every ``every`` seconds until :meth:`stop`.

    Never raises: a failing trigger (missing permission, Discord down) just
    ends the loop.
    """

    def __init__(self, channel, *, every: float = TYPING_EVERY_S, sleep=asyncio.sleep):
        self.channel = channel
        self.every = every
        self._sleep = sleep
        self._task: Optional[asyncio.Task] = None
        self.triggers = 0

    async def _loop(self) -> None:
        while True:
            try:
                await self.channel.typing()
                self.triggers += 1
            except Exception as exc:  # noqa: BLE001
                logger.debug("typing indicator stopped: %s", exc)
                return
            await self._sleep(self.every)

    def start(self) -> None:
        from utils.background import spawn

        if self._task is None and self.channel is not None:
            self._task = spawn(self._loop(), name="shades-typing")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()


# --------------------------------------------------------------------------- #
# Sending
# --------------------------------------------------------------------------- #

@dataclass
class SendResult:
    sent_ids: List[int] = field(default_factory=list)
    #: sent | partial | missing_permissions | forbidden | not_found | http_error | no_channel | empty
    status: str = "sent"
    missing: List[str] = field(default_factory=list)


def required_permissions(reply: bool) -> List[str]:
    keys = ["send_messages"]
    if reply:
        keys.append("read_message_history")
    return keys


def allowed_mentions() -> discord.AllowedMentions:
    """The only mention policy a shade message ever gets (part 1)."""
    mentions = discord.AllowedMentions.none()
    mentions.replied_user = REPLY_PINGS_AUTHOR
    return mentions


def should_reply(ring: Sequence[Any], current: Any, *, bot_user_id: Optional[int]) -> bool:
    """Answer as a ``reply`` when it could be ambiguous who is answered."""
    after = [m for m in ring if m.message_id > current.message_id and m.author_id != bot_user_id]
    if after:
        return True  # the channel moved on since the question
    recent = sorted((m for m in ring if m.message_id <= current.message_id
                     and m.author_id != bot_user_id), key=lambda m: m.message_id)[-6:]
    return len({m.author_id for m in recent}) > 1


def is_stale(ring: Sequence[Any], current_id: int, *, participants: Set[int],
             conversation_ids: Set[int], bot_user_id: Optional[int] = None,
             threshold: int = STALE_AFTER) -> bool:
    """The discussion moved ``threshold`` unrelated messages past ``current_id``."""
    unrelated = [m for m in ring if m.message_id > current_id and m.author_id != bot_user_id
                 and m.author_id not in participants
                 and getattr(m, "reply_to_id", None) not in conversation_ids]
    return len(unrelated) >= threshold


async def send(channel, parts: Sequence[str], *, me, reply_to: Optional[int] = None
               ) -> SendResult:
    """Send ``parts``; the first one as a reply to ``reply_to`` if given. Never raises."""
    if channel is None:
        return SendResult(status="no_channel")
    if not parts:
        return SendResult(status="empty")
    missing = channel_missing(channel, me, required_permissions(reply_to is not None))
    if missing:
        logger.debug("Shades cannot speak in %s: missing %s", getattr(channel, "id", "?"), missing)
        return SendResult(status="missing_permissions", missing=missing)
    result = SendResult()
    from shades import debug_button

    trace = debug_button.current()
    for index, part in enumerate(parts):
        kwargs = dict(content=part, allowed_mentions=allowed_mentions(), suppress_embeds=True)
        if trace is not None and index == len(parts) - 1:
            # Temporary team Debug button under the turn's last message.
            carrier = _debug_carrier(trace)
            if carrier is not None:
                kwargs["view"] = carrier
        if index == 0 and reply_to is not None:
            kwargs["reference"] = discord.MessageReference(
                message_id=reply_to, channel_id=channel.id,
                guild_id=getattr(getattr(channel, "guild", None), "id", None),
                fail_if_not_exists=False)
            kwargs["mention_author"] = REPLY_PINGS_AUTHOR
        try:
            message = await channel.send(**kwargs)
        except discord.Forbidden:
            result.status = "forbidden"
            break
        except discord.NotFound:
            result.status = "not_found"
            break
        except discord.HTTPException as exc:
            logger.info("Shades send failed in %s: %s", getattr(channel, "id", "?"), exc)
            result.status = "http_error"
            break
        except Exception as exc:  # noqa: BLE001 - network trouble, closed session…
            logger.info("Shades send error in %s: %s", getattr(channel, "id", "?"), exc)
            result.status = "http_error"
            break
        result.sent_ids.append(message.id)
        if trace is not None:
            debug_button.note_sent(message.id)
    if result.status != "sent" and result.sent_ids:
        result.status = "partial"
    return result


def _debug_carrier(trace):
    """The plain view holding the Debug button (``utils/shades_debug_views.py``)."""
    try:
        from utils.shades_debug_views import carrier
        return carrier(trace.id, locale=trace.locale)
    except Exception as exc:  # noqa: BLE001 - never stop a message for a debug button
        logger.debug("debug button unavailable: %s", exc)
        return None
