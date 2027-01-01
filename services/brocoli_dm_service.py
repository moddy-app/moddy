"""Talking to Brocoli in Moddy's DMs — ``bot.brocoli_dm``.

Opened by **Configure it for me**, the button under the message Moddy sends to
whoever adds it. As in the server channel, the bot only carries messages: the
backend decides what the person may do, and asks before every change.

Which server a DM is about is chosen by the click, never by what is written. It
is stored in ``users.data.brocoli_dm`` with the conversation, so a restart does
not cut it, and is read again for every message (no copy in memory: ending the
conversation or erasing one's data applies at once).

See ``docs/features/BROCOLI_CHANNEL.md`` §11.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from typing import Any, Coroutine, Dict, List, Optional

import discord

from config import BOT_ASSERT_SECRET, BROCOLI_API_URL, BROCOLI_DM_ENABLED
from services.brocoli_client import BrocoliClient, BrocoliError
from services.brocoli_threads import BrocoliThreads, CopiedChannel, view_text
from services.brocoli_turn import MAX_INPUT, edit_card, with_first, write_turn
from utils.background import spawn
from utils.brocoli_views import decided_card
from utils.i18n import i18n
from utils.icon_theme import use_icon_theme_for
from utils.members import get_or_fetch_member

logger = logging.getLogger('moddy.brocoli.dm')

DATA_PATH = "brocoli_dm"

#: Without a message for this long, a DM is no longer meant for Brocoli.
IDLE_SECONDS = 24 * 3600

#: The same when the team answers: a person may take days.
TEAM_IDLE_SECONDS = 7 * 24 * 3600

#: What Brocoli is told of the exchange with the team: lines, and characters in each.
MAX_ASIDE, MAX_ASIDE_LINE = 10, 300

#: Member lookup before answering the click, which has 3 seconds in total.
LOOKUP_TIMEOUT = 1.0

_TALK = (discord.MessageType.default, discord.MessageType.reply)


def with_aside(lines: Optional[List[str]], text: str) -> str:
    """``text``, after what the team and the person wrote without Brocoli."""
    if not lines:
        return text
    return ("[For context, messages between the Moddy team and this person that you have "
            "not seen:\n" + "\n".join(lines) + "]\n\n" + text)


class BrocoliDMService:
    def __init__(self, bot, client: Optional[BrocoliClient] = None):
        self.bot = bot
        self.enabled = BROCOLI_DM_ENABLED and len(BOT_ASSERT_SECRET) >= 32
        self.client = client or BrocoliClient(BROCOLI_API_URL, BOT_ASSERT_SECRET)
        self.threads = BrocoliThreads(bot)
        self._live: Dict[int, CopiedChannel] = {}  # user -> the turn being written
        # One turn at a time per person; an unused lock disappears by itself.
        self._locks: "weakref.WeakValueDictionary[int, asyncio.Lock]" = \
            weakref.WeakValueDictionary()

    async def close(self) -> None:
        await self.client.close()

    def _lock(self, user_id: int) -> asyncio.Lock:
        lock = self._locks.get(user_id)
        if lock is None:
            lock = self._locks[user_id] = asyncio.Lock()
        return lock

    # ------------------------------------------------------------------ #
    # Session
    # ------------------------------------------------------------------ #
    async def _session(self, user_id: int) -> Dict[str, Any]:
        row = await self.bot.db.find_user(user_id)
        return ((row or {}).get("data") or {}).get(DATA_PATH) or {}

    async def _save(self, user_id: int, session: Dict[str, Any]) -> None:
        await self.bot.db.update_user_data(user_id, DATA_PATH, session)

    async def end(self, user_id: int) -> bool:
        """Stop reading this person's DMs. False when it could not be recorded."""
        try:
            session = await self._session(user_id)
            if session:
                await self._save(user_id, {})
                spawn(self._ended(user_id, session), name="brocoli-ended")
            return True
        except Exception:  # noqa: BLE001 - the caller says it did not work
            logger.exception("[Brocoli] could not end the conversation of %s", user_id)
            return False

    async def _ended(self, user_id: int, session: Dict[str, Any]) -> None:
        conversation = await self.threads.about(user_id, int(session.get("guild_id") or 0))
        if conversation is not None:
            await self.bot.db.set_brocoli_team(conversation["channel_id"], False)
            await self.threads.say(conversation, "ended")

    async def start(self, interaction: discord.Interaction, guild_id: Optional[int]) -> bool:
        """Open the conversation. False = not possible here, ask the team instead.

        Administrators only, as the backend requires: anyone else would get a
        refusal at their first message.
        """
        user = interaction.user
        guild = self.bot.get_guild(guild_id) if guild_id else None
        if not self.enabled or not self.bot.db:
            return self._left_to_the_team(user.id, guild_id, "Brocoli is off")
        if interaction.guild_id is not None:
            return self._left_to_the_team(user.id, guild_id, "not in a DM")
        if guild is None:
            return self._left_to_the_team(user.id, guild_id, "no server")
        try:
            member = await asyncio.wait_for(
                get_or_fetch_member(guild, user.id), LOOKUP_TIMEOUT)
            if member is None or not member.guild_permissions.administrator:
                return self._left_to_the_team(user.id, guild_id, "not administrator")
        except asyncio.TimeoutError:
            # Discord is slow: open anyway, the backend checks the same right at
            # every message and a refusal keeps the team's button.
            logger.info("[Brocoli] administrator not checked in time for %s on %s",
                        user.id, guild_id)

        from utils.brocoli_dm_views import opening_message, problem

        await interaction.response.defer()
        locale = i18n.get_user_locale(interaction)
        try:
            session = await self._session(user.id)
            same = session.get("guild_id") == str(guild_id)
            await self._save(user.id, {
                "guild_id": str(guild_id),
                "conversation_id": session.get("conversation_id") if same else None,
                "locale": locale,
                "last_at": int(time.time()),
            })
        except Exception:  # noqa: BLE001 - said on screen, with the team's button
            logger.exception("[Brocoli] could not start a DM conversation for %s", user.id)
            await interaction.followup.send(view=problem("unavailable", locale, guild_id))
            return True
        await interaction.followup.send(view=opening_message(guild.name, guild_id, locale))
        try:
            conversation = await self.threads.about(user.id, guild_id)
            if conversation is not None and conversation["team"]:
                # They ask for Brocoli again.
                await self.bot.db.set_brocoli_team(conversation["channel_id"], False)
                await self.threads.say(conversation, "back", who=f"<@{user.id}>")
        except Exception:  # noqa: BLE001 - the conversation itself is open
            logger.warning("[Brocoli] thread of %s not updated", user.id, exc_info=True)
        return True

    @staticmethod
    def _left_to_the_team(user_id: int, guild_id: Optional[int], why: str) -> bool:
        logger.info("[Brocoli] request of %s on %s left to the team: %s",
                    user_id, guild_id, why)
        return False

    async def answer_request(self, user: discord.abc.User, guild: Optional[discord.Guild],
                             locale: str, text: str) -> bool:
        """Answer a form just sent to the team, in the DM. False = the team only.

        Not when they have already talked with Brocoli about this server: they
        then ask for a person. Never raises: the request is already recorded."""
        try:
            guild_id = guild.id if guild else None
            if not self.enabled or not self.bot.db:
                return self._left_to_the_team(user.id, guild_id, "Brocoli is off")
            if guild is None:
                return self._left_to_the_team(user.id, guild_id, "no server")
            member = await get_or_fetch_member(guild, user.id)
            if member is None or not member.guild_permissions.administrator:
                return self._left_to_the_team(user.id, guild_id, "not administrator")
            if user.id in self._live or await self.threads.about(user.id, guild_id):
                return self._left_to_the_team(user.id, guild_id, "already talked with Brocoli")
            if await self.bot.db.list_user_modmails(user.id):
                return self._left_to_the_team(user.id, guild_id, "has a modmail open")
        except Exception:  # noqa: BLE001
            logger.warning("[Brocoli] could not look at the request of %s", user.id, exc_info=True)
            return False
        spawn(self._reach_out_safely(member, locale, text), name="brocoli-request")
        return True

    async def _reach_out_safely(self, member: discord.Member, locale: str, text: str) -> None:
        try:
            await self.reach_out(member, locale, text)
        except (BrocoliError, discord.HTTPException) as exc:
            logger.warning("[Brocoli] request of %s on %s not answered: %s",
                           member.id, member.guild.id, exc)

    async def reach_out(self, member: discord.Member, locale: str, text: str) -> None:
        """Answer a request written earlier to the team, as if it was sent here.

        Raises before anything is sent when Brocoli or the DM cannot be reached."""
        from utils.brocoli_dm_views import opening_message

        guild = member.guild
        before = await self._session(member.id)
        opened = before.get("guild_id") == str(guild.id) \
            and time.time() - before.get("last_at", 0) <= IDLE_SECONDS
        session = {"guild_id": str(guild.id), "locale": locale, "last_at": int(time.time())}
        session["conversation_id"] = \
            (await self.client.open_conversation(member.id, guild.id))["id"]
        dm = member.dm_channel or await member.create_dm()
        with use_icon_theme_for(member.id):
            if not opened:
                await dm.send(view=opening_message(guild.name, guild.id, locale))
            await self._save(member.id, session)
            async with self._lock(member.id):
                await self._turn(
                    dm, member, text, session, guild.id, locale,
                    self.threads.from_request(member, guild.id, text))

    # ------------------------------------------------------------------ #
    # Messages
    # ------------------------------------------------------------------ #
    async def on_message(self, message: discord.Message) -> bool:
        """Answer a DM meant for Brocoli. False = it is not, pass it on."""
        if not self.enabled or not self.bot.db or message.type not in _TALK:
            return False
        user_id = message.author.id
        try:
            session = await self._session(user_id)
        except Exception:  # noqa: BLE001 - Brocoli must not cost the modmail
            logger.warning("[Brocoli] no session lookup for %s", user_id, exc_info=True)
            return False
        reference = getattr(message.reference, "message_id", None)
        try:
            links = await self.bot.db.modmail_links_by_dm_message(reference) if reference else []
            if links and not links[0].get("thread_id"):
                return False  # an answer to a server's team
            idle = time.time() - session.get("last_at", 0)
            conversation = await self.threads.about(user_id, int(session["guild_id"])) \
                if session.get("guild_id") and idle <= TEAM_IDLE_SECONDS else None
            team = bool(conversation and conversation["team"])
            live = bool(session.get("guild_id")) \
                and idle <= (TEAM_IDLE_SECONDS if team else IDLE_SECONDS)
            if links and (team or not live):
                # Really answering something said in that thread.
                conversation = await self.threads.conversation(links[0]["thread_id"])
                team = live = conversation is not None
        except Exception:  # noqa: BLE001 - Brocoli must not cost the modmail
            logger.warning("[Brocoli] no thread lookup for %s", user_id, exc_info=True)
            return False
        if not live:
            return False
        if team:
            await self._to_team(message, session, {**conversation, "team": True})
            return True

        from utils.brocoli_dm_views import problem

        guild_id, locale = int(session["guild_id"]), session.get("locale") or "en-US"
        lock = self._lock(user_id)
        with use_icon_theme_for(user_id):
            try:
                if not (message.content or "").strip():
                    await message.reply(view=problem("text_only", locale), mention_author=False)
                elif user_id in self._live:
                    await message.reply(view=problem("busy", locale), mention_author=False)
                else:
                    async with lock:
                        await self._turn(
                            message.channel, message.author, message.content[:MAX_INPUT],
                            session, guild_id, locale,
                            self.threads.from_person(message, guild_id))
            except discord.HTTPException as exc:
                logger.info("[Brocoli] cannot answer the DM of %s: %s", user_id, exc)
        return True

    async def _turn(self, dm, user, text: str, session: Dict[str, Any], guild_id: int,
                    locale: str, copying: Coroutine[Any, Any, Any]) -> None:
        """Brocoli answers ``text``. ``copying`` posts it in the team's thread."""
        copied = spawn(copying, name="brocoli-thread")
        channel = self._live[user.id] = CopiedChannel(dm)
        said = with_aside(session.pop("aside", None), text)

        async def ask() -> None:
            try:
                await self._ask(channel, said, user.id, session, guild_id, locale)
            except BrocoliError as exc:
                if exc.code != "not_found" or not session.get("conversation_id"):
                    raise
                # Archived or erased since: start again.
                session["conversation_id"] = None
                await self._ask(channel, said, user.id, session, guild_id, locale)

        try:
            await self._answer(channel, user.id, guild_id, locale, ask())
        finally:
            self._live.pop(user.id, None)
        await self.threads.from_brocoli(await copied, channel.sent)

    async def _answer(self, channel, user_id: int, guild_id: int, locale: str,
                      turn: Coroutine[Any, Any, None]) -> None:
        """Run a turn under the typing indicator, and say so when it fails."""
        from utils.brocoli_dm_views import problem

        try:
            async with channel.typing():
                await turn
            return
        except BrocoliError as exc:
            logger.warning("[Brocoli] DM turn failed for %s (%s): %s",
                           user_id, exc.code, exc.detail)
            kind = exc.code
        except discord.HTTPException as exc:
            logger.info("[Brocoli] Discord refused a message in the DM of %s: %s",
                        user_id, exc)
            return
        except Exception:  # noqa: BLE001 - never leave the person without an answer
            logger.exception("[Brocoli] DM turn crashed for %s", user_id)
            kind = "unavailable"
        finally:
            turn.close()  # when the typing indicator itself was refused
        try:
            await channel.send(view=problem(kind, locale, guild_id))
        except discord.HTTPException as exc:
            logger.info("[Brocoli] cannot write to %s: %s", user_id, exc)

    async def _ask(self, channel, text: str, user_id: int, session: Dict[str, Any],
                   guild_id: int, locale: str) -> None:
        if not session.get("conversation_id"):
            conversation = await self.client.open_conversation(user_id, guild_id)
            session["conversation_id"] = conversation["id"]
        # Saved before the answer: its confirmation buttons look the session up.
        session["last_at"] = int(time.time())
        await self._save(user_id, session)
        stream = self.client.send_message(
            session["conversation_id"], user_id, guild_id, text)
        await write_turn(stream, channel, session["conversation_id"], locale)

    # ------------------------------------------------------------------ #
    # The team
    # ------------------------------------------------------------------ #
    async def on_team_message(self, message: discord.Message) -> None:
        """Somebody wrote in the thread: it reaches the person like a modmail.
        Brocoli goes on answering them, unless it was no longer there."""
        from services.modmail_service import is_note
        from utils.staff_permissions import has_staff_node

        if message.type not in _TALK or is_note(message.content) or not self.bot.db:
            return
        modmail = self.bot.modmail
        async with modmail._lock(message.channel.id):
            conversation = await self.threads.conversation(message.channel.id)
            if conversation is None:
                return  # an ordinary thread of the team
            if not await has_staff_node(self.bot, message.author.id, "support_request"):
                await self.threads.say(conversation, "not_staff")
                return
            if not conversation["team"] and not await self._is_talking(conversation):
                await self.take(conversation, message.author)
            await modmail._relay_from_staff(message, conversation)
        spawn(self._tell_brocoli(conversation, f"Moddy team ({message.author.display_name})",
                                 message.content), name="brocoli-aside")

    async def _to_team(self, message: discord.Message, session: Dict[str, Any],
                       conversation: Dict[str, Any]) -> None:
        async with self.bot.modmail._lock(message.author.id):
            await self.bot.modmail._relay_from_member(message, conversation)
        await self._tell_brocoli(conversation, "Person", message.content)

    async def _is_talking(self, conversation: Dict[str, Any]) -> bool:
        """Whether Brocoli would answer this person now, about this server."""
        session = await self._session(conversation["owner_id"])
        return session.get("guild_id") == str(conversation["guild_id"]) \
            and time.time() - session.get("last_at", 0) <= IDLE_SECONDS

    async def _tell_brocoli(self, conversation: Dict[str, Any], who: str, text: str) -> None:
        """Keep a line for Brocoli's next turn: it does not see what the team and
        the person write to each other. Also keeps the conversation alive."""
        user_id = conversation["owner_id"]
        try:
            async with self._lock(user_id):
                session = await self._session(user_id)
                if session.get("guild_id") != str(conversation["guild_id"]):
                    return
                if text:
                    line = f"{who}: {text[:MAX_ASIDE_LINE]}"
                    session["aside"] = [*(session.get("aside") or []), line][-MAX_ASIDE:]
                session["last_at"] = int(time.time())
                await self._save(user_id, session)
        except Exception:  # noqa: BLE001 - only context for the assistant
            logger.warning("[Brocoli] nothing noted for %s", user_id, exc_info=True)

    async def take(self, conversation: Dict[str, Any], staff: discord.abc.User) -> bool:
        """The team answers from now on. ``False`` when it already did."""
        user_id, guild_id = conversation["owner_id"], conversation["guild_id"]
        if not await self.bot.db.set_brocoli_team(conversation["channel_id"], True):
            return False
        conversation["team"] = True
        if user_id in self._live:
            self._live[user_id].muted = True
        session = await self._session(user_id)
        kind = "taken"
        if await self.bot.db.list_user_modmails(user_id):
            # Their DM belongs to a server's team: only real replies come here.
            kind = "taken_modmail"
        elif session.get("guild_id") != str(guild_id):
            await self._save(user_id, {
                "guild_id": str(guild_id), "last_at": int(time.time()),
                "locale": await self.bot.modmail.member_locale(
                    user_id, self.bot.get_guild(guild_id))})
        else:
            await self._save(user_id, {**session, "last_at": int(time.time())})
        await self.threads.say(conversation, kind, who=f"<@{staff.id}>")
        await self._tell_person(conversation, "taken")
        return True

    async def give_back(self, conversation: Dict[str, Any], staff: discord.abc.User) -> bool:
        """Brocoli answers again. ``False`` when it already did."""
        if not await self.bot.db.set_brocoli_team(conversation["channel_id"], False):
            return False
        talking = await self._is_talking(conversation)
        await self.threads.say(
            conversation, "back" if talking else "ended", who=f"<@{staff.id}>")
        if talking:
            await self._tell_person(conversation, "back")
        return True

    async def _tell_person(self, conversation: Dict[str, Any], kind: str) -> None:
        from utils.brocoli_dm_views import handover

        user_id = conversation["owner_id"]
        session = await self._session(user_id)
        locale = session.get("locale") or "en-US"
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            with use_icon_theme_for(user_id):
                await (user.dm_channel or await user.create_dm()).send(
                    view=handover(kind, locale))
        except discord.HTTPException as exc:
            # The relay says in the thread that their DMs are closed.
            logger.info("[Brocoli] %s not told who answers: %s", user_id, exc)

    # ------------------------------------------------------------------ #
    # Confirmations
    # ------------------------------------------------------------------ #
    async def handle_decision(self, interaction: discord.Interaction, *,
                              conversation_id: str, action_id: str, approve: bool) -> None:
        from utils.brocoli_dm_views import handover, problem

        await interaction.response.defer()
        user_id = interaction.user.id
        locale = i18n.get_user_locale(interaction)
        with use_icon_theme_for(user_id):
            session = await self._session(user_id) if self.enabled and self.bot.db else {}
            if session.get("conversation_id") != conversation_id:
                # Ended, or moved to another server since: the click no longer
                # says which server it would change.
                await interaction.followup.send(view=problem("expired", locale))
                return
            lock = self._lock(user_id)
            if user_id in self._live:
                await interaction.followup.send(view=problem("busy", locale))
                return
            guild_id = int(session["guild_id"])
            conversation = await self.threads.about(user_id, guild_id)
            if conversation is not None and conversation["team"]:
                await interaction.followup.send(view=handover("taken", locale))
                return
            channel = CopiedChannel(interaction.channel)

            async def decide() -> None:
                stream = self.client.decide(
                    conversation_id, action_id, user_id, guild_id, approve)
                # "Applied" only once the backend has accepted the decision.
                first = await anext(stream, None)
                card = decided_card(approve, "", locale)
                channel.sent.append((None, view_text(card)))
                await edit_card(interaction.message, card)
                await write_turn(with_first(first, stream), channel,
                                 conversation_id, locale)

            async with lock:
                self._live[user_id] = channel
                try:
                    await self._answer(channel, user_id, guild_id, locale, decide())
                finally:
                    self._live.pop(user_id, None)
                await self.threads.from_brocoli(conversation, channel.sent)
