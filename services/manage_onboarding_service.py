"""What happens after a server moves from Manage (``bot.manage_onboarding``).

Confidential until 2027-01-01. Off unless ``MANAGE_MIGRATION_ENABLED=true``.

* the one arrival message of a server, sent to whoever added Moddy in place of
  the usual install welcome (:meth:`on_transfer_finished`, called by
  ``services/manage_migration_service.py``);
* the founder badge, recorded Premium eligibility;
* quick setup: what each module of a pack is prefilled with, and its activation
  through the same ``save_module_config`` / ``validate_config`` as ``/config``;
* recaps after 7 and 30 days, and proposals when an event makes a module useful.

The rules are pure (``core/managemigration/onboarding.py``), every "once" is in
``bot.db.manage_onboarding``, the cards are ``utils/manage_onboarding_views.py``.
"""

from __future__ import annotations

import logging
import os
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Deque, Dict, List, Optional, Tuple

import discord

from core.managemigration import onboarding as rules

logger = logging.getLogger("moddy.services.manage_onboarding")

#: A queued message that could not be sent is dropped after this long.
ARRIVAL_EXPIRY = timedelta(days=1)
MAX_OPTIONS = 25
_CACHE_TTL = 600.0
_RETRY_EVENT = 3600.0

#: Roles quick setup never offers to hand out to every newcomer.
_DANGEROUS = ("administrator", "manage_guild", "manage_roles", "manage_channels",
              "manage_webhooks", "manage_messages", "ban_members", "kick_members",
              "moderate_members", "mention_everyone", "manage_nicknames")

#: module -> words a channel name is likely to carry.
_CHANNEL_HINTS = {
    "welcome_channel": ("bienvenue", "welcome", "arriv", "accueil"),
    "starboard": ("starboard", "best", "étoile", "etoile", "highlight"),
    "logs": ("log",),
    "automod_ai": ("automod", "mod", "staff", "alert"),
}
_NEEDS_CHANNEL = tuple(_CHANNEL_HINTS)
_LOG_CATEGORIES = ("moderation", "users", "messages")


@dataclass
class Prefill:
    """What quick setup shows for one module before anything is written."""

    module_id: str
    needs: Optional[str] = None                        # "channel" | "role" | None
    options: List[Tuple[int, str]] = field(default_factory=list)
    choice: Optional[int] = None
    config: Optional[Dict[str, Any]] = None            # None: a choice is missing


@dataclass
class Activation:
    status: str                  # ok | already | unavailable | choice | perms | rejected
    gaps: Any = None
    error: Optional[str] = None


