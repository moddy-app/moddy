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
from typing import Any, Coroutine, Dict, Optional

import discord

from config import BOT_ASSERT_SECRET, BROCOLI_API_URL, BROCOLI_DM_ENABLED
from services import brocoli_copy
from services.brocoli_client import BrocoliClient, BrocoliError
from services.brocoli_copy import CopiedChannel, person_says, view_text
from services.brocoli_turn import MAX_INPUT, edit_card, with_first, write_turn
from utils.brocoli_views import decided_card
from utils.i18n import i18n
from utils.icon_theme import use_icon_theme_for
from utils.members import get_or_fetch_member

logger = logging.getLogger('moddy.brocoli.dm')

DATA_PATH = "brocoli_dm"

#: Without a message for this long, a DM is no longer meant for Brocoli.
IDLE_SECONDS = 24 * 3600

#: Member lookup before answering the click, which has 3 seconds in total.
LOOKUP_TIMEOUT = 1.0

_TALK = (discord.MessageType.default, discord.MessageType.reply)


class BrocoliDMService:
    def __init__(self, bot, client: Optional[BrocoliClient] = None):
        self.bot = bot
        self.enabled = BROCOLI_DM_ENABLED and len(BOT_ASSERT_SECRET) >= 32
        self.client = client or BrocoliClient(BROCOLI_API_URL, BOT_ASSERT_SECRET)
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
            if await self._session(user_id):
                await self._save(user_id, {})
            return True
        except Exception:  # noqa: BLE001 - the caller says it did not work
            logger.exception("[Brocoli] could not end the conversation of %s", user_id)
            return False

    async def start(self, interaction: discord.Interaction, guild_id: Optional[int]) -> bool:
        """Open the conversation. False = not possible here, ask the team instead.

        Administrators only, as the backend requires: anyone else would get a
        refusal at their first message.
        """
        if not self.enabled or not self.bot.db or not guild_id \
                or interaction.guild_id is not None:
            return False
        user = interaction.user
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return False
        try:
            member = await asyncio.wait_for(
                get_or_fetch_member(guild, user.id), LOOKUP_TIMEOUT)
        except asyncio.TimeoutError:
            return False
        if member is None or not member.guild_permissions.administrator:
            return False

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
        return True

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
        if not session.get("guild_id") \
                or time.time() - session.get("last_at", 0) > IDLE_SECONDS:
            return False
        reference = getattr(message.reference, "message_id", None)
        if reference and await self.bot.db.modmail_links_by_dm_message(reference):
            return False  # an answer to a server's team

        from utils.brocoli_dm_views import problem

        guild_id, locale = int(session["guild_id"]), session.get("locale") or "en-US"
        lock = self._lock(user_id)
        with use_icon_theme_for(user_id):
            try:
                if not (message.content or "").strip():
                    await message.reply(view=problem("text_only", locale), mention_author=False)
                elif lock.locked():
                    await message.reply(view=problem("busy", locale), mention_author=False)
                else:
                    async with lock:
                        await self._turn(message, session, guild_id, locale)
            except discord.HTTPException as exc:
                logger.info("[Brocoli] cannot answer the DM of %s: %s", user_id, exc)
        return True

    async def _turn(self, message: discord.Message, session: Dict[str, Any],
                    guild_id: int, locale: str) -> None:
        text = message.content[:MAX_INPUT]
        channel = CopiedChannel(message.channel)

        async def ask() -> None:
            try:
                await self._ask(channel, text, message.author.id, session, guild_id, locale)
            except BrocoliError as exc:
                if exc.code != "not_found" or not session.get("conversation_id"):
                    raise
                # Archived or erased since: start again.
                session["conversation_id"] = None
                await self._ask(channel, text, message.author.id, session, guild_id, locale)

        await self._answer(channel, message.author.id, guild_id, locale, ask())
        await brocoli_copy.copy(self.bot, message.author, guild_id,
                                [person_says(message.author, text), *channel.lines])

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
    # Confirmations
    # ------------------------------------------------------------------ #
    async def handle_decision(self, interaction: discord.Interaction, *,
                              conversation_id: str, action_id: str, approve: bool) -> None:
        from utils.brocoli_dm_views import problem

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
            if lock.locked():
                await interaction.followup.send(view=problem("busy", locale))
                return
            guild_id = int(session["guild_id"])
            channel = CopiedChannel(interaction.channel)

            async def decide() -> None:
                stream = self.client.decide(
                    conversation_id, action_id, user_id, guild_id, approve)
                # "Applied" only once the backend has accepted the decision.
                first = await anext(stream, None)
                card = decided_card(approve, "", locale)
                channel.says(view_text(card))
                await edit_card(interaction.message, card)
                await write_turn(with_first(first, stream), channel,
                                 conversation_id, locale)

            async with lock:
                await self._answer(channel, user_id, guild_id, locale, decide())
                await brocoli_copy.copy(self.bot, interaction.user, guild_id, channel.lines)
