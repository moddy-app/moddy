"""
Modmail — tickets opened and answered from Moddy's DMs (``bot.modmail``).

A modmail **is** a ticket (``tickets.source = 'modmail'``): opening, closing,
claiming, escalating, moving, transcripts and ratings all stay in
:class:`~services.ticket_service.TicketService`. This service only owns what a
ticket does not have: finding which server a DM is for, and keeping the DM and
the staff channel in step.

**The relay.** Everything the member writes in the DM is posted in the channel
under their name and avatar (a webhook), everything written in the channel is
sent to the DM as ``<icon> @name: message``. Native replies, edits and deletions
follow. ``modmail_messages`` remembers which message is the copy of which, ids
only.

**Several people by DM.** The staff may add others to the conversation from
their own DMs (``tickets.dm_participants``). What one of them writes goes to the
channel and to the others; what the staff writes goes to all of them.

**What never reaches the member**: a message starting with ``//``, anything in
the staff thread, staff commands, and Moddy's own cards. A note edited into a
normal message is not sent after the fact; a sent message edited into a note is
withdrawn.

**One conversation at a time.** With two of them open a DM would be ambiguous,
so a second one is refused. An import from another bot may still bring several:
the member then says which one they are talking in.

Relayed messages do not go through ``bot.notifications`` (they are a
conversation, not notifications — docs/guides/NOTIFICATIONS.md); every *event*
of the ticket does.

See docs/features/TICKETS.md (Modmail).
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from collections import Counter, OrderedDict
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Tuple
from weakref import WeakValueDictionary

import discord

from modules.tickets import (
    MODMAIL_NOTE_PREFIX,
    MODULE_ID,
    SETTING_CLOSURE_DETECTION,
    can_open,
    default_modmail_open_message,
    dm_members,
    is_modmail,
    render_text,
)
from services.ticket_service import TicketError
from utils.background import spawn
from utils.bot_permissions import can_act_in
from utils.emojis import MESSAGE, REPLY, STATUS_OK
from utils.global_sanctions import is_suspended
from utils.i18n import t
from utils.icon_theme import use_icon_theme_for
from utils.members import get_or_fetch_member

logger = logging.getLogger('moddy.services.modmail')

WEBHOOK_NAME = "Moddy Modmail"
MESSAGE_LIMIT = 2000
#: Files are copied through memory: past these sizes a link is relayed instead.
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_TOTAL_BYTES = 40 * 1024 * 1024
#: The check mark on a message that went through stays this long.
CONFIRM_SECONDS = 4.0
#: One picker answers a burst of messages; what was typed meanwhile is relayed.
PICKER_COOLDOWN = 300.0
#: Messages typed before the conversation was opened that are still passed on.
MAX_PENDING = 50
#: Finding which servers somebody shares with Moddy costs one request per
#: server missing from the member cache.
SERVERS_TTL = 600.0
SERVERS_TIMEOUT = 8.0
SERVERS_CONCURRENCY = 5
#: After Discord refused a webhook in a channel, how long before trying again.
WEBHOOK_BACKOFF = 600.0

_NO_MENTIONS = discord.AllowedMentions.none()
_RELAYED_TYPES = (discord.MessageType.default, discord.MessageType.reply)
_CACHE_SIZE = 5000

#: The line standing for a native reply above a webhook message (a webhook
#: cannot reply). Read back by the transcripts to restore the real reference.
QUOTE_LINE = re.compile(
    r"^-# <:\w+:\d+> \[[^\n]*\]\(https://discord\.com/channels/\d+/\d+/(\d+)\)\n?")

#: The signature at the start of a copy posted without a webhook (see
#: ``staff_prefix``), or the plain ``<icon> @name: `` of the older ones.
SIGNATURE = re.compile(
    rf"^{re.escape(MESSAGE)} (?:\[@\*\*[^\n]*?\*\*\]\(https://discord\.com/users/\d+\)|@\S+):\s")

Blob = Tuple[bytes, str, bool]


class _Lru(OrderedDict):
    """A bounded dict: the oldest entry goes when it is full."""

    def put(self, key, value) -> None:
        self[key] = value
        self.move_to_end(key)
        while len(self) > _CACHE_SIZE:
            self.popitem(last=False)


# --------------------------------------------------------------------------- #
# Pure helpers
# --------------------------------------------------------------------------- #
def is_note(content: Optional[str]) -> bool:
    """A message between staff members, never relayed."""
    return (content or "").lstrip().startswith(MODMAIL_NOTE_PREFIX)


def staff_prefix(user: discord.abc.User) -> str:
    """How a message is signed when it has no webhook: the username, leading to
    the profile."""
    name = discord.utils.escape_markdown(re.sub(r"[][]", "", user.name))
    return f"{MESSAGE} [@**{name}**](https://discord.com/users/{user.id}): "


def signed(prefix: str, text: str) -> str:
    """``text`` after its signature, on a new line when it opens with a block
    (a title, a quote, a list, a code block) that only works at a line start."""
    if prefix and re.match(r"(#{1,3} |-# |>{1,3} |[-*] |\d+\. |```)", text):
        return f"{prefix.rstrip()}\n{text}"
    return f"{prefix}{text}"


def split_text(text: str, limit: int = MESSAGE_LIMIT) -> List[str]:
    """Cut a text into Discord-sized parts, on a line or a word when possible."""
    parts: List[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", limit // 2, limit)
        if cut < 0:
            cut = text.rfind(" ", limit // 2, limit)
        if cut < 0:
            cut = limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n") if text[cut:cut + 1] == "\n" else text[cut:].lstrip(" ")
    if text or not parts:
        parts.append(text)
    return parts


def webhook_name(user: discord.abc.User) -> str:
    """The member's display name, as a webhook may carry it.

    Discord refuses a webhook name containing "discord" or "clyde".
    """
    name = getattr(user, 'display_name', None) or user.name
    name = re.sub(r"(?i)(d)(iscord)|(c)(lyde)",
                  lambda m: (m[1] or m[3]) + "." + (m[2] or m[4]), name).strip()
    return name[:80] or str(user.id)


def excerpt(text: str, limit: int = 80) -> str:
    """One harmless line of a message, for the quote above a reply."""
    text = re.sub(r"<a?:(\w+):\d+>", r":\1:", text)
    text = re.sub(r"https?://", "", text)
    text = re.sub(r"[\[\]()`*_~|\\]", "", text)
    text = re.sub(r"<([@#]|/|t:)[^>]*>", "…", text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def link_line(name: str, url: str) -> str:
    return f"[{re.sub(r'[][]', '', name)}]({url})"


class ModmailService:
    """Routes DMs to tickets, and keeps both copies of a conversation alike."""

    def __init__(self, bot):
        self.bot = bot
        self._locks: "WeakValueDictionary[int, asyncio.Lock]" = WeakValueDictionary()
        self._webhooks = _Lru()           # channel_id -> webhook
        self._no_webhook = _Lru()         # channel_id -> monotonic deadline
        self._is_modmail = _Lru()         # channel_id -> bool (never changes)
        self._seen = _Lru()               # DM message ids already handled
        self._servers = _Lru()            # user_id -> (deadline, [guild ids])
        self._pickers = _Lru()            # user_id -> monotonic of the last picker
        self._selected = _Lru()           # user_id -> channel_id (several modmails)

    def _lock(self, key: int) -> asyncio.Lock:
        """One lock per member (DM side) or per channel (staff side): messages
        are relayed one after the other, in the order they were written."""
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    # ------------------------------------------------------------------ #
    # Which conversation
    # ------------------------------------------------------------------ #
    async def open_modmails(self, user_id: int) -> List[Dict[str, Any]]:
        """This member's open modmails whose channel still exists."""
        if not self.bot.db:
            return []
        kept = []
        for ticket in await self.bot.db.list_user_modmails(user_id):
            guild = self.bot.get_guild(ticket.get('channel_guild_id') or ticket['guild_id'])
            if guild is None or self.bot.get_guild(ticket['guild_id']) is None:
                continue  # Moddy left: must not block the member for ever
            if guild.get_channel(ticket['channel_id']) is None:
                if not guild.unavailable:
                    await self.bot.tickets.forget_channel(ticket['channel_id'])
                    continue
            kept.append(ticket)
        return kept

    async def is_modmail_channel(self, channel_id: int) -> bool:
        """Whether this open ticket is a modmail. One query per channel, ever.
        The thread of a conversation with Brocoli is relayed the same way."""
        if self._brocoli is not None and self._brocoli.is_thread(channel_id):
            return True
        if not self.bot.db or not self.bot.tickets.is_open_ticket_channel(channel_id):
            return False
        known = self._is_modmail.get(channel_id)
        if known is None:
            ticket = await self.bot.tickets.get_ticket(channel_id)
            known = is_modmail(ticket)
            # Before the ticket cache is hydrated every channel ends up here,
            # and one that becomes a ticket later would be remembered wrong.
            if ticket is not None:
                self._is_modmail.put(channel_id, known)
        return known

    @property
    def _brocoli(self):
        """The team's threads of the conversations with Brocoli."""
        return getattr(getattr(self.bot, 'brocoli_dm', None), 'threads', None)

    async def _conversation(self, channel_id: int) -> Optional[Dict[str, Any]]:
        """The modmail of a channel, or the Brocoli conversation of a thread."""
        ticket = await self.bot.tickets.get_ticket(channel_id)
        if ticket is None and self._brocoli is not None:
            return await self._brocoli.conversation(channel_id)
        return ticket

    def _channel(self, ticket: Dict[str, Any]) -> Optional[discord.abc.Messageable]:
        return ticket.get('channel') or self.bot.tickets.ticket_channel(ticket)

    async def _pick_target(self, tickets: List[Dict[str, Any]], message: discord.Message
                           ) -> Optional[Dict[str, Any]]:
        """Which of the member's conversations this DM belongs to, if it is clear."""
        if len(tickets) == 1:
            return tickets[0]
        by_channel = {ticket['channel_id']: ticket for ticket in tickets}
        reference = getattr(message.reference, 'message_id', None)
        if reference:
            for link in await self.bot.db.modmail_links_by_dm_message(reference):
                if link['channel_id'] in by_channel:
                    return by_channel[link['channel_id']]
        return by_channel.get(self._selected.get(message.author.id))

    async def servers_for(self, user_id: int) -> List[discord.Guild]:
        """The servers this person may contact by modmail, by name.

        Only the servers that switched it on are looked at; membership comes
        from the cache first, then from Discord within a bounded time. The
        answer is kept ten minutes, empty ones included: a DM from a stranger
        must not cost requests every time.
        """
        now = time.monotonic()
        cached = self._servers.get(user_id)
        if cached and cached[0] > now:
            return [g for g in map(self.bot.get_guild, cached[1]) if g is not None]

        manager = getattr(self.bot, 'module_manager', None)
        candidates = []
        for guild_id, modules in list(getattr(manager, 'active_modules', {}).items()):
            module = modules.get(MODULE_ID)
            guild = self.bot.get_guild(guild_id)
            if module is not None and guild is not None and not guild.unavailable \
                    and getattr(module, 'modmail_active', False):
                candidates.append((guild, module))

        gate = asyncio.Semaphore(SERVERS_CONCURRENCY)
        found: List[discord.Guild] = []

        async def check(guild: discord.Guild, module) -> None:
            member = guild.get_member(user_id)
            if member is None:
                async with gate:
                    member = await get_or_fetch_member(guild, user_id)
            if member is not None and self.categories_for(module, member) \
                    and not await is_suspended(self.bot, guild_id=guild.id):
                found.append(guild)

        complete = True
        if candidates:
            tasks = [asyncio.ensure_future(check(*pair)) for pair in candidates]
            done, late = await asyncio.wait(tasks, timeout=SERVERS_TIMEOUT)
            for task in late:
                task.cancel()
            complete = not late
            for task in done:
                if task.exception() is not None:
                    complete = False
                    logger.warning(f"[Modmail] Membership check failed for "
                                   f"{user_id}: {task.exception()}")
        found.sort(key=lambda g: g.name.casefold())
        if complete:
            self._servers.put(user_id, (now + SERVERS_TTL, [g.id for g in found]))
        return found

    def forget_servers(self, user_id: int) -> None:
        """Somebody joined a server: their list is out of date."""
        self._servers.pop(user_id, None)

    @staticmethod
    def categories_for(module, member: discord.Member) -> List[Dict[str, Any]]:
        """The modmail categories this member may pick."""
        return [c for c in module.open_categories(module.modmail) if can_open(member, c)]

    # ------------------------------------------------------------------ #
    # Opening
    # ------------------------------------------------------------------ #
    async def open(self, member: discord.Member, panel: Dict[str, Any],
                   category: Dict[str, Any]) -> discord.TextChannel:
        """Open the ticket and tell the member, in their DM, that it is.

        The body of the ``tickets.open_modmail`` action; call that one.
        """
        from utils.modmail_views import build_opened_card

        tickets = self.bot.tickets
        channel = await tickets.open_ticket(member, panel, category)
        self._is_modmail.put(channel.id, True)
        ticket = await tickets.get_ticket(channel.id)
        locale = await tickets.ticket_locale(member.guild)
        body = render_text(
            category.get('open_message') or default_modmail_open_message(locale),
            member=member, guild=member.guild, category=category,
            number=ticket['number'])
        arrived = await tickets._dm_owner(
            channel, ticket,
            build_opened_card(member.guild, ticket, category, body, locale),
            kind="modmail.opened", category=category, locale=locale)
        if not arrived:
            await self._tell_staff(channel, 'opening_dm_closed',
                                   await tickets.ticket_locale(channel.guild))
        return channel

    async def open_from_dm(self, user: discord.abc.User, guild: discord.Guild,
                           category_id: str, picker: discord.Message, locale: str):
        """The member picked a category: open, then pass on what they had
        already written. Returns the :class:`~actions.spec.ActionResult`."""
        from actions import runner
        from actions.spec import ActionContext, Actor

        async with self._lock(user.id):
            member = guild.get_member(user.id) or await get_or_fetch_member(guild, user.id)
            pending = await self._written_before(user, picker)
            result = await runner.run(
                "tickets.open_modmail",
                ActionContext(bot=self.bot, guild=guild, channel=None, locale=locale,
                              actor=Actor(surface="button", member=member, user_id=user.id)),
                {"category": category_id})
            if result.ok:
                self._pickers.pop(user.id, None)
                # They may also follow somebody else's conversation.
                self._selected.put(user.id, result.native.id)
                await self._leave_brocoli(user.id)
                await self._relay_pending(pending, result.native.id)
            return result

    async def select(self, user: discord.abc.User, channel_id: int,
                     picker: discord.Message) -> Dict[str, Any]:
        """The member chose which of their open modmails they are talking in."""
        async with self._lock(user.id):
            ticket = next((x for x in await self.open_modmails(user.id)
                           if x['channel_id'] == channel_id), None)
            if ticket is None:
                raise TicketError('modules.tickets.modmail.errors.closed')
            self._selected.put(user.id, channel_id)
            self._pickers.pop(user.id, None)
            await self._leave_brocoli(user.id)
            await self._relay_pending(await self._written_before(user, picker), channel_id)
            return ticket

    async def _leave_brocoli(self, user_id: int) -> None:
        """Choosing a team in the DM ends a conversation with Brocoli there:
        what follows is meant for that team."""
        brocoli = getattr(self.bot, 'brocoli_dm', None)
        if brocoli is not None:
            await brocoli.end(user_id)

    async def start_from_server(self, member: discord.Member) -> discord.Message:
        """The server message's button: send the member their picker by DM."""
        from notifications.models import NotificationContent, NotificationSource
        from utils.emojis import TICKET
        from utils.modmail_views import build_category_picker

        guild = member.guild
        module = await self.bot.tickets.get_module(guild.id)
        if not module or not module.modmail_active:
            raise TicketError('modules.tickets.modmail.errors.inactive')
        categories = self.categories_for(module, member)
        if not categories:
            raise TicketError('modules.tickets.errors.cannot_open')
        await self.bot.tickets._require_no_open_modmail(member.id)

        locale = await self.member_locale(member.id, guild)
        # Set before sending: a first message typed at once must not get a
        # second picker.
        self._pickers.put(member.id, time.monotonic())
        result = await self.bot.notifications.send_dm(
            member,
            content=NotificationContent(
                title=t('modules.tickets.modmail.picker.title', locale=locale),
                body=t('modules.tickets.modmail.picker.category_description',
                       locale=locale, server="{server}"),
                icon=TICKET, template_id="tickets.dm.modmail.start"),
            variables={"server": guild.name},
            source=NotificationSource.service_guild("tickets", guild.id),
            view=build_category_picker(guild, categories, locale),
            locale=locale)
        if not result.delivered:
            self._pickers.pop(member.id, None)
            raise TicketError('modules.tickets.modmail.errors.dm_closed' if result.forbidden
                              else 'modules.tickets.errors.unavailable')
        return result.message

    async def member_locale(self, user_id: int, guild: Optional[discord.Guild] = None) -> str:
        """The language to answer a DM in: a message, unlike a click, does not
        say the member's. Their /preferences choice, else the server's."""
        from utils.user_preferences import get_language_override
        override = get_language_override(user_id)
        if override:
            return override
        return await self.bot.tickets.ticket_locale(guild) if guild else "en-US"

    # ------------------------------------------------------------------ #
    # DM -> channel
    # ------------------------------------------------------------------ #
    async def on_member_message(self, message: discord.Message) -> None:
        """Somebody wrote to Moddy: relay it, or ask who it is for."""
        user = message.author
        if message.type not in _RELAYED_TYPES or not self.bot.db:
            return
        if await is_suspended(self.bot, user_id=user.id):
            return
        async with self._lock(user.id):
            if message.id in self._seen:
                return  # already passed on by the opening that held the lock
            tickets = await self.open_modmails(user.id)
            if not tickets:
                await self._offer_servers(message)
                return
            ticket = await self._pick_target(tickets, message)
            if ticket is None:
                await self._offer_conversations(message, tickets)
                return
            await self._relay_from_member(message, ticket)

    def _picker_pending(self, user_id: int) -> bool:
        asked = self._pickers.get(user_id)
        return asked is not None and time.monotonic() - asked < PICKER_COOLDOWN

    async def _offer_servers(self, message: discord.Message) -> None:
        """Ask which server the message is for. Silent when there is none."""
        from utils.modmail_views import build_category_picker, build_server_picker

        user = message.author
        if self._picker_pending(user.id):
            return
        guilds = await self.servers_for(user.id)
        if not guilds:
            return
        locale = await self.member_locale(user.id, guilds[0])
        if len(guilds) == 1:
            categories = await self.categories_in(guilds[0], user.id)
            if not categories:
                return
            view = build_category_picker(guilds[0], categories, locale)
        else:
            view = build_server_picker(guilds, locale)
        await self._answer_with_picker(message, view)

    async def categories_in(self, guild: discord.Guild, user_id: int) -> List[Dict[str, Any]]:
        """The categories ``user_id`` may pick in ``guild`` right now."""
        module = await self.bot.tickets.get_module(guild.id)
        member = guild.get_member(user_id) or await get_or_fetch_member(guild, user_id)
        if not module or not module.modmail_active or member is None:
            return []
        return self.categories_for(module, member)

    async def _offer_conversations(self, message: discord.Message,
                                   tickets: List[Dict[str, Any]]) -> None:
        from utils.modmail_views import build_conversation_picker
        if self._picker_pending(message.author.id):
            return
        locale = await self.member_locale(
            message.author.id, self.bot.get_guild(tickets[0]['guild_id']))
        await self._answer_with_picker(
            message, build_conversation_picker(self.bot, tickets, locale))

    async def _answer_with_picker(self, message: discord.Message, view) -> None:
        """Send the picker as a reply: that reference is how the click finds,
        even after a restart, the messages still waiting to be passed on."""
        try:
            with use_icon_theme_for(message.author.id):
                await message.reply(view=view, mention_author=False)
        except discord.HTTPException as e:
            logger.info(f"[Modmail] Could not answer {message.author.id}: {e}")
            return
        self._pickers.put(message.author.id, time.monotonic())

    async def _written_before(self, user: discord.abc.User, picker: discord.Message
                              ) -> List[discord.Message]:
        """What the member wrote before choosing: the message the picker answers
        and what followed it.

        Stops at the first message Moddy sent after the picker. Past that point
        an old picker could reach into another conversation, and hand one
        server what was written to another.
        """
        channel = picker.channel
        pending: List[discord.Message] = []
        reference = getattr(picker.reference, 'message_id', None)
        try:
            if reference:
                try:
                    first = await channel.fetch_message(reference)
                    if first.author.id == user.id:
                        pending.append(first)
                except discord.NotFound:
                    pass
            async for message in channel.history(
                    after=picker if not reference else discord.Object(reference),
                    limit=MAX_PENDING, oldest_first=True):
                if message.id == picker.id:
                    continue
                if message.author.id != user.id:
                    break
                pending.append(message)
        except discord.HTTPException as e:
            logger.warning(f"[Modmail] Could not read back the DM of {user.id}: {e}")
        return [m for m in pending
                if m.id not in self._seen and m.type in _RELAYED_TYPES]

    async def _relay_pending(self, messages: Sequence[discord.Message],
                             channel_id: int) -> None:
        ticket = await self.bot.tickets.get_ticket(channel_id)
        for message in messages:
            if ticket is None:
                return
            await self._relay_from_member(message, ticket)

    async def _relay_from_member(self, message: discord.Message,
                                 ticket: Dict[str, Any]) -> None:
        """Post one DM in the staff channel. The caller holds the member's lock."""
        self._seen.put(message.id, True)
        user = message.author
        guild = self.bot.get_guild(ticket['guild_id'])
        # While Brocoli answers, the copy in the thread is none of the person's business.
        silent = 'team' in ticket and not ticket['team']
        if not self._may_write(ticket, user.id):
            await self._tell_member(message, 'read_only', guild)
            return
        channel = self._channel(ticket)
        if channel is None:  # the server is unavailable for now
            await self._tell_member(message, 'not_sent', guild)
            return
        locale = await self.bot.tickets.ticket_locale(channel.guild)
        text, attachments = self._describe(message, locale)
        if not text and not attachments:
            if not silent:
                await self._tell_member(message, 'unsupported', guild)
            return
        side = _StaffSide(self, channel, user)
        await side.prepare()
        quote = await side.quote(message, locale)
        blobs, links = await self._files(
            attachments, min(channel.guild.filesize_limit, MAX_FILE_BYTES), locale)
        sent, error = await self._post(side, quote + text, blobs, links, attachments, locale)
        await self.bot.db.add_modmail_links(
            channel.id, [(copy, message.id) for copy in sent], from_member=True,
            user_id=user.id)
        if error is not None:
            logger.warning(f"[Modmail] Could not relay a DM of {user.id} to channel "
                           f"{channel.id}: {error}")
            if not silent:
                await self._tell_member(message, 'not_sent', guild)
            return
        others = [uid for uid in dm_members(ticket) if uid != user.id]
        if others:
            answered = await side.answered(message)
            for uid in others:
                error = await self._send_to(
                    ticket, uid, user, sent[-1], answered, text, blobs, links,
                    attachments, locale)
                if error is not None:
                    logger.info(f"[Modmail] {uid} did not get a message of {user.id} "
                                f"in {channel.id}: {error}")
        if not silent:
            self._confirm(message)
        if 'team' in ticket:
            return  # not a ticket
        follow_up = getattr(self.bot, 'ticket_follow_up', None)
        if follow_up is not None and user.id == ticket['owner_id']:
            follow_up.heard(channel, message)
        await self._feed_closure_detector(channel, ticket, message.content)

    @staticmethod
    def _may_write(ticket: Dict[str, Any], user_id: int) -> bool:
        """Whether what this person writes by DM still goes to the conversation:
        an escalation can leave the people who were added in read-only."""
        if user_id == ticket['owner_id']:
            return True
        return user_id in dm_members(ticket) and not (
            ticket.get('escalated') and ticket.get('escalation_mute'))

    async def _send_to(self, ticket: Dict[str, Any], user_id: int, author: discord.abc.User,
                       channel_message: int, answered: Optional[int], text: str,
                       blobs: List[Blob], links: List[str],
                       attachments: Sequence[discord.Attachment], locale: str
                       ) -> Optional[discord.HTTPException]:
        """Copy one message of the conversation to somebody's DM. Returns what
        stopped it. ``answered`` is the channel message it replies to."""
        try:
            side = await self._member_side(ticket, author, user_id)
            await side.answer_to(answered)
        except discord.HTTPException as e:
            return e
        with use_icon_theme_for(user_id):
            sent, error = await self._post(side, text, blobs, links, attachments, locale)
        await self.bot.db.add_modmail_links(
            ticket['channel_id'], [(channel_message, copy) for copy in sent],
            from_member=False, user_id=user_id)
        return error

    async def _feed_closure_detector(self, channel, ticket, content: str) -> None:
        """The detector listens to the channel, where the member is a webhook."""
        detector = getattr(self.bot, 'ticket_closure', None)
        if detector is None or not detector.looks_like_closure(content):
            return
        try:
            if await self.bot.tickets.setting(ticket['guild_id'], SETTING_CLOSURE_DETECTION):
                await detector.consider(
                    SimpleNamespace(channel=channel, content=content), ticket)
        except Exception as e:  # noqa: BLE001 - a suggestion is optional
            logger.warning(f"[Modmail] Closure detection failed in {channel.id}: {e}")

    # ------------------------------------------------------------------ #
    # Channel -> DM
    # ------------------------------------------------------------------ #
    async def on_staff_message(self, message: discord.Message) -> None:
        """Somebody wrote in a modmail channel: send it to the member."""
        if message.type not in _RELAYED_TYPES or is_note(message.content):
            return
        if not await self.is_modmail_channel(message.channel.id):
            return
        async with self._lock(message.channel.id):
            ticket = await self.bot.tickets.get_ticket(message.channel.id)
            if is_modmail(ticket) and ticket['status'] == 'open':
                await self._relay_from_staff(message, ticket)

    async def _relay_from_staff(self, message: discord.Message,
                                ticket: Dict[str, Any]) -> None:
        guild = message.guild
        locale = await self.bot.tickets.ticket_locale(guild)
        text, attachments = self._describe(message, locale)
        if not text and not attachments:
            await self._tell_staff(message.channel, 'unsupported_staff', locale, message)
            return
        blobs, links = await self._files(
            attachments, discord.utils.DEFAULT_FILE_SIZE_LIMIT_BYTES, locale)
        # A reply to a note finds no copy, and says nothing of it.
        answered = (getattr(message.reference, 'message_id', None)
                    if message.type is discord.MessageType.reply else None)
        missed = False
        for uid in dm_members(ticket):
            error = await self._send_to(ticket, uid, message.author, message.id, answered,
                                        text, blobs, links, attachments, locale)
            if error is None:
                continue
            missed = True
            logger.info(f"[Modmail] Could not DM {uid}: {error}")
            if uid != ticket['owner_id']:
                key = 'participant_missed'
            elif isinstance(error, discord.Forbidden):
                key = 'dm_closed'
            else:
                key = 'not_sent_staff'
            await self._tell_staff(message.channel, key, locale, message, who=f"<@{uid}>")
        if not missed:
            self._confirm(message)

    async def _member_side(self, ticket: Dict[str, Any], author,
                           user_id: Optional[int] = None) -> "_MemberSide":
        user_id = user_id or ticket['owner_id']
        user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
        dm = user.dm_channel or await user.create_dm()
        return _MemberSide(self.bot.db, dm, author, user_id, ticket['owner_id'])

    async def _copies_by_reader(self, ticket: Dict[str, Any], message_ids: Sequence[int]
                                ) -> Dict[int, List[Dict[str, Any]]]:
        """The DM copies of channel messages, by whose DM holds them. The DM a
        message was written in is not a copy."""
        readers: Dict[int, List[Dict[str, Any]]] = {}
        for message_id in message_ids:
            for link in await self.bot.db.modmail_links_by_channel_message(message_id):
                if not link['from_member']:
                    readers.setdefault(link.get('user_id') or ticket['owner_id'],
                                       []).append(link)
        return readers

    async def _withdraw_from(self, ticket: Dict[str, Any],
                             readers: Dict[int, List[Dict[str, Any]]]) -> None:
        for uid, links in readers.items():
            try:
                side = await self._member_side(ticket, None, uid)
            except discord.HTTPException as e:
                logger.info(f"[Modmail] No DM with {uid}: {e}")
                continue
            await self._withdraw(side, links, 'dm_message_id')

    async def _update_readers(self, ticket: Dict[str, Any], message: discord.Message,
                              readers: Dict[int, List[Dict[str, Any]]], locale: str) -> None:
        """Bring the DM copies of an edited message in line, except for people
        who are no longer in the conversation."""
        for uid, links in readers.items():
            if uid not in dm_members(ticket):
                continue
            anchor = links[-1]['channel_message_id']
            try:
                side = await self._member_side(ticket, message.author, uid)
            except discord.HTTPException as e:
                logger.info(f"[Modmail] No DM with {uid}: {e}")
                continue
            with use_icon_theme_for(uid):
                await self._sync_copies(
                    side, [link['dm_message_id'] for link in links], message, locale,
                    ticket['channel_id'], lambda copy: (anchor, copy),
                    from_member=False, user_id=uid)

    # ------------------------------------------------------------------ #
    # Edits and deletions
    # ------------------------------------------------------------------ #
    async def on_member_edit(self, message: discord.Message) -> None:
        async with self._lock(message.author.id):
            links = [link for link in
                     await self.bot.db.modmail_links_by_dm_message(message.id)
                     if link['from_member']]
            ticket = await self._conversation(links[0]['channel_id']) if links else None
            channel = self._channel(ticket) if ticket and ticket['status'] == 'open' else None
            if channel is None or not self._may_write(ticket, message.author.id):
                return
            locale = await self.bot.tickets.ticket_locale(channel.guild)
            readers = await self._copies_by_reader(
                ticket, [link['channel_message_id'] for link in links])
            side = _StaffSide(self, channel, message.author)
            await side.prepare()
            await self._sync_copies(
                side, [link['channel_message_id'] for link in links], message,
                locale, channel.id, lambda copy: (copy, message.id), from_member=True,
                user_id=message.author.id)
            await self._update_readers(ticket, message, readers, locale)

    async def on_staff_edit(self, message: discord.Message) -> None:
        if not await self.is_modmail_channel(message.channel.id):
            return
        async with self._lock(message.channel.id):
            ticket = await self._conversation(message.channel.id)
            readers = await self._copies_by_reader(ticket, [message.id]) if ticket else {}
            if not readers:
                return  # a note, or a message that was never sent
            if is_note(message.content):
                await self._withdraw_from(ticket, readers)
                return
            await self._update_readers(
                ticket, message, readers,
                await self.bot.tickets.ticket_locale(message.guild))

    async def on_member_delete(self, message_id: int, user_id: Optional[int] = None) -> None:
        """The member deleted a message: it goes from the channel too, leaving a
        trace that says so and nothing of what it said.

        ``user_id``, when known, makes the deletion wait for a relay in progress.
        """
        async with self._lock(user_id or message_id):
            await self._delete_from_channel(message_id)

    async def _delete_from_channel(self, message_id: int) -> None:
        links = [link for link in await self.bot.db.modmail_links_by_dm_message(message_id)
                 if link['from_member']]
        ticket = await self._conversation(links[0]['channel_id']) if links else None
        channel = self._channel(ticket) if ticket and ticket['status'] == 'open' else None
        if channel is None:
            return
        from utils.modmail_views import build_deleted_trace

        # The other DMs first: deleting the channel's copy comes back as an event.
        await self._withdraw_from(ticket, await self._copies_by_reader(
            ticket, [link['channel_message_id'] for link in links]))
        side = _StaffSide(self, channel, None)
        await side.prepare()
        await self._withdraw(side, links, 'channel_message_id')
        locale = await self.bot.tickets.ticket_locale(channel.guild)
        try:
            trace = await channel.send(view=build_deleted_trace(locale))
        except discord.HTTPException as e:
            logger.warning(f"[Modmail] No deletion trace in {channel.id}: {e}")
            return
        # Linked like the message it stands for: it belongs to the conversation
        # the transcript shows, not to the staff's notes.
        await self.bot.db.add_modmail_links(
            channel.id, [(trace.id, message_id)], from_member=True,
            user_id=links[0].get('user_id'))

    async def on_staff_delete(self, channel_id: int, message_ids: Sequence[int]) -> None:
        """A staff message was deleted: withdraw it from the member's DM."""
        if not await self.is_modmail_channel(channel_id):
            return
        async with self._lock(channel_id):  # after the relay, if it is still going
            ticket = await self._conversation(channel_id)
            if ticket:
                await self._withdraw_from(
                    ticket, await self._copies_by_reader(ticket, message_ids))

    async def _withdraw(self, side, links: List[Dict[str, Any]], key: str) -> None:
        """Delete copies. The links go first: our own deletion comes back as an event."""
        await self.bot.db.remove_modmail_links(
            [(link['channel_message_id'], link['dm_message_id']) for link in links])
        for link in links:
            try:
                await side.delete(link[key])
            except discord.NotFound:
                pass
            except discord.HTTPException as e:
                logger.warning(f"[Modmail] Could not delete copy {link[key]}: {e}")

    async def _sync_copies(self, side, copies: List[int],
                           message: discord.Message, locale: str,
                           channel_id: int, pair, *, from_member: bool, user_id: int) -> None:
        """Bring the copies of an edited message in line with it.

        The files are on the last copy. An edit can only remove some, so they
        are kept or dropped there, never sent again.
        """
        try:
            last = await side.fetch(copies[-1])
        except discord.NotFound:
            return
        except discord.HTTPException as e:
            logger.warning(f"[Modmail] Could not read copy {copies[-1]}: {e}")
            return
        side.match(last)
        text, attachments = self._describe(message, locale)
        text = await side.quote(message, locale) + text
        wanted = Counter(a.filename for a in attachments)
        kept = []
        for attachment in last.attachments:
            if wanted[attachment.filename] > 0:
                wanted[attachment.filename] -= 1
                kept.append(attachment)
        # What the copy does not hold had been passed on as a link.
        links = [link_line(a.filename, a.url) for a in attachments if wanted[a.filename] > 0]
        if links:
            links.insert(0, t('modules.tickets.modmail.too_big', locale=locale))
        parts = side.parts("\n".join(filter(None, [text, *links])))

        # Fewer parts than copies: drop the middle ones, never the one with the files.
        gone = copies[len(parts) - 1:-1] if len(parts) < len(copies) else []
        if gone:
            copies = [c for c in copies if c not in gone]
            await self._withdraw(side, [
                dict(zip(('channel_message_id', 'dm_message_id'), pair(c))) for c in gone],
                'channel_message_id' if from_member else 'dm_message_id')
        try:
            for copy, part in zip(copies, parts):
                await side.edit(
                    copy, part or None, webhook=bool(last.webhook_id),
                    attachments=(kept if copy == last.id
                                 and len(kept) != len(last.attachments) else None))
            for part in parts[len(copies):]:
                extra = await side.send(part, [], False)
                await self.bot.db.add_modmail_links(
                    channel_id, [pair(extra.id)], from_member=from_member, user_id=user_id)
        except discord.HTTPException as e:
            logger.warning(f"[Modmail] Could not update the copies of an edited "
                           f"message in {channel_id}: {e}")

    # ------------------------------------------------------------------ #
    # Content
    # ------------------------------------------------------------------ #
    @staticmethod
    def _describe(message: discord.Message, locale: str
                  ) -> Tuple[str, List[discord.Attachment]]:
        """What a message says, as text and files: stickers, forwards and polls
        cannot be sent again as such."""
        lines = []
        attachments = list(message.attachments)
        content = message.content or ""
        guild = message.guild
        if guild is not None:
            # A role means nothing in a DM, where Discord shows its raw id.
            content = re.sub(
                r"<@&(\d+)>",
                lambda m: f"@{role.name}" if (role := guild.get_role(int(m[1]))) else m[0],
                content)
        if content:
            lines.append(content)
        for snapshot in getattr(message, 'message_snapshots', None) or ():
            lines.append(t('modules.tickets.modmail.forwarded', locale=locale))
            lines += [f"> {line}" for line in (snapshot.content or "").splitlines()]
            attachments += snapshot.attachments
        for sticker in message.stickers:
            lines.append(link_line(sticker.name, sticker.url))
        poll = getattr(message, 'poll', None)
        if poll is not None:
            lines.append(f"**{poll.question}**")
            lines += [f"- {answer.text}" for answer in poll.answers]
        return "\n".join(lines), attachments

    async def _files(self, attachments: Sequence[discord.Attachment], limit: int,
                     locale: str) -> Tuple[List[Blob], List[str]]:
        """``(files to send, lines for those that are too big)``."""
        blobs: List[Blob] = []
        links: List[str] = []
        total = 0
        for attachment in attachments:
            if attachment.size <= limit and total + attachment.size <= MAX_TOTAL_BYTES:
                try:
                    blobs.append((await attachment.read(), attachment.filename,
                                  attachment.is_spoiler()))
                    total += attachment.size
                    continue
                except (discord.HTTPException, asyncio.TimeoutError) as e:
                    logger.info(f"[Modmail] Could not read an attachment: {e}")
            links.append(link_line(attachment.filename, attachment.url))
        if links:
            links.insert(0, t('modules.tickets.modmail.too_big', locale=locale))
        return blobs, links

    @staticmethod
    async def _post(side, text: str, blobs: List[Blob], links: List[str],
                    attachments: Sequence[discord.Attachment], locale: str
                    ) -> Tuple[List[int], Optional[discord.HTTPException]]:
        """Send a message in as many parts as needed, its files with the last.

        Returns the ids sent and what stopped it, if anything did.
        """
        sent: List[int] = []
        parts = side.parts("\n".join(filter(None, [text, *links])))
        try:
            for index, part in enumerate(parts):
                files = blobs if index == len(parts) - 1 else []
                try:
                    copy = await side.send(part, files, index == 0)
                except discord.HTTPException as e:
                    if e.status != 413 or not files:
                        raise
                    # Refused for its size whatever we computed: links instead.
                    if part:
                        sent.append((await side.send(part, [], index == 0)).id)
                    fallback = [t('modules.tickets.modmail.too_big', locale=locale),
                                *(link_line(a.filename, a.url) for a in attachments)]
                    for extra in side.parts("\n".join(fallback)):
                        sent.append((await side.send(extra, [], False)).id)
                    continue
                sent.append(copy.id)
        except discord.HTTPException as e:
            return sent, e
        return sent, None

    # ------------------------------------------------------------------ #
    # Feedback
    # ------------------------------------------------------------------ #
    def _confirm(self, message: discord.Message) -> None:
        """A check mark on a message that went through, gone after a moment."""
        async def blink() -> None:
            try:
                await message.add_reaction(STATUS_OK)
                await asyncio.sleep(CONFIRM_SECONDS)
                await message.remove_reaction(STATUS_OK, self.bot.user)
            except discord.HTTPException as e:
                logger.debug(f"[Modmail] No check mark on {message.id}: {e}")

        spawn(blink(), name="modmail-confirm")

    async def _tell_member(self, message: discord.Message, key: str,
                           guild: discord.Guild) -> None:
        from utils.modmail_views import build_problem
        locale = await self.member_locale(message.author.id, guild)
        try:
            with use_icon_theme_for(message.author.id):
                await message.reply(view=build_problem(key, locale), mention_author=False)
        except discord.HTTPException as e:
            logger.info(f"[Modmail] Could not warn {message.author.id}: {e}")

    async def _tell_staff(self, channel: discord.TextChannel, key: str, locale: str,
                          message: Optional[discord.Message] = None, **values: str) -> None:
        """Say, under the message it concerns, that somebody did not get it."""
        from utils.modmail_views import build_problem
        view = build_problem(key, locale, **values)
        try:
            if message is not None:
                await message.reply(view=view, mention_author=False,
                                    allowed_mentions=_NO_MENTIONS)
            else:
                await channel.send(view=view)
        except discord.HTTPException as e:
            logger.warning(f"[Modmail] Could not warn the staff in {channel.id}: {e}")

    # ------------------------------------------------------------------ #
    # Webhook
    # ------------------------------------------------------------------ #
    async def webhook(self, channel: discord.TextChannel, *, fresh: bool = False
                      ) -> Optional[discord.Webhook]:
        """The channel's own webhook, created on first use. ``None`` when Moddy
        may not have one there: the relay then posts plain messages. A thread is
        written to with its parent's."""
        if isinstance(channel, discord.Thread):
            channel = channel.parent
            if channel is None:
                return None
        if fresh:
            self._webhooks.pop(channel.id, None)
        cached = self._webhooks.get(channel.id)
        if cached is not None:
            return cached
        if self._no_webhook.get(channel.id, 0) > time.monotonic():
            return None
        if can_act_in(channel, channel.guild.me, ["view_channel", "manage_webhooks"]):
            try:
                hook = next((w for w in await channel.webhooks()
                             if w.name == WEBHOOK_NAME and w.token), None)
                if hook is None:
                    hook = await channel.create_webhook(
                        name=WEBHOOK_NAME, reason="Moddy modmail: member messages")
                self._webhooks.put(channel.id, hook)
                return hook
            except discord.HTTPException as e:
                logger.warning(f"[Modmail] No webhook in {channel.id}: {e}")
        self._no_webhook.put(channel.id, time.monotonic() + WEBHOOK_BACKOFF)
        return None


