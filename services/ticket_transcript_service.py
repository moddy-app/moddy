"""
Ticket transcripts — archiving a ticket's conversation when it closes.

This is a native exporter: it reads the channel through ``channel.history()``
and writes a compact JSON body. No external exporter binary, no extra runtime,
no subprocess and no bot token leaving the process — the Railway bill is driven
almost entirely by resident memory (docs/infra/RAILWAY.md), and a .NET runtime kept
around to archive a few hundred tickets a day would be the most expensive line
in it.

Three things keep the stored size down, in order of effect:

1. The body uses short keys and omits every empty field, so a plain text
   message costs about forty bytes before compression.
2. Authors are stored **once**, in ``ticket_transcript_authors``; a message
   only carries the author id.
3. The whole body is compressed (``utils/compression.py``), which on
   conversational JSON removes another 90%+.

Attachments are referenced by their CDN url, never downloaded: an archiver that
copies files is a storage bill, not an archive.

One non-obvious requirement: Moddy posts its own cards with Components V2, so
their ``content`` and ``embeds`` are empty and all the text lives in the
component tree. :func:`extract_component_text` walks it, otherwise every card
Moddy wrote — the opening message, the closing card, every claim notice — would
be archived blank.

See docs/features/TICKETS.md and docs/integration/TICKETS_INTEGRATION.md (the backend contract).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional, Tuple, Union

import discord

import config
from modules.tickets import is_modmail
from utils.compression import compress

logger = logging.getLogger('moddy.tickets.transcript')

# Body schema version. Bump it when the meaning of a key changes; the backend
# switches on it (docs/integration/TICKETS_INTEGRATION.md).
TRANSCRIPT_VERSION = 1

# Above this, only the most recent messages are kept and ``truncated`` is set.
# Losing the beginning of a very long ticket costs less than losing how it
# ended, which is what anyone reading an archive is looking for.
MAX_TRANSCRIPT_MESSAGES = 20_000

# Per-message text cap, matching the other stored free-text fields.
MAX_MESSAGE_CONTENT = 4000

# A reply/pin preview is a pointer, not the message itself — kept short.
MAX_REFERENCE_PREVIEW = 150

# A pathological channel must never hold a closure open.
EXPORT_TIMEOUT = 120


def transcript_url(key: str) -> str:
    """The dashboard link handed to the opener and to the ticket log."""
    return f"{config.DASHBOARD_URL.rstrip('/')}/transcripts/{key}"


def extract_component_text(components) -> str:
    """All the text of a Components V2 tree, newline-joined.

    Moddy's own messages carry no ``content``; without this they archive as
    empty. Walks children generically rather than matching on concrete classes,
    so a new container type does not silently swallow its text.
    """
    parts: List[str] = []

    def walk(node) -> None:
        content = getattr(node, 'content', None)
        if isinstance(content, str) and content:
            parts.append(content)
        for attr in ('children', 'components'):
            children = getattr(node, attr, None)
            if children:
                for child in children:
                    walk(child)
        accessory = getattr(node, 'accessory', None)
        if accessory is not None:
            walk(accessory)

    for component in components or ():
        walk(component)
    return "\n".join(parts)


def _reference_preview(message: discord.Message) -> Optional[Dict[str, Any]]:
    """A short, self-contained preview of the message ``message`` points to.

    Covers both a reply and a "pinned a message" system notice — Discord sends
    a ``message_reference`` for each, and discord.py resolves it inline into
    ``reference.resolved`` when the referenced message is still available. This
    is a best-effort convenience so a renderer never has to cross-reference the
    transcript itself: ``'p'`` (the referenced message id) stays the source of
    truth, and a preview may be absent even when ``'p'`` is present (older
    message, deleted, or a channel the bot can no longer see).
    """
    reference = getattr(message, 'reference', None)
    if reference is None:
        return None
    resolved = getattr(reference, 'resolved', None)
    if isinstance(resolved, discord.DeletedReferencedMessage):
        return {'deleted': True}
    author = getattr(resolved, 'author', None)
    if author is None:
        return None

    content = getattr(resolved, 'content', None) or \
        extract_component_text(getattr(resolved, 'components', None))
    preview: Dict[str, Any] = {'a': author.id}
    if content:
        preview['c'] = content[:MAX_REFERENCE_PREVIEW]
    return preview


def _system_event_target(message: discord.Message) -> Optional[int]:
    """The user id a system notice is about, when Discord names one.

    ``recipient_add`` / ``recipient_remove`` (a member added to or removed
    from the channel — group-DM style, reachable in a ticket via manual
    channel membership changes) carry it as the message's mention. Every
    other system type has nothing to point at beyond its author, already
    stored as ``'a'``.
    """
    if message.type not in (discord.MessageType.recipient_add,
                            discord.MessageType.recipient_remove):
        return None
    mentions = getattr(message, 'mentions', None)
    if not mentions:
        return None
    return mentions[0].id


def _author(author: discord.abc.User) -> Dict[str, Any]:
    return {
        'author_id': author.id,
        'username': author.name,
        'display_name': getattr(author, 'display_name', author.name),
        'avatar_url': str(author.display_avatar.url) if author.display_avatar else None,
        'is_bot': bool(author.bot),
    }


def _serialise_message(message: discord.Message,
                       authors: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
    """One message as a compact dict. Empty fields are left out entirely."""
    author = message.author
    if author.id not in authors:
        authors[author.id] = _author(author)

    content = message.content or ""
    if not content:
        # A Components V2 card: the text is in the component tree.
        content = extract_component_text(message.components)

    entry: Dict[str, Any] = {
        'i': str(message.id),
        'a': author.id,
        't': int(message.created_at.timestamp()),
    }
    if content:
        entry['c'] = content[:MAX_MESSAGE_CONTENT]
    if message.edited_at:
        entry['ed'] = int(message.edited_at.timestamp())

    if message.attachments:
        entry['f'] = [{
            'n': a.filename,
            'u': a.url,
            's': a.size,
            **({'ct': a.content_type} if a.content_type else {}),
        } for a in message.attachments]

    if message.embeds:
        embeds = []
        for embed in message.embeds:
            item = {}
            if embed.title:
                item['t'] = embed.title[:256]
            if embed.description:
                item['d'] = embed.description[:MAX_MESSAGE_CONTENT]
            if embed.url:
                item['u'] = embed.url
            if embed.fields:
                item['fl'] = [{'n': f.name, 'v': f.value} for f in embed.fields]
            if item:
                embeds.append(item)
        if embeds:
            entry['e'] = embeds

    if message.reactions:
        entry['r'] = [{'e': str(r.emoji), 'c': r.count} for r in message.reactions]

    if message.reference and message.reference.message_id:
        entry['p'] = str(message.reference.message_id)
        preview = _reference_preview(message)
        if preview:
            entry['pr'] = preview

    if message.type is not discord.MessageType.default:
        entry['s'] = message.type.name
        target = _system_event_target(message)
        if target is not None:
            entry['tg'] = target

    return entry


class ModmailView:
    """What a modmail's member saw, told apart from what the staff kept to itself.

    The channel mixes both: the exchange, the ``//`` notes, Moddy's cards.
    ``messages`` keeps the exchange only, because that is what the member may
    read back; the rest goes to ``internal``, staff-only like ``staff_thread``.
    The member's messages, posted by a webhook, are given back to them.
    """

    def __init__(self, links: Dict[int, Union[bool, int]],
                 people: Dict[int, Dict[str, Any]], owner_id: int):
        # channel message id -> False (staff), or who wrote it from their DMs
        self.links = links
        self.people = people
        self.owner_id = owner_id

    @classmethod
    async def load(cls, bot, ticket: Dict[str, Any]) -> "ModmailView":
        owner_id = ticket['owner_id']
        links = await bot.db.list_modmail_links(ticket['channel_id'])
        people = {}
        for user_id in {owner_id, *(who for who in links.values()
                                    if not isinstance(who, bool))}:
            try:
                user = bot.get_user(user_id) or await bot.fetch_user(user_id)
                people[user_id] = _author(user)
            except discord.HTTPException:
                pass
        return cls(links, people, owner_id)

    def apply(self, body: Dict[str, Any], authors: Dict[int, Dict[str, Any]]) -> None:
        from services.modmail_service import QUOTE_LINE, SIGNATURE
        from utils.emojis import DELETE

        exchanged, internal = [], []
        for entry in body['messages']:
            from_member = self.links.get(int(entry['i']))
            if from_member is None:
                internal.append(entry)
                continue
            text = entry.get('c', "")
            # The trace of a deletion is Moddy's own; the copies are the member's.
            if from_member and not text.startswith(f"-# {DELETE} "):
                entry['a'] = self.owner_id if from_member is True else from_member
                if text:
                    entry['c'] = SIGNATURE.sub("", text, count=1)
                # A webhook cannot reply: the quoted line stood for it.
                quote = QUOTE_LINE.match(text)
                if quote:
                    entry['p'] = quote[1]
                    entry['c'] = text[quote.end():]
                    if not entry['c']:
                        del entry['c']
            exchanged.append(entry)

        by_id = {entry['i']: entry for entry in exchanged}
        for entry in exchanged:
            if 'p' not in entry:
                continue
            entry.pop('pr', None)
            target = by_id.get(entry['p'])
            if target is None:
                del entry['p']  # a reply to a note must not quote it
                continue
            entry['pr'] = {'a': target['a'],
                           **({'c': target['c'][:MAX_REFERENCE_PREVIEW]} if 'c' in target else {})}
        body['messages'] = exchanged
        body['internal'] = {'messages': internal}

        used = {entry['a'] for entry in (*exchanged, *internal)}
        for user_id in used & {self.owner_id, *(who for who in self.links.values()
                                                if not isinstance(who, bool))}:
            authors[user_id] = self.people.get(user_id) or {
                'author_id': user_id, 'username': str(user_id),
                'display_name': str(user_id), 'avatar_url': None, 'is_bot': False}
        for author_id in [a for a in authors if a not in used]:
            del authors[author_id]


class TicketTranscriptService:
    """Exports a ticket channel and stores the archive. ``bot.ticket_transcripts``."""

    def __init__(self, bot):
        self.bot = bot

    # ------------------------------------------------------------------ #
    # Export
    # ------------------------------------------------------------------ #

    async def _read_channel(self, channel: discord.abc.Messageable
                            ) -> Tuple[List[Dict[str, Any]], Dict[int, Dict[str, Any]], bool]:
        """Read one channel into ``(messages, authors, truncated)``.

        Read newest-first and reversed at the end: when a channel is longer
        than the cap, that keeps the end of the conversation — the part anyone
        reading an archive actually wants — rather than its first day.
        """
        authors: Dict[int, Dict[str, Any]] = {}
        messages: List[Dict[str, Any]] = []
        count = 0
        async for message in channel.history(limit=MAX_TRANSCRIPT_MESSAGES + 1,
                                             oldest_first=False):
            count += 1
            if count > MAX_TRANSCRIPT_MESSAGES:
                return list(reversed(messages)), authors, True
            messages.append(_serialise_message(message, authors))
        return list(reversed(messages)), authors, False

    async def build_payload(self, channel: discord.abc.Messageable, *,
                            staff_thread: Optional[discord.Thread] = None,
                            modmail: Optional["ModmailView"] = None
                            ) -> Tuple[Dict[str, Any], Dict[int, Dict[str, Any]], bool]:
        """The JSON body of a transcript, its authors, and whether it was cut."""
        messages, authors, truncated = await self._read_channel(channel)
        body: Dict[str, Any] = {'v': TRANSCRIPT_VERSION, 'messages': messages}
        if modmail is not None:
            modmail.apply(body, authors)

        if staff_thread is not None:
            # Kept under its own key, never merged into the conversation: this
            # is staff-only content and the dashboard must hide it from the
            # ticket's own author (docs/integration/TICKETS_INTEGRATION.md).
            try:
                thread_messages, thread_authors, thread_truncated = \
                    await self._read_channel(staff_thread)
            except (discord.Forbidden, discord.HTTPException) as e:
                logger.warning(f"[Tickets] Could not archive the staff thread "
                               f"of {getattr(channel, 'id', '?')}: {e}")
            else:
                body['staff_thread'] = {'messages': thread_messages}
                authors.update(thread_authors)
                truncated = truncated or thread_truncated

        return body, authors, truncated

    # ------------------------------------------------------------------ #
    # Capture (export + compress + store)
    # ------------------------------------------------------------------ #

    async def capture(self, channel: discord.abc.Messageable,
                      ticket: Dict[str, Any], category: Dict[str, Any],
                      closed_by: int) -> Optional[Dict[str, Any]]:
        """Archive one closure. Returns the stored row, or ``None``.

        Never raises: archiving is not worth failing a closure over. Every
        failure path logs and returns ``None``, and the caller then simply
        offers no transcript link rather than a dead one.
        """
        db = getattr(self.bot, 'db', None)
        if db is None:
            return None

        guild = getattr(channel, 'guild', None)
        staff_thread = None
        thread_id = ticket.get('staff_thread_id')
        if thread_id and guild is not None:
            staff_thread = guild.get_thread(thread_id)

        try:
            modmail = None
            if is_modmail(ticket):
                modmail = await ModmailView.load(self.bot, ticket)
            body, authors, truncated = await asyncio.wait_for(
                self.build_payload(channel, staff_thread=staff_thread, modmail=modmail),
                timeout=EXPORT_TIMEOUT)
        except asyncio.TimeoutError:
            logger.error(f"[Tickets] Transcript export timed out after "
                         f"{EXPORT_TIMEOUT}s on channel {getattr(channel, 'id', '?')}")
            return None
        except discord.NotFound:
            logger.info("[Tickets] Channel %s was deleted before its history could be archived",
                        getattr(channel, 'id', '?'))
            return None
        except discord.HTTPException as e:
            logger.error(f"[Tickets] Could not read the history of "
                         f"{getattr(channel, 'id', '?')}: {e}")
            return None
        except Exception as e:  # noqa: BLE001 - archiving never fails a closure
            logger.error(f"[Tickets] Transcript export crashed on channel "
                         f"{getattr(channel, 'id', '?')}: {e}", exc_info=True)
            return None

        # zstd level 19 on a long ticket takes seconds of pure CPU: keep it
        # (and the JSON dump) off the event loop or every pending interaction
        # in the bot ages past Discord's 3 s window (10062).
        def _encode() -> tuple:
            raw = json.dumps(body, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
            return (*compress(raw), len(raw))

        payload, codec, raw_size = await asyncio.to_thread(_encode)

        try:
            row = await db.create_ticket_transcript(
                guild_id=ticket['guild_id'],
                channel_id=ticket['channel_id'],
                ticket_number=ticket['number'],
                panel_id=ticket['panel_id'],
                category_id=ticket['category_id'],
                category_name=category.get('name') or ticket['category_id'],
                owner_id=ticket['owner_id'],
                participants=ticket.get('participants') or [],
                claimed_by=ticket.get('claimed_by'),
                closed_by=closed_by,
                close_reason=ticket.get('close_reason'),
                opened_at=ticket['opened_at'],
                message_count=len(body['messages']),
                truncated=truncated,
                codec=codec,
                payload=payload,
                payload_size=raw_size,
                authors=list(authors.values()),
            )
        except Exception as e:  # noqa: BLE001 - archiving never fails a closure
            logger.error(f"[Tickets] Could not store the transcript of "
                         f"#{ticket.get('number')}: {e}", exc_info=True)
            return None

        stats = getattr(self.bot, 'stats', None)
        if stats is not None:
            stats.incr("ticket.transcript", guild_id=ticket['guild_id'],
                       dims={"codec": codec})
        logger.info(f"[Tickets] Transcript of #{ticket.get('number')}: "
                    f"{len(body['messages'])} messages, {raw_size} -> "
                    f"{len(payload)} bytes ({codec})")
        return row