class ManageOnboardingService:
    def __init__(self, bot):
        self.bot = bot
        self._ours: Dict[int, Tuple[float, bool]] = {}
        self._tried: Dict[Tuple[int, str], float] = {}
        self._joins: Dict[int, Deque[float]] = {}
        self._voice: Dict[int, Deque[float]] = {}
        self._languages: Dict[int, Deque[Tuple[float, str]]] = {}

    # ------------------------------------------------------------------ #
    # Basics
    # ------------------------------------------------------------------ #

    @property
    def enabled(self) -> bool:
        migration = getattr(self.bot, "manage_migration", None)
        if migration is not None:
            return bool(migration.enabled)
        return (os.getenv("MANAGE_MIGRATION_ENABLED") or "").strip().lower() == "true"

    @property
    def silent(self) -> bool:
        """Transfers run, but no message announces them (before the launch):
        no arrival message, recap or proposal. The usual welcome is kept."""
        return (os.getenv("MANAGE_MIGRATION_SILENT") or "").strip().lower() == "true"

    @property
    def db(self):
        db = getattr(self.bot, "db", None)
        if db is None or getattr(db, "pool", True) is None:
            return None
        return db.manage_onboarding

    # ------------------------------------------------------------------ #
    # The arrival message
    # ------------------------------------------------------------------ #

    async def note_classic(self, guild_id: int, user_id: int) -> None:
        """The usual welcome went out (Manage unknown or not answering at the
        join): a transfer finishing later sends no second one. Never raises."""
        if not self.enabled or self.db is None:
            return
        try:
            await self.db.mark_classic(guild_id, user_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Welcome of %s not noted: %s", guild_id, exc)

    async def on_transfer_finished(self, guild: discord.Guild, transfer: Dict[str, Any],
                                   lookup: Optional[Dict[str, Any]] = None) -> None:
        """Called by the migration service when a transfer ends. Never raises."""
        if not self.enabled or self.db is None:
            return
        for step in (self._record, self._arrive, self._found):
            try:
                await step(guild, transfer, lookup)
            except Exception as exc:  # noqa: BLE001 - one step never costs the others
                logger.error("After-transfer step %s failed for %s: %s",
                             step.__name__, guild.id, exc, exc_info=True)

    async def _record(self, guild, transfer, lookup) -> None:
        if transfer.get("state") != "done":
            return
        plan = rules.plan_arrival(transfer, lookup)
        await self.db.record_server(
            guild.id, moved=len(plan.done) if plan else 0,
            premium=rules.premium_eligible(lookup), now=rules.utcnow())
        self._ours.pop(guild.id, None)

    async def _arrive(self, guild, transfer, lookup) -> None:
        if self.silent:
            return
        plan = rules.plan_arrival(transfer, lookup)
        if plan is None:
            return
        row = await self.db.get_arrival(guild.id)
        # A transfer started later by hand only follows up on a failed one.
        if row is None and transfer.get("origin") != "auto":
            return
        user_id = row["user_id"] if row else None
        if not user_id:
            from utils.install_welcome import resolve_installer
            installer = await resolve_installer(self.bot, guild)
            if installer is None or getattr(installer, "bot", False):
                return
            user_id = installer.id
        payload = {
            "transfer": {k: transfer.get(k) for k in
                         ("id", "state", "origin", "actor_id", "modules")},
            "lookup": {"modules": (lookup or {}).get("modules") or {}},
            "recovered": bool(row and row["variant"] == rules.FAILURE),
            "note": (transfer.get("report") or {}).get("note") or "",
        }
        if await self.db.queue_arrival(guild.id, user_id, str(transfer.get("id")),
                                       plan.variant, payload):
            await self.send_arrival(guild.id)

    async def send_arrival(self, guild_id: int) -> None:
        """Send a queued arrival message (at most once)."""
        from notifications.models import ContentAuthor, NotificationSource
        from utils import manage_onboarding_views as views
        from utils.guild_language import guild_locale

        row = await self.db.take_arrival(guild_id)
        if row is None:
            return
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            await self.db.close_arrival(guild_id, False)
            return
        try:
            payload = row["payload"]
            plan = rules.plan_arrival(payload.get("transfer") or {}, payload.get("lookup"))
            if plan is None:
                await self.db.close_arrival(guild_id, False)
                return
            user = self.bot.get_user(row["user_id"]) or await self.bot.fetch_user(row["user_id"])
            locale = await guild_locale(self.bot, guild)
            name, badge = await self._named(user)
            content, variables = views.arrival_content(
                plan, locale, guild_id=guild.id, server=guild.name, name=name, badge=badge,
                recovered=bool(payload.get("recovered")), note=payload.get("note") or "")
            view = views.arrival_view(plan, content, variables, guild.id, locale)
            result = await self.bot.notifications.send_dm(
                user, content=content,
                source=NotificationSource.service("moddy", author=ContentAuthor.MODDY),
                variables=variables, view=view, locale=locale)
        except discord.NotFound:
            await self.db.close_arrival(guild_id, False)
            return
        except Exception:
            await self._later(row)
            raise
        if result.delivered or result.forbidden:
            await self.db.close_arrival(guild_id, result.delivered)
            if result.forbidden:
                logger.info("Arrival message of %s not delivered (closed DMs)", guild_id)
        else:
            await self._later(row)

    async def _later(self, row: Dict[str, Any]) -> None:
        queued = row.get("queued_at")
        if queued is not None and rules.utcnow() - queued > ARRIVAL_EXPIRY:
            await self.db.close_arrival(row["guild_id"], False)
        else:
            await self.db.requeue_arrival(row["guild_id"])

    async def send_queued(self) -> None:
        """Messages a restart or a Discord failure left behind."""
        if not self.enabled or self.silent or self.db is None:
            return
        for guild_id in await self.db.queued_arrivals():
            try:
                await self.send_arrival(guild_id)
            except Exception as exc:  # noqa: BLE001
                logger.error("Arrival message of %s failed: %s", guild_id, exc, exc_info=True)

    async def _named(self, user) -> Tuple[str, str]:
        """``(display name, verification badge)`` of a person (CLAUDE.md rule 7)."""
        from utils.emojis import format_verification_badge, get_user_verification_badge

        name = discord.utils.escape_markdown(
            getattr(user, "global_name", None) or getattr(user, "display_name", None)
            or user.name)
        try:
            data = await self.bot.db.get_user(user.id)
            flags = getattr(getattr(user, "public_flags", None), "value", 0)
            badge, _, _ = get_user_verification_badge(
                {"public_flags": flags}, data.get("attributes") or {})
            return name, format_verification_badge(badge) if badge else ""
        except Exception as exc:  # noqa: BLE001
            logger.debug("No badge for %s: %s", user.id, exc)
            return name, ""

    # ------------------------------------------------------------------ #
    # Founder badge
    # ------------------------------------------------------------------ #

    async def _found(self, guild, transfer, lookup) -> None:
        if not rules.founder_eligible(transfer, rules.utcnow()):
            return
        actor = transfer.get("actor_id")
        if not actor:
            row = await self.db.get_arrival(guild.id)
            actor = row["user_id"] if row else None
        if not actor:
            from utils.install_welcome import resolve_installer
            actor = getattr(await resolve_installer(self.bot, guild), "id", None)
        if not actor or not await self.db.claim_founder(int(actor), guild.id):
            return
        try:
            await self.bot.db.set_attribute(
                "user", int(actor), rules.FOUNDER_ATTRIBUTE, True, self.bot.user.id,
                "Moved a server from Manage before 2027-01-15")
        except Exception:
            await self.db.release_founder(int(actor))
            raise

    # ------------------------------------------------------------------ #
    # Retry
    # ------------------------------------------------------------------ #

    async def retry(self, guild_id: int, actor_id: int) -> Optional[str]:
        """Ask the migration service to try again (it runs the transfer before
        answering). The state reached, or None when it refused."""
        migration = getattr(self.bot, "manage_migration", None)
        if migration is None:
            return None
        try:
            row = await migration.retry(guild_id, actor_id)
        except Exception as exc:  # noqa: BLE001 - "already running" and friends
            logger.warning("Retry of %s refused: %s", guild_id, exc)
            return None
        return (row or {}).get("state")

    # ------------------------------------------------------------------ #
    # Quick setup
    # ------------------------------------------------------------------ #

    async def statuses(self, guild_id: int) -> Dict[str, str]:
        return await self.bot.module_manager.get_module_statuses(guild_id)

    async def taken(self, guild_id: int) -> set:
        """Modules quick setup must not propose: already set up (even paused),
        run by another app, or not available on this server."""
        from modules.module_manager import STATUS_NOT_CONFIGURED

        manager = self.bot.module_manager
        statuses = await self.statuses(guild_id)
        known = {m for pack in rules.PACKS.values() for m in pack} | set(rules.PROPOSALS)
        return {m for m in known
                if statuses.get(m) != STATUS_NOT_CONFIGURED
                or not manager.is_available(m, guild_id)}

    def channel_options(self, guild, member, module_id: str) -> List[Tuple[int, str]]:
        """Text channels both Moddy and this member see, likely ones first."""
        needed = ("view_channel", "send_messages") + (
            ("embed_links",) if module_id == "logs" else ())
        hints = _CHANNEL_HINTS.get(module_id, ())
        found = []
        for channel in guild.text_channels:
            bot_perms = channel.permissions_for(guild.me)
            if not all(getattr(bot_perms, key) for key in needed):
                continue
            if member is not None and not channel.permissions_for(member).view_channel:
                continue
            likely = any(hint in channel.name.lower() for hint in hints)
            found.append(((not likely, channel.position, channel.id), channel.id, channel.name))
        return [(cid, name) for _, cid, name in sorted(found)[:MAX_OPTIONS]]

    def role_options(self, guild) -> List[Tuple[int, str]]:
        """Roles Moddy can give that carry no power."""
        roles = [r for r in guild.roles
                 if r.id != guild.id and not r.managed and r < guild.me.top_role
                 and not any(getattr(r.permissions, key) for key in _DANGEROUS)]
        roles.sort(key=lambda r: r.position, reverse=True)
        return [(r.id, r.name) for r in roles[:MAX_OPTIONS]]

    def _guess_channel(self, guild, module_id: str,
                       options: List[Tuple[int, str]]) -> Optional[int]:
        ids = {cid for cid, _ in options}
        hints = _CHANNEL_HINTS.get(module_id, ())
        for cid, name in options:
            if any(hint in name.lower() for hint in hints):
                return cid
        system = getattr(guild, "system_channel", None)
        if module_id == "welcome_channel" and system is not None and system.id in ids:
            return system.id
        return None

    async def prefill(self, guild, member, module_id: str,
                      choice: Optional[int] = None) -> Prefill:
        """What quick setup would write. ``choice`` is checked against the
        options, so a forged or stale id is never used."""
        fill = Prefill(module_id)
        if module_id in _NEEDS_CHANNEL:
            fill.needs = "channel"
            fill.options = self.channel_options(guild, member, module_id)
        elif module_id == "auto_role":
            fill.needs = "role"
            fill.options = self.role_options(guild)
        if fill.needs:
            ids = {i for i, _ in fill.options}
            fill.choice = choice if choice in ids else (
                self._guess_channel(guild, module_id, fill.options)
                if fill.needs == "channel" else None)
            if fill.choice is None:
                return fill
        fill.config = await self._config(guild, member, module_id, fill.choice)
        return fill

    async def _config(self, guild, member, module_id: str,
                      choice: Optional[int]) -> Optional[Dict[str, Any]]:
        from utils.guild_language import guild_locale

        locale = await guild_locale(self.bot, guild)
        if module_id == "welcome_channel":
            from modules.welcome_channel import get_default_message, normalize_config
            return normalize_config({"messages": [{
                "channel_id": choice, "message": get_default_message(locale),
                "enabled": True, "created_by": getattr(member, "id", None),
                "created_at": rules.utcnow().isoformat()}]})
        if module_id == "auto_role":
            return {"member_roles": [choice], "bot_roles": [], "tag_roles": []}
        if module_id == "starboard":
            return {"channel_id": choice, "reaction_count": 5, "emoji": "\u2b50"}
        if module_id == "levels":
            from modules.levels import example_levels, normalize_config
            return normalize_config({"levels": example_levels()})
        if module_id == "economy":
            from modules.economy import normalize_config
            return normalize_config({"currency": "oddies"})
        if module_id == "voice_transcription":
            return {"mode": "button", "channel_ids": []}
        if module_id == "translate_button":
            from modules.translate_button import normalize_config
            return normalize_config({})
        if module_id == "logs":
            return {"categories": {name: {"channel_ids": [choice], "disabled_events": []}
                                   for name in _LOG_CATEGORIES}}
        if module_id == "automod_ai":
            from core.automod.presets import preset_config
            return preset_config("balanced", choice, state="simulation")
        return None

    async def activate(self, guild, member, module_id: str, choice: Optional[int],
                       locale: str) -> Activation:
        """Write one module's prefilled config, as ``/config`` would."""
        from utils.bot_permissions import analyze_requirements

        manager = self.bot.module_manager
        if module_id in rules.CONFIG_ONLY or module_id not in manager.registered_modules \
                or not manager.is_available(module_id, guild.id):
            return Activation("unavailable")
        if module_id in await self.taken(guild.id):
            return Activation("already")
        fill = await self.prefill(guild, member, module_id, choice)
        if fill.config is None or (fill.needs and fill.choice != choice):
            return Activation("choice" if fill.needs else "unavailable")
        module_class = manager.registered_modules[module_id]
        gaps = analyze_requirements(guild, module_class.required_permissions(),
                                    module_class.channel_requirements(fill.config))
        if gaps.any:
            return Activation("perms", gaps=gaps)
        ok, error = await manager.save_module_config(
            guild.id, module_id, fill.config, actor_id=member.id, locale=locale)
        if not ok:
            return Activation("rejected", error=error)
        return Activation("ok")

    async def has_backup(self, guild_id: int) -> bool:
        """True when a backup exists, or when we cannot tell (no offer then)."""
        try:
            return bool(await self.bot.db.backups.list(guild_id))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Backups of %s unreadable: %s", guild_id, exc)
            return True

    # ------------------------------------------------------------------ #
    # Who receives what comes later
    # ------------------------------------------------------------------ #

    async def recipient(self, guild: discord.Guild):
        """Whoever added Moddy if they still manage the server, else the owner."""
        from utils.members import get_or_fetch_member

        row = await self.db.get_arrival(guild.id)
        if row and row["user_id"]:
            member = await get_or_fetch_member(guild, row["user_id"])
            if member is not None and member.guild_permissions.manage_guild:
                return member
        return guild.owner or await get_or_fetch_member(guild, guild.owner_id)

    # ------------------------------------------------------------------ #
    # Recaps
    # ------------------------------------------------------------------ #

    async def send_recaps(self) -> None:
        if not self.enabled or self.silent or self.db is None:
            return
        now = rules.utcnow()
        before = now - timedelta(days=rules.RECAP_DAYS[0])
        for server in await self.db.recap_candidates(before):
            for days in rules.RECAP_DAYS:
                if server.get(f"recap_{days}_at") is not None:
                    continue
                due = rules.recap_due(server["transferred_at"], days, now)
                if due is None or not await self.db.claim_recap(server["guild_id"], days, now):
                    continue
                if not due:
                    continue
                try:
                    await self._recap(server, days)
                except Exception as exc:  # noqa: BLE001 - one server never costs the rest
                    logger.error("Recap of %s failed: %s", server["guild_id"], exc,
                                 exc_info=True)

    async def recap_numbers(self, guild_id: int, since: datetime) -> Dict[str, int]:
        start = since.replace(hour=0, minute=0, second=0, microsecond=0)
        numbers = {}
        for line, (metric, dims) in rules.RECAP_METRICS.items():
            rows = await self.bot.db.get_counters(
                metric, scope="guild", scope_id=guild_id, since=start)
            numbers[line] = rules.total(rows, dims)
        return numbers

    async def _recap(self, server: Dict[str, Any], days: int) -> None:
        from notifications.models import NotificationSource
        from utils import manage_onboarding_views as views
        from utils.guild_language import guild_locale

        guild = self.bot.get_guild(server["guild_id"])
        if guild is None:
            return
        numbers = await self.recap_numbers(guild.id, server["transferred_at"])
        user = await self.recipient(guild)
        if user is None or not any(numbers.values()):
            return
        locale = await guild_locale(self.bot, guild)
        content, variables = views.recap_content(days, numbers, locale, guild_id=guild.id,
                                                    server=guild.name)
        await self.bot.notifications.send_dm(
            user, content=content,
            source=NotificationSource.service_guild("moddy", guild.id),
            variables=variables,
            view=views.recap_view(content, variables, guild.id, locale), locale=locale)

    # ------------------------------------------------------------------ #
    # Proposals
    # ------------------------------------------------------------------ #

    async def is_ours(self, guild_id: int) -> bool:
        """A server that moved from Manage (cached)."""
        if not self.enabled or self.db is None:
            return False
        cached = self._ours.get(guild_id)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        found = await self.db.get_server(guild_id) is not None
        self._ours[guild_id] = (time.monotonic() + _CACHE_TTL, found)
        return found

    async def propose(self, guild: discord.Guild, module_id: str) -> bool:
        """Offer ``module_id`` if every limit allows it. True when sent."""
        from notifications.models import NotificationSource
        from utils import manage_onboarding_views as views
        from utils.guild_language import guild_locale

        if self.silent or module_id not in rules.PROPOSALS or not await self.is_ours(guild.id):
            return False
        now = time.monotonic()
        if self._tried.get((guild.id, module_id), 0) > now:
            return False
        self._tried[(guild.id, module_id)] = now + _RETRY_EVENT
        if module_id in await self.taken(guild.id):
            return False
        user = await self.recipient(guild)
        if user is None or not await self.db.claim_proposal(guild.id, module_id, rules.utcnow()):
            return False
        locale = await guild_locale(self.bot, guild)
        content, variables = views.proposal_content(module_id, locale, guild_id=guild.id,
                                                    server=guild.name)
        result = await self.bot.notifications.send_dm(
            user, content=content,
            source=NotificationSource.service_guild("moddy", guild.id),
            variables=variables,
            view=views.proposal_view(module_id, content, variables, guild.id, locale),
            locale=locale)
        return result.delivered

    async def refuse(self, guild_id: int, module_id: str) -> None:
        if self.db is not None:
            await self.db.refuse_proposal(guild_id, module_id, rules.utcnow())

    # -- events ----------------------------------------------------------- #

    async def on_member_join(self, member: discord.Member) -> None:
        guild = member.guild
        if member.bot or not await self.is_ours(guild.id):
            return
        now = time.time()
        if now - member.created_at.timestamp() < rules.RECENT_ACCOUNT.total_seconds():
            joins = self._joins.setdefault(guild.id, deque())
            joins.append(now)
            while joins and now - joins[0] > rules.RAID_WINDOW:
                joins.popleft()
            if len(joins) >= rules.RAID_JOINS and await self.propose(guild, "altguard"):
                return
        await self.propose(guild, "welcome_channel")

    async def on_message(self, message: discord.Message) -> None:
        guild = message.guild
        if guild is None or message.author.bot or not await self.is_ours(guild.id):
            return
        now = time.time()
        if message.flags.voice:
            voices = self._voice.setdefault(guild.id, deque(maxlen=rules.VOICE_MESSAGES))
            voices.append(now)
            if len(voices) >= rules.VOICE_MESSAGES and now - voices[0] <= rules.VOICE_WINDOW:
                await self.propose(guild, "voice_transcription")
            return
        await self._watch_languages(guild, message.content, now)

    async def _watch_languages(self, guild, content: str, now: float) -> None:
        from core.tools.langdetect import eligible_text

        translator = getattr(self.bot, "translate_button", None)
        # The detector is heavy: only for a server that could still be offered it.
        if translator is None or self._tried.get((guild.id, "translate_button"), 0) > time.monotonic():
            return
        text = eligible_text(content)
        if text is None:
            return
        found = await translator.detect(text)
        if found is None:
            return
        seen = self._languages.setdefault(guild.id, deque(maxlen=200))
        seen.append((now, found.language))
        counts: Dict[str, int] = {}
        for at, language in seen:
            if now - at <= rules.LANGUAGE_WINDOW:
                counts[language] = counts.get(language, 0) + 1
        if sum(1 for n in counts.values() if n >= rules.LANGUAGE_MESSAGES) >= 2:
            await self.propose(guild, "translate_button")
