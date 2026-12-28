"""Giveaways: posting, entering, drawing, announcing (``bot.giveaways``).

The draw is claimed in the database before anything happens and its
announcement is marked once sent, so a restart in the middle loses neither.
See docs/features/GIVEAWAYS.md.
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import discord

from core.giveaways import rules as core
from modules.giveaways import MODULE_ID
from utils.background import spawn
from utils.emojis import TROPHY
from utils.giveaway_views import giveaway_view, winners_view
from utils.guild_language import guild_locale
from utils.i18n import t
from utils.members import get_or_fetch_member

logger = logging.getLogger("moddy.services.giveaways")

#: One card edit per giveaway at most in this window: a rush of entries costs
#: one edit, not one each.
CARD_DELAY_S = 5.0
#: Ended giveaways stay this long for /giveaway reroll, then are purged.
KEEP_DAYS = 60


class GiveawayError(Exception):
    """A refusal, translated by ``modules.giveaways.errors.<code>``."""

    def __init__(self, code: str, **values: Any):
        super().__init__(code)
        self.code, self.values = code, values


def _now() -> datetime:
    return datetime.now(timezone.utc)


class GiveawayService:
    def __init__(self, bot):
        self.bot = bot
        #: guild id -> giveaways that ask for messages (what on_message counts).
        self.tracked: Dict[int, Set[int]] = {}
        #: (giveaway id, member id) -> messages not yet written.
        self.pending: Dict[Tuple[int, int], int] = {}
        self._redraws: Set[int] = set()

    @property
    def repo(self):
        return self.bot.db.giveaways

    # -- messages sent since the start ------------------------------------ #

    async def load_tracked(self) -> None:
        tracked: Dict[int, Set[int]] = {}
        for guild_id, giveaway_id in await self.repo.counting_messages():
            tracked.setdefault(guild_id, set()).add(giveaway_id)
        self.tracked = tracked

    def note_message(self, guild_id: int, user_id: int) -> None:
        for giveaway_id in self.tracked.get(guild_id, ()):
            key = (giveaway_id, user_id)
            self.pending[key] = self.pending.get(key, 0) + 1

    async def flush(self) -> None:
        pending, self.pending = self.pending, {}
        if not pending:
            return
        try:
            await self.repo.add_messages(
                [(giveaway_id, user_id, n) for (giveaway_id, user_id), n in pending.items()])
        except Exception:
            for key, n in pending.items():   # nobody loses messages to a hiccup
                self.pending[key] = self.pending.get(key, 0) + n
            raise

    def _forget(self, row: Dict[str, Any]) -> None:
        self.tracked.get(row["guild_id"], set()).discard(row["id"])

    # -- creating ----------------------------------------------------------- #

    async def create(self, guild: discord.Guild, channel: Any, host_id: int, *,
                     prize: str, winners: int, duration: timedelta,
                     conditions: Dict[str, Any]) -> Dict[str, Any]:
        if len(await self.repo.running(guild.id)) >= core.MAX_RUNNING:
            raise GiveawayError("too_many", max=core.MAX_RUNNING)
        conditions = core.clean_conditions(conditions)
        row = await self.repo.create(
            guild_id=guild.id, channel_id=channel.id, host_id=host_id, prize=prize,
            winners_count=winners, conditions=conditions, ends_at=_now() + duration)
        locale = await guild_locale(self.bot, guild)
        try:
            message = await channel.send(view=giveaway_view(locale, row, 0),
                                         allowed_mentions=discord.AllowedMentions.none())
        except BaseException:
            await self.repo.delete(row["id"])
            raise
        await self.repo.set_message(row["id"], message.id)
        row["message_id"] = message.id
        if "messages" in conditions:
            self.tracked.setdefault(guild.id, set()).add(row["id"])
        return row

    async def of_guild(self, guild_id: int, giveaway_id: int) -> Dict[str, Any]:
        row = await self.repo.get(giveaway_id)
        if row is None or row["guild_id"] != guild_id:
            raise GiveawayError("unknown")
        return row

    # -- entering ----------------------------------------------------------- #

    async def toggle_entry(self, row: Dict[str, Any],
                           member: discord.Member) -> Tuple[bool, int]:
        """Enter, or leave when already in. ``(entered, chances)``."""
        if row["status"] == core.PAUSED:
            raise GiveawayError("paused")
        if row["status"] != core.RUNNING or row["ends_at"] <= _now():
            raise GiveawayError("over")
        giveaway_id, conditions = row["id"], row["conditions"]
        if await self.repo.has_entry(giveaway_id, member.id):
            await self.repo.remove_entry(giveaway_id, member.id)
            self.redraw_soon(giveaway_id)
            return False, 0
        missing = await self.unmet(row, member)
        if missing:
            raise GiveawayError("conditions", missing=missing)
        if not await self.repo.add_entry(giveaway_id, member.id,
                                         conditions.get("max_entries")):
            raise GiveawayError("full")
        self.redraw_soon(giveaway_id)
        return True, core.chances(conditions, [r.id for r in member.roles])

    async def unmet(self, row: Dict[str, Any], member: discord.Member,
                    messages: Optional[int] = None,
                    counted: Optional[int] = None) -> List[Tuple[str, Dict[str, Any]]]:
        conditions = row["conditions"]
        if "messages" in conditions and messages is None:
            await self.flush()
            messages = await self.repo.message_count(row["id"], member.id)
        if "counted" in conditions and counted is None:
            counted = (await self.bot.db.counting.member(row["guild_id"], member.id))["count"]
        return core.unmet(
            conditions, role_ids=[r.id for r in member.roles],
            account_created=member.created_at, joined_at=member.joined_at,
            messages=messages or 0, counted=counted or 0, now=_now())

    # -- the card ------------------------------------------------------------ #

    def redraw_soon(self, giveaway_id: int) -> None:
        if giveaway_id in self._redraws:
            return
        self._redraws.add(giveaway_id)

        async def later():
            await asyncio.sleep(CARD_DELAY_S)
            self._redraws.discard(giveaway_id)
            row = await self.repo.get(giveaway_id)
            if row is not None and row["status"] in (core.RUNNING, core.PAUSED):
                await self.redraw(row)

        spawn(later(), name=f"giveaway-card-{giveaway_id}")

    def _channel(self, row: Dict[str, Any]) -> Optional[Any]:
        guild = self.bot.get_guild(row["guild_id"])
        return guild.get_channel_or_thread(row["channel_id"]) if guild else None

    async def redraw(self, row: Dict[str, Any]) -> None:
        """Rewrite the card as the giveaway stands. A card gone costs nothing."""
        channel = self._channel(row)
        if channel is None or not row.get("message_id"):
            return
        try:
            entries = await self.repo.entry_count(row["id"])
            locale = await guild_locale(self.bot, channel.guild)
            await channel.get_partial_message(row["message_id"]).edit(
                view=giveaway_view(locale, row, entries),
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.info("Giveaway card %s not updated: %s", row["id"], exc)

    # -- drawing ------------------------------------------------------------- #

    async def pick(self, guild: discord.Guild, row: Dict[str, Any], count: int,
                   exclude: Set[int]) -> List[int]:
        """``count`` winners among the entrants who are still here and still
        meet the conditions."""
        conditions = row["conditions"]
        await self.flush()
        messages = (await self.repo.message_counts(row["id"])
                    if "messages" in conditions else {})
        counted = (await self.bot.db.counting.scores(guild.id)
                   if "counted" in conditions else {})
        entrants = [u for u in await self.repo.entries(row["id"]) if u not in exclude]
        winners: List[int] = []

        async def eligible(user_id: int, member: Any) -> bool:
            return member is not None and not member.bot and not await self.unmet(
                row, member, messages.get(user_id, 0), counted.get(user_id, 0))

        if conditions.get("bonus_role_id"):
            # Chances depend on roles: every entrant has to be looked at.
            pool = []
            for member in await self._members(guild, entrants):
                if await eligible(member.id, member):
                    pool.append((member.id, core.chances(
                        conditions, [r.id for r in member.roles])))
            return core.draw(pool, count)

        # Equal chances: only the members drawn are looked up.
        random.SystemRandom().shuffle(entrants)
        for user_id in entrants:
            if len(winners) >= count:
                break
            if await eligible(user_id, await get_or_fetch_member(guild, user_id)):
                winners.append(user_id)
        return winners

    async def _members(self, guild: discord.Guild, ids: List[int]) -> List[discord.Member]:
        found: List[discord.Member] = []
        for start in range(0, len(ids), 100):
            chunk = ids[start:start + 100]
            found += await guild.query_members(user_ids=chunk, limit=100, cache=False)
        return found

    async def end(self, giveaway_id: int) -> Dict[str, Any]:
        row = await self.repo.claim(giveaway_id)
        if row is None:
            raise GiveawayError("over")
        guild = self.bot.get_guild(row["guild_id"])
        if guild is not None and guild.unavailable:
            raise GiveawayError("unavailable")   # the claim expires, we retry
        winners = (await self.pick(guild, row, row["winners_count"], set())
                   if guild is not None else [])
        row = await self.repo.finish(giveaway_id, winners)
        self._forget(row)
        await self.announce(row)
        return row

    async def announce(self, row: Dict[str, Any]) -> None:
        try:
            await self.redraw(row)
            await self._post_winners(row, row["winner_ids"], reroll=False)
        finally:
            # Told once: a channel Moddy lost must not be retried for ever.
            await self.repo.set_announced(row["id"])

    async def reroll(self, row: Dict[str, Any], count: int) -> List[int]:
        if row["status"] != core.ENDED:
            raise GiveawayError("not_over")
        guild = self.bot.get_guild(row["guild_id"])
        drawn = set(row["winner_ids"]) | set(row["rerolled_ids"])
        winners = await self.pick(guild, row, count, drawn)
        if not winners:
            raise GiveawayError("nobody_left")
        row = await self.repo.reroll(row["id"], winners)
        await self._post_winners(row, winners, reroll=True)
        return winners

    async def _post_winners(self, row: Dict[str, Any], winners: List[int], *,
                            reroll: bool) -> None:
        channel = self._channel(row)
        if channel is None:
            return
        locale = await guild_locale(self.bot, channel.guild)
        reference = (channel.get_partial_message(row["message_id"]).to_reference(
            fail_if_not_exists=False) if row.get("message_id") else None)
        try:
            await channel.send(
                view=winners_view(locale, row, winners, reroll=reroll),
                reference=reference,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, replied_user=False,
                    users=[discord.Object(id=w) for w in winners]))
        except discord.HTTPException as exc:
            logger.info("Winners of giveaway %s not announced: %s", row["id"], exc)
        if winners:
            await self._dm_winners(channel.guild, row, winners, locale)

    async def _dm_winners(self, guild: discord.Guild, row: Dict[str, Any],
                          winners: List[int], locale: str) -> None:
        from notifications.models import (
            ContentAuthor, NotificationContent, NotificationSource,
        )

        module = await self.bot.module_manager.get_module_instance(guild.id, MODULE_ID)
        if module is not None and not module.settings["dm_winners"]:
            return
        link = (f"https://discord.com/channels/{guild.id}/{row['channel_id']}/"
                f"{row['message_id']}")
        content = NotificationContent(
            title=t("modules.giveaways.dm.title", locale=locale),
            body=t("modules.giveaways.dm.body", locale=locale,
                   prize="{prize}", server="{server}", link="{link}"),
            icon=TROPHY, template_id="giveaways.won")
        for user_id in winners:
            member = await get_or_fetch_member(guild, user_id)
            if member is None:
                continue
            try:
                # The prize is text a server member wrote: reportable.
                await self.bot.notifications.send_dm(
                    member, content=content,
                    source=NotificationSource.service_guild(
                        "giveaways", guild.id, author=ContentAuthor.GUILD,
                        actor_id=row["host_id"]),
                    variables={"prize": row["prize"], "server": guild.name, "link": link},
                    locale=locale)
            except Exception:  # noqa: BLE001 - one closed DM costs that winner only
                logger.warning("Giveaway DM to %s failed", user_id, exc_info=True)

    # -- managing ------------------------------------------------------------ #

    async def pause(self, row: Dict[str, Any], paused: bool) -> Dict[str, Any]:
        changed = await (self.repo.pause if paused else self.repo.resume)(row["id"])
        if changed is None:
            raise GiveawayError("not_running" if paused else "not_paused")
        await self.redraw(changed)
        return changed

    async def delete(self, row: Dict[str, Any]) -> None:
        await self.repo.delete(row["id"])
        self._forget(row)
        channel = self._channel(row)
        if channel is not None and row.get("message_id"):
            try:
                await channel.get_partial_message(row["message_id"]).delete()
            except discord.HTTPException as exc:
                logger.info("Card of giveaway %s not deleted: %s", row["id"], exc)

    # -- the sweeper ---------------------------------------------------------- #

    async def sweep(self) -> None:
        """Draw what is due, and announce what a restart left unsaid."""
        for row in await self.repo.due():
            try:
                await self.end(row["id"])
            except GiveawayError:
                pass
            except Exception:  # noqa: BLE001 - one server, one giveaway
                logger.error("Could not draw giveaway %s", row["id"], exc_info=True,
                             extra={"guild_id": row["guild_id"]})
        for row in await self.repo.unannounced():
            try:
                await self.announce(row)
            except Exception:  # noqa: BLE001
                logger.error("Could not announce giveaway %s", row["id"], exc_info=True,
                             extra={"guild_id": row["guild_id"]})