def _as_files(blobs: Sequence[Blob]) -> List[discord.File]:
    # Built for each attempt: discord.py closes a file once it was sent.
    return [discord.File(io.BytesIO(data), filename=name, spoiler=spoiler)
            for data, name, spoiler in blobs]


class _StaffSide:
    """The staff channel, written to as the member."""

    def __init__(self, service: ModmailService, channel: discord.TextChannel,
                 user: Optional[discord.abc.User]):
        self.service = service
        self.channel = channel
        self.user = user
        self.hook: Optional[discord.Webhook] = None
        self.reference: Optional[discord.MessageReference] = None
        # What the webhook of a parent channel needs to reach a thread.
        self.where = {'thread': channel} if isinstance(channel, discord.Thread) else {}

    async def prepare(self) -> None:
        self.hook = await self.service.webhook(self.channel)

    def match(self, copy: discord.Message) -> None:
        """Write as the existing copy was written: a message posted without a
        webhook keeps its signature even if Moddy got one since."""
        if not copy.webhook_id:
            self.hook = None

    async def answered(self, message: discord.Message) -> Optional[int]:
        """The channel message a DM replies to. ``None`` for one of Moddy's cards:
        there is nothing to point at in the channel."""
        reference = getattr(message.reference, 'message_id', None)
        if not reference or message.type is not discord.MessageType.reply:
            return None
        links = await self.service.bot.db.modmail_links_by_dm_message(reference)
        return next((link['channel_message_id'] for link in links
                     if link['channel_id'] == self.channel.id), None)

    async def quote(self, message: discord.Message, locale: str) -> str:
        """Carry a native reply over. A webhook cannot reply, so the message it
        answers is quoted on a small line that leads to it."""
        answered = await self.answered(message)
        if answered is None:
            return ""
        target = self.channel.get_partial_message(answered)
        if self.hook is None:
            self.reference = target.to_reference(fail_if_not_exists=False)
            return ""
        label = t('modules.tickets.modmail.reply_unknown', locale=locale)
        try:
            original = await target.fetch()
            said = excerpt(SIGNATURE.sub("", QUOTE_LINE.sub("", original.content or "")))
            label = excerpt(original.author.display_name, 32) + (f" · {said}" if said else "")
        except discord.HTTPException:
            pass
        return f"-# {REPLY} [{label}]({target.jump_url})\n"

    def _prefix(self) -> str:
        return "" if self.hook is not None or self.user is None else staff_prefix(self.user)

    def parts(self, text: str) -> List[str]:
        return split_text(signed(self._prefix(), text))

    async def send(self, content: str, blobs: Sequence[Blob], first: bool) -> discord.Message:
        if self.hook is None:
            return await self.channel.send(
                content or None, files=_as_files(blobs), allowed_mentions=_NO_MENTIONS,
                **({'reference': self.reference} if first and self.reference else {}))
        try:
            return await self._send_as(webhook_name(self.user), content, blobs)
        except discord.NotFound:
            # Somebody deleted the webhook: make another one, once.
            self.hook = await self.service.webhook(self.channel, fresh=True)
            if self.hook is None:
                raise
            return await self._send_as(webhook_name(self.user), content, blobs)
        except discord.HTTPException as e:
            if e.status != 400 or 'username' not in str(e).lower():
                raise
            return await self._send_as(str(self.user.id), content, blobs)

    async def _send_as(self, name: str, content: str, blobs: Sequence[Blob]):
        return await self.hook.send(
            content=content or discord.utils.MISSING, username=name,
            avatar_url=self.user.display_avatar.url, files=_as_files(blobs),
            allowed_mentions=_NO_MENTIONS, wait=True, **self.where)

    async def fetch(self, message_id: int) -> discord.Message:
        return await self.channel.fetch_message(message_id)

    async def edit(self, message_id: int, content: Optional[str], *, webhook: bool,
                   attachments: Optional[list]) -> None:
        extra = {} if attachments is None else {'attachments': attachments}
        if not webhook:
            await self.channel.get_partial_message(message_id).edit(
                content=content, allowed_mentions=_NO_MENTIONS, **extra)
        elif self.hook is not None:
            await self.hook.edit_message(
                message_id, content=content, allowed_mentions=_NO_MENTIONS, **extra,
                **self.where)

    async def delete(self, message_id: int) -> None:
        # Its webhook deletes a message with no permission at all; deleting it
        # as the bot takes Manage Messages.
        if self.hook is not None:
            try:
                await self.hook.delete_message(message_id, **self.where)
                return
            except discord.NotFound:
                pass  # not one of its messages
        await self.channel.get_partial_message(message_id).delete()


