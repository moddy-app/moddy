"""
Automatic follow-up of tickets — ``bot.ticket_follow_up``.

On a category that asks for it, opening a ticket rings the member only. Moddy
then waits for a real message: silence or a bare "hi" gets a nudge and starts the
timer again, the last occurrence closes the ticket, and the first real message
rings the staff and ends the follow-up. Claiming or escalating the ticket ends it
too: somebody has it in hand.

With ``follow_up_on_claim`` it is the other way round: the ticket opens like any
other, and the wait only starts when somebody claims it, if the member still has
not said what they need.

A card never keeps a countdown that no longer runs (``_retire``).

The state is two columns of ``tickets`` (``follow_up_since``, the start of the
current wait, and ``follow_up_count``), so a restart loses nothing. Each step is
taken in the database first, on the exact wait it ends: two of them can never act
on the same one. Before any nudge or closure the conversation is read again, so a
message sent while Moddy was offline still counts.

When the opener leaves the server (``owner_left_at``), the nudges stop and the ticket
closes after the time a silent one would have had, unless they come back or the staff
take it.

The rules (what is a real message, the limits) are in ``core/tickets/follow_up.py``.
See docs/features/TICKETS.md.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import discord

from core.tickets import follow_up as rules
from modules.tickets import is_modmail
from services.ticket_service import TicketError
from utils.background import spawn
from utils.i18n import t
from utils.members import get_or_fetch_member

logger = logging.getLogger('moddy.tickets.follow_up')

# People write in several messages: read them together once they stop.
DEBOUNCE_SECONDS = 20
HISTORY_LIMIT = 50

# How far back old countdowns are looked for. They are never many.
CARDS_LIMIT = 100

CALL_TYPE = "ticket_follow_up"


class TicketFollowUp:
    """Nudges whoever opened a ticket and did not say why."""

    def __init__(self, bot):
        self.bot = bot
        self._waiting: Set[int] = set()
        self._hydrated = False
        self._pending: Dict[int, Dict[int, discord.Message]] = defaultdict(dict)
        self._timers: Dict[int, asyncio.TimerHandle] = {}
        self._locks: Dict[int, asyncio.Lock] = {}

    # ------------------------------------------------------------------ #
    # State
    # ------------------------------------------------------------------ #
    def is_waiting(self, channel_id: int) -> bool:
        """Free. ``True`` for everything until the database has been read once."""
        return not self._hydrated or int(channel_id) in self._waiting

    def _forget(self, channel_id: int) -> None:
        self._waiting.discard(channel_id)
        self._pending.pop(channel_id, None)
        self._locks.pop(channel_id, None)
        timer = self._timers.pop(channel_id, None)
        if timer is not None:
            timer.cancel()

    async def start(self, channel: discord.TextChannel, ticket: Dict[str, Any],
                    category: Dict[str, Any], member: discord.abc.Snowflake,
                    since: Optional[datetime] = None) -> None:
        """The wait begins: the ticket has just been opened, or claimed. Rings the
        member, and nobody else."""
        await self.bot.db.start_ticket_follow_up(
            channel.id, *([since] if since else []))
        self._waiting.add(channel.id)
        if is_modmail(ticket):
            return  # the opening card is in their DMs already
        await self._say(channel, 'start', category, member, count=0)

    async def claimed(self, channel: discord.TextChannel) -> None:
        """Somebody took a ticket of a ``follow_up_on_claim`` category: wait for the
        member from now, unless they already said what they need. Sets the dot."""
        try:
            async with self._locks.setdefault(channel.id, asyncio.Lock()):
                await self._start_on_claim(channel)
        except Exception as e:  # noqa: BLE001 - then nothing closes by itself
            logger.warning(f"[Tickets] No follow-up after the claim of {channel.id}: "
                           f"{type(e).__name__}: {e}")
        ticket, _panel, category = await self.bot.tickets.resolve(channel)
        await self.bot.tickets.sync_status_prefix(channel, category, ticket)

    async def _start_on_claim(self, channel: discord.TextChannel) -> None:
        # Kept as the start of the wait: what is written from here on is read later.
        since = discord.utils.utcnow()
        ticket, _panel, category = await self.bot.tickets.resolve(channel)
        if not self._claimed_and_silent(ticket):
            return
        if not is_modmail(ticket) \
                and await get_or_fetch_member(channel.guild, ticket['owner_id']) is None:
            return  # they left: nobody to ring
        transcript, new = await self._read(
            channel, {**ticket, 'follow_up_since': ticket['opened_at']}, {})
        if len(transcript) >= rules.MAX_TRANSCRIPT_MESSAGES \
                or new and await self._is_answer(channel, ticket, category, transcript, new):
            return
        ticket = await self.bot.tickets.get_ticket(channel.id) or ticket
        if self._claimed_and_silent(ticket):  # still so, after the model
            await self.start(channel, ticket, category,
                             await self._member(channel, ticket), since)
            if is_modmail(ticket):
                await self._say(channel, 'start', category, discord.Object(ticket['owner_id']),
                                count=0, ticket=ticket)

    @staticmethod
    def _claimed_and_silent(ticket: Dict[str, Any]) -> bool:
        return bool(ticket['status'] == 'open' and ticket.get('claimed_by')
                    and not ticket.get('escalated') and not ticket.get('follow_up_since'))

    async def stop(self, channel_id: int, *, retire: bool = True) -> bool:
        """End the follow-up. ``False`` when there was none to end."""
        if not self.is_waiting(channel_id):
            return False
        self._forget(channel_id)
        try:
            stopped = await self.bot.db.stop_ticket_follow_up(channel_id)
        except Exception as e:  # noqa: BLE001 - the caller's own action is done
            logger.error(f"[Tickets] Could not stop the follow-up of {channel_id}: {e}",
                         exc_info=True)
            return False
        channel = self.bot.get_channel(channel_id) if stopped else None
        if channel is not None and retire:
            spawn(self._retire(channel), name=f"ticket-countdown-{channel_id}")
        return stopped

    async def _retire(self, channel: discord.TextChannel, until: str = "") -> None:
        """Take the countdown off the cards already sent: it does not run any more.

        With ``until``, the newest card says that date instead: the wait goes on.
        """
        from utils.ticket_views import is_countdown_card, move_countdown

        try:
            ticket = await self.bot.tickets.get_ticket(channel.id)
            if ticket is None:
                return
            source = await self._member_side(channel, ticket)
            async for message in source.history(limit=CARDS_LIMIT):
                if message.author.id != self.bot.user.id or not is_countdown_card(message):
                    continue
                view = move_countdown(message, until)
                until = ""
                if view is not None:
                    await message.edit(view=view,
                                       allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as e:
            logger.info(f"[Tickets] Old countdowns of {channel.id} left as they are: {e}")
        except Exception as e:  # noqa: BLE001 - cosmetic, the ticket is right
            logger.warning(f"[Tickets] Could not update the countdowns of {channel.id}: {e}",
                           exc_info=True)

    async def postpone(self, channel_id: int) -> None:
        """The staff nudged by hand: wait from now, without counting it."""
        if self.is_waiting(channel_id):
            try:
                await self.bot.db.restart_ticket_follow_up(channel_id)
                channel = self.bot.get_channel(channel_id)
                ticket, _panel, category = await self.bot.tickets.resolve(channel)
                if ticket.get('follow_up_since') and not ticket.get('owner_left_at'):
                    await self._retire(channel, self._closing(
                        category, ticket.get('follow_up_count') or 0))
            except Exception as e:  # noqa: BLE001 - the nudge itself went out
                logger.warning(f"[Tickets] Could not postpone the follow-up of "
                               f"{channel_id}: {e}")

    # ------------------------------------------------------------------ #
    # The member writes
    # ------------------------------------------------------------------ #
    def heard(self, channel: discord.TextChannel, message: discord.Message) -> None:
        """A message of the member: read it once they stop writing."""
        if not self.is_waiting(channel.id):
            return
        self._pending[channel.id][message.id] = message
        timer = self._timers.pop(channel.id, None)
        if timer is not None:
            timer.cancel()
        self._timers[channel.id] = asyncio.get_running_loop().call_later(
            DEBOUNCE_SECONDS,
            lambda: spawn(self._check(channel, swept=False),
                          name=f"ticket-follow-up-{channel.id}"))

    # ------------------------------------------------------------------ #
    # The timer
    # ------------------------------------------------------------------ #
    async def sweep(self) -> None:
        """One pass over the tickets that wait for their member.

        The first one after a start reads every conversation, due or not: an
        answer sent while Moddy was offline must not wait for the timer.
        """
        known, catch_up = set(self._waiting), not self._hydrated
        rows = await self.bot.db.list_ticket_follow_ups()
        current = {row['channel_id'] for row in rows}
        # A ticket opened during the query is in neither: leave it alone.
        self._waiting -= known - current
        self._waiting |= current
        self._hydrated = True
        for row in rows:
            channel = self.bot.get_channel(row['channel_id'])
            if channel is None or channel.id in self._timers:
                continue  # server unavailable, or the member is writing right now
            try:
                if row.get('owner_left_at'):
                    async with self._locks.setdefault(channel.id, asyncio.Lock()):
                        await self._check_departure(channel)
                else:
                    await self._check(channel, swept=True, catch_up=catch_up)
            except Exception as e:  # noqa: BLE001 - one ticket never stops the others
                logger.error(f"[Tickets] Follow-up failed in {channel.id}: {e}",
                             exc_info=True)

    async def _check(self, channel: discord.TextChannel, *, swept: bool,
                     catch_up: bool = False) -> None:
        if not swept:
            self._timers.pop(channel.id, None)
        async with self._locks.setdefault(channel.id, asyncio.Lock()):
            await self._check_locked(channel, swept, catch_up)

    async def _check_locked(self, channel: discord.TextChannel, swept: bool,
                            catch_up: bool) -> None:
        try:
            ticket, _panel, category = await self.bot.tickets.resolve(channel)
        except TicketError as e:
            # The module may still be loading: never act on a guess.
            logger.debug(f"[Tickets] Follow-up of {channel.id} skipped: {e}")
            return
        if ticket.get('owner_left_at'):
            return  # nobody left to nudge: the countdown decides
        since = ticket.get('follow_up_since')
        if ticket['status'] != 'open' or since is None or not category.get('follow_up_enabled'):
            if await self.stop(channel.id):
                await self._show_over(channel, ticket, category)
            return
        if rules.starts_on_claim(category) and not ticket.get('claimed_by'):
            # The setting changed, or the ticket moved, during the wait: it is an
            # unclaimed ticket like any other, which the staff never heard of.
            if await self.stop(channel.id):
                await self._show_over(channel, ticket, category)
                await self.bot.tickets.ping(channel, self.bot.tickets._open_ping_content(
                    channel.guild, category, None))
            return
        if catch_up:
            # Opened before the state had its own colour, or a rename lost in a restart.
            await self.bot.tickets.sync_status_prefix(channel, category, ticket)
        due = rules.is_due(since, category['follow_up_delay'], discord.utils.utcnow())
        if swept and not due and not catch_up:
            return

        heard = self._pending.pop(channel.id, {})
        try:
            transcript, new = await self._read(channel, ticket, heard)
        except discord.HTTPException as e:
            if swept:
                # A ticket is never closed on a conversation nobody could read.
                logger.warning(f"[Tickets] Could not read {channel.id}, follow-up "
                               f"postponed: {e}")
                return
            new = list(heard.values())
            transcript = [(rules.MEMBER, m.content) for m in new if m.content]
        if new and await self._is_answer(channel, ticket, category, transcript, new):
            await self._answered(channel, ticket, category)
            return
        if not new and not (swept and due):
            return

        count = await self.bot.db.advance_ticket_follow_up(channel.id, since)
        if count is None:
            return  # claimed, closed or nudged in the meantime
        if count >= category['follow_up_attempts']:
            await self._close(channel, ticket)
            return
        member = await self._member(channel, ticket)
        await self._say(channel, 'greeting' if new else 'silence', category, member,
                        count=count, ticket=ticket)
        logger.info(f"[Tickets] #{ticket['number']}: automatic nudge {count}"
                    f"/{category['follow_up_attempts']}")

    # ------------------------------------------------------------------ #
    # The opener leaves the server
    # ------------------------------------------------------------------ #
    async def owner_left(self, channel: discord.TextChannel) -> Optional[datetime]:
        """Start the countdown. Returns when the ticket closes, ``None`` without one.

        Not for a modmail, which goes on by DM, nor for a ticket the staff have
        in hand.
        """
        try:
            ticket, _panel, category = await self.bot.tickets.resolve(channel)
        except TicketError:
            return None
        if is_modmail(ticket) or not category.get('follow_up_enabled'):
            return None
        left_at = await self.bot.db.start_ticket_departure(channel.id)
        if left_at is None:
            return None
        self._waiting.add(channel.id)
        await self._retire(channel)
        return self._departure_end(left_at, category)

    @staticmethod
    def _departure_end(left_at: datetime, category: Dict[str, Any]) -> datetime:
        return rules.closes_at(left_at, category['follow_up_delay'],
                               category['follow_up_attempts'], 0)

    async def owner_back(self, channel: discord.TextChannel,
                         member: discord.abc.User) -> None:
        """They came back before the end: the ticket goes on where it was."""
        from utils.ticket_views import build_owner_back

        if not await self.bot.db.end_ticket_departure(channel.id):
            return
        await self._retire(channel)
        try:
            await channel.send(
                view=build_owner_back(member, await self.bot.tickets.ticket_locale(
                    channel.guild)),
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not announce a return in {channel.id}: {e}")

    async def keep_open(self, channel: discord.TextChannel, ticket: Dict[str, Any],
                        category: Dict[str, Any]) -> bool:
        """The staff keep the ticket of somebody who left."""
        # Awaited: the button then rewrites one of these cards.
        if not await self.stop(channel.id, retire=False):
            return False
        await self._retire(channel)
        await self._show_over(channel, ticket, category)
        return True

    async def _check_departure(self, channel: discord.TextChannel) -> None:
        try:
            ticket, _panel, category = await self.bot.tickets.resolve(channel)
        except TicketError as e:
            logger.debug(f"[Tickets] Countdown of {channel.id} skipped: {e}")
            return
        left_at = ticket.get('owner_left_at')
        if ticket['status'] != 'open' or left_at is None:
            return
        if not category.get('follow_up_enabled'):
            await self.keep_open(channel, ticket, category)
            return
        if discord.utils.utcnow() < self._departure_end(left_at, category):
            return
        # A return Moddy missed (offline, or two events crossing) still counts.
        guild = self.bot.tickets.home_guild(channel, ticket)
        try:
            member = guild.get_member(ticket['owner_id']) \
                or await guild.fetch_member(ticket['owner_id'])
        except discord.NotFound:
            member = None
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not check whether the opener of {channel.id} "
                           f"is back, closure postponed: {e}")
            return
        if member is not None:
            await self.bot.tickets.restore_member_access(member)
            return
        service = self.bot.tickets
        await service.close_ticket(
            channel, channel.guild.me,
            t('modules.tickets.owner_left.reason',
              locale=await service.ticket_locale(channel.guild)),
            bypass_permission=True)
        self._forget(channel.id)
        logger.info(f"[Tickets] #{ticket['number']}: closed, the member left the server")

    async def _member_side(self, channel: discord.TextChannel, ticket: Dict[str, Any]) -> Any:
        """Where the member reads and writes: the ticket, or their DM for a modmail."""
        if not is_modmail(ticket):
            return channel
        user = self.bot.get_user(ticket['owner_id']) \
            or await self.bot.fetch_user(ticket['owner_id'])
        return user.dm_channel or await user.create_dm()

    async def _read(self, channel: discord.TextChannel, ticket: Dict[str, Any],
                    heard: Dict[int, discord.Message]
                    ) -> Tuple[List[Tuple[str, str]], List[discord.Message]]:
        """``(transcript, what the member wrote since the wait started)``.

        A modmail is read on the member's side, in their DM: in the channel
        they are a webhook.
        """
        owner_id, since = ticket['owner_id'], ticket['follow_up_since']
        modmail = is_modmail(ticket)
        source = await self._member_side(channel, ticket)
        found = {message.id: message async for message in source.history(
            limit=HISTORY_LIMIT, after=ticket['opened_at'], oldest_first=False)}
        found.update(heard)

        transcript, new = [], []
        for message in sorted(found.values(), key=lambda m: m.id):
            if message.author.id == owner_id:
                if await self._is_command(message):
                    continue
                if message.id in heard or message.created_at > since:
                    new.append(message)
                who = rules.MEMBER
            elif message.author.bot and not (modmail and message.content):
                continue  # Moddy's cards. In a DM, its text is the staff's.
            else:
                who = rules.STAFF
            if message.content:
                transcript.append((who, message.content))
        return transcript, new

    async def _is_command(self, message: discord.Message) -> bool:
        commands = getattr(self.bot, 'text_commands', None)
        return bool(commands is not None and await commands.is_command(message))

    # ------------------------------------------------------------------ #
    # Is it an answer?
    # ------------------------------------------------------------------ #
    async def _is_answer(self, channel: discord.TextChannel, ticket: Dict[str, Any],
                         category: Dict[str, Any], transcript: Sequence[Tuple[str, str]],
                         new: Sequence[discord.Message]) -> bool:
        if any(m.attachments or getattr(m, 'message_snapshots', None) for m in new):
            return True
        if all(rules.is_bare_greeting(m.content) for m in new):
            return False  # no need to ask anybody
        from gateway import QuotaTarget
        from gateway.clients.ai import BEDROCK_SMALL_MODEL
        try:
            reply = await self.bot.gateway.ai.chat(
                provider="bedrock", model=BEDROCK_SMALL_MODEL,
                system=rules.SYSTEM_PROMPT,
                user=rules.build_prompt(category['name'], category.get('open_message') or "",
                                        transcript),
                max_tokens=100,
                quota=[QuotaTarget.guild(ticket['guild_id'], CALL_TYPE)],
                call_type=CALL_TYPE,
                # A ticket is private: its text stays out of the staff's API logs.
                metadata={"guild_id": ticket['guild_id'], "private": True})
            verdict = rules.parse_verdict(reply)
        except Exception as e:  # noqa: BLE001 - see the rules: doubt is an answer
            logger.warning(f"[Tickets] Could not read the answer in {channel.id}, "
                           f"taken as a real one: {type(e).__name__}: {e}")
            return True
        return verdict is not False

    # ------------------------------------------------------------------ #
    # What happens
    # ------------------------------------------------------------------ #
    async def _answered(self, channel: discord.TextChannel, ticket: Dict[str, Any],
                        category: Dict[str, Any]) -> None:
        """The member said what they need: now the staff are rung, or only whoever
        has the ticket."""
        from utils.ticket_views import build_follow_up_answered

        if not await self.stop(channel.id):
            return
        await self._show_over(channel, ticket, category)
        service, claimer = self.bot.tickets, ticket.get('claimed_by')
        staff = f"<@{claimer}>" if claimer else service._open_ping_content(
            channel.guild, category, None)
        await channel.send(
            view=build_follow_up_answered(
                f"<@{ticket['owner_id']}>", staff,
                await service.ticket_locale(channel.guild)),
            allowed_mentions=discord.AllowedMentions(
                everyone=False, users=[discord.Object(claimer)] if claimer else False,
                roles=True, replied_user=False))
        logger.info(f"[Tickets] #{ticket['number']}: the member answered, staff notified")

    async def _show_over(self, channel: discord.TextChannel, ticket: Dict[str, Any],
                         category: Dict[str, Any]) -> None:
        """The channel name stops saying that the member is awaited."""
        await self.bot.tickets.sync_status_prefix(
            channel, category, {**ticket, 'follow_up_since': None})

    async def _close(self, channel: discord.TextChannel, ticket: Dict[str, Any]) -> None:
        service = self.bot.tickets
        reason = t('modules.tickets.follow_up.close_reason',
                   locale=await service.ticket_locale(channel.guild))
        await service.close_ticket(channel, channel.guild.me, reason, bypass_permission=True)
        self._forget(channel.id)
        logger.info(f"[Tickets] #{ticket['number']}: closed, the member never answered")

    async def _member(self, channel: discord.TextChannel, ticket: Dict[str, Any]
                      ) -> discord.abc.Snowflake:
        return channel.guild.get_member(ticket['owner_id']) \
            or discord.Object(ticket['owner_id'])

    @staticmethod
    def _closing(category: Dict[str, Any], count: int) -> str:
        return discord.utils.format_dt(rules.closes_at(
            discord.utils.utcnow(), category['follow_up_delay'],
            category['follow_up_attempts'], count), 'R')

    async def _say(self, channel: discord.TextChannel, kind: str, category: Dict[str, Any],
                   member: discord.abc.Snowflake, *, count: int,
                   ticket: Optional[Dict[str, Any]] = None) -> None:
        """Ring the member: in the ticket, or by DM for a modmail. Best effort."""
        from utils.ticket_views import build_follow_up

        service = self.bot.tickets
        attempts = category['follow_up_attempts']
        when = self._closing(category, count)
        if count == attempts - 1:
            kind = 'last'
        if count:
            await self._retire(channel)
        if ticket is not None and is_modmail(ticket):
            locale = await service.ticket_locale(service.home_guild(channel, ticket))
            await service._dm_owner(
                channel, ticket, build_follow_up(kind, when, locale),
                kind=f"follow_up.{kind}", category=category, locale=locale, when=when)
            return
        try:
            await channel.send(
                view=build_follow_up(kind, when, await service.ticket_locale(channel.guild),
                                     mention=f"<@{member.id}>"),
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=[member], replied_user=False))
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not nudge in {channel.id}: {e}")