class _MemberSide:
    """The DM of somebody in the conversation, where each message of the others
    is signed ``@name:``."""

    def __init__(self, db, dm: discord.DMChannel, author: Optional[discord.abc.User],
                 user_id: int, owner_id: int):
        self.user_id = user_id
        self.owner_id = owner_id
        self.db = db
        self.dm = dm
        self.author = author
        self.reference: Optional[discord.MessageReference] = None

    def match(self, copy: discord.Message) -> None:
        """Nothing to match: a DM is always written the same way."""

    async def quote(self, message: discord.Message, locale: str) -> str:
        """Nothing to quote: Moddy really replies in a DM."""
        return ""

    async def answer_to(self, channel_message: Optional[int]) -> None:
        """Really reply, when what is answered exists in this DM too."""
        if channel_message is None:
            return
        for link in await self.db.modmail_links_by_channel_message(channel_message):
            if (link.get('user_id') or self.owner_id) == self.user_id:
                self.reference = self.dm.get_partial_message(
                    link['dm_message_id']).to_reference(fail_if_not_exists=False)
                return

    def parts(self, text: str) -> List[str]:
        return split_text(signed(staff_prefix(self.author), text))

    async def send(self, content: str, blobs: Sequence[Blob], first: bool) -> discord.Message:
        return await self.dm.send(
            content or None, files=_as_files(blobs), allowed_mentions=_NO_MENTIONS,
            **({'reference': self.reference} if first and self.reference else {}))

    async def fetch(self, message_id: int) -> discord.Message:
        return await self.dm.fetch_message(message_id)

    async def edit(self, message_id: int, content: Optional[str], *, webhook: bool,
                   attachments: Optional[list]) -> None:
        extra = {} if attachments is None else {'attachments': attachments}
        await self.dm.get_partial_message(message_id).edit(
            content=content, allowed_mentions=_NO_MENTIONS, **extra)

    async def delete(self, message_id: int) -> None:
        await self.dm.get_partial_message(message_id).delete()
