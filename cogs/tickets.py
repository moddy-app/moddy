"""
Tickets cog — the ``/ticket`` command group and the module's Discord events.

**Every** ticket action is available here as a slash command, including the
ones that also have a button on the pinned control bar. The buttons are the
shortcut; the commands are the contract. Both call the same
:class:`~services.ticket_service.TicketService` method, so they can never drift
apart.

The group is declared at **module level**, not as a Cog attribute: a Cog
attribute would be added to the global command tree by discord.py, and the
whole point is that ``/ticket`` exists **only in guilds where the Tickets
module is enabled**. ``setup()`` hands it to
``ModdyBot.register_module_commands``, which publishes it per guild and
withdraws it the moment the module is switched off.

See docs/features/TICKETS.md.
"""

from __future__ import annotations

import logging
from typing import List, Optional, Union

import discord
from discord import app_commands
from discord.ext import commands, tasks

from modules.tickets import (
    MODULE_ID,
    PERM_ADMIN,
    PERM_PARTICIPANTS,
    PERM_RENAME,
    PERM_STATS,
    SETTING_CLOSURE_DETECTION,
    SETTING_RETENTION,
    is_modmail,
    is_waiting_for_member,
    member_permissions,
)
from services.ticket_service import TicketError
from utils import button_color_icons
from utils.background import spawn
from utils.components_v2 import create_success_message
from utils.i18n import i18n, t
from utils.members import get_or_fetch_member
from utils.ticket_stats_views import (
    DEFAULT_STATS_DAYS,
    INDIVIDUAL_RATINGS_SHOWN,
    MAX_STATS_DAYS,
    build_staff_stats_card,
    build_stats_leaderboard_card,
)
from utils.ticket_views import (
    TicketRenameModal,
    build_add_choice,
    build_participants_card,
    close_and_offer_rating,
    handle_ticket_error,
    open_participants_modal,
    run_claim,
    run_nudge,
    run_staff_thread,
    send_error,
    send_success,
    start_escalation,
)
from moddy.app_commands import surfaces

logger = logging.getLogger('moddy.cogs.tickets')


# --------------------------------------------------------------------------- #
# The command group (module-level on purpose — see the module docstring)
# --------------------------------------------------------------------------- #
ticket_group = app_commands.Group(
    name="ticket",
    description="Manage the ticket you are in",
    guild_only=True,
)


async def _service_and_ticket(interaction: discord.Interaction, *,
                              ack: bool = True):
    """``(service, ticket, panel, category)`` for the channel the command ran in.

    Answers the user and returns ``None`` when the channel is not a ticket —
    the check every single subcommand starts with.

    The lookup hits the database, so the interaction is deferred (ephemeral
    "thinking") BEFORE it: every later answer goes through the follow-up,
    which ``send_error`` / ``send_success`` already do. ``ack=False`` is for
    the two commands that answer with a modal, which must be the first response.
    """
    if ack and not interaction.response.is_done():
        await interaction.response.defer(ephemeral=True, thinking=True)
    service = getattr(interaction.client, 'tickets', None)
    locale = i18n.get_user_locale(interaction)
    if service is None or not isinstance(interaction.channel, discord.TextChannel):
        await send_error(interaction,
                         t('modules.tickets.errors.not_a_ticket', locale=locale), locale)
        return None
    try:
        ticket, panel, category = await service.resolve(interaction.channel)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return None
    return service, ticket, panel, category


# --------------------------------------------------------------------------- #
# Close / reopen
# --------------------------------------------------------------------------- #
@ticket_group.command(name="close", description="Close this ticket")
@app_commands.describe(reason="Why the ticket is being closed")
async def ticket_close(interaction: discord.Interaction, reason: Optional[str] = None):
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    service, ticket = resolved[0], resolved[1]
    locale = i18n.get_user_locale(interaction)

    # Same tail as the control-bar button, so a member closing their own
    # ticket is asked to rate it whichever of the two they used.
    await close_and_offer_rating(interaction, service, ticket, locale,
                                 reason=reason)


@ticket_group.command(name="reopen", description="Reopen this closed ticket")
async def ticket_reopen(interaction: discord.Interaction):
    """Only works when the server kept the channel around on close
    (SETTING_KEEP_CHANNEL) — a ticket closed with it off has no channel left
    to run this command in.
    """
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    service = resolved[0]
    locale = i18n.get_user_locale(interaction)

    try:
        await service.reopen_ticket(interaction.channel, interaction.user)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    await send_success(interaction,
                       t('modules.tickets.reopen.done_title', locale=locale),
                       t('modules.tickets.reopen.done_description', locale=locale))


@ticket_group.command(name="close-request",
                      description="Propose closing this ticket to the other side")
@app_commands.describe(reason="Why the ticket could be closed")
async def ticket_close_request(interaction: discord.Interaction,
                               reason: Optional[str] = None):
    """Ask the staff to close, or — run by the staff — offer it to the opener."""
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    service = resolved[0]
    locale = i18n.get_user_locale(interaction)

    try:
        _, to_staff = await service.request_close(
            interaction.channel, interaction.user, reason)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    side = "to_staff" if to_staff else "to_member"
    await send_success(
        interaction,
        t('modules.tickets.close_request.sent_title', locale=locale),
        t(f'modules.tickets.close_request.sent_description_{side}',
          locale=locale))


# --------------------------------------------------------------------------- #
# Escalation
# --------------------------------------------------------------------------- #
@ticket_group.command(name="escalate",
                      description="Restrict this ticket to the responsibles")
@app_commands.describe(reason="Why the ticket is being escalated")
async def ticket_escalate(interaction: discord.Interaction,
                          reason: Optional[str] = None):
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    service, ticket, panel, category = resolved
    await start_escalation(interaction, service, ticket, category, reason)


@ticket_group.command(name="deescalate", description="Undo the escalation")
async def ticket_deescalate(interaction: discord.Interaction):
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    service = resolved[0]
    locale = i18n.get_user_locale(interaction)

    try:
        await service.deescalate(interaction.channel, interaction.user)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    await send_success(
        interaction,
        t('modules.tickets.escalate.cancelled_title', locale=locale),
        t('modules.tickets.escalate.cancelled_description', locale=locale))


# --------------------------------------------------------------------------- #
# Move
# --------------------------------------------------------------------------- #
async def _category_autocomplete(interaction: discord.Interaction, current: str
                                 ) -> List[app_commands.Choice[str]]:
    """Every ticket category of the guild, as ``Panel › Category``.

    The value is ``panel_id:category_id`` because a category is only unique
    inside its panel.
    """
    service = getattr(interaction.client, 'tickets', None)
    if service is None or interaction.guild_id is None:
        return []
    # The configuration is that of the members' server, which is not always this
    # one for a modmail.
    ticket = await service.get_ticket(interaction.channel_id)
    module = await service.get_module(ticket['guild_id']) if ticket else None
    if not module:
        return []

    # A modmail only moves between modmail categories, a ticket between the
    # others (TicketService.move_ticket enforces it).
    modmail = is_modmail(ticket)
    needle = (current or "").lower()
    choices = []
    for panel in ([module.modmail] if modmail else module.panels):
        for category in panel.get('categories', []):
            if not category.get('enabled') or not category.get('discord_category_id'):
                continue
            label = f"{panel['name']} › {category['name']}"[:100]
            if needle and needle not in label.lower():
                continue
            choices.append(app_commands.Choice(
                name=label, value=f"{panel['id']}:{category['id']}"))
            if len(choices) >= 25:
                return choices
    return choices


@ticket_group.command(name="move", description="Move this ticket to another category")
@app_commands.describe(category="The category the ticket should move to")
@app_commands.autocomplete(category=_category_autocomplete)
async def ticket_move(interaction: discord.Interaction, category: str):
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    service = resolved[0]
    locale = i18n.get_user_locale(interaction)

    if ":" not in category:
        # Typed as a command: the name of the category, not the picker's value.
        choices = await _category_autocomplete(interaction, category)
        wanted = category.strip().casefold()
        exact = [c for c in choices if c.name.casefold() == wanted]
        matches = exact or choices
        if len(matches) == 1:
            category = matches[0].value
    panel_id, _, category_id = category.partition(":")
    if not panel_id or not category_id:
        await send_error(interaction,
                         t('modules.tickets.errors.unknown_category', locale=locale),
                         locale)
        return

    try:
        await service.move_ticket(interaction.channel, interaction.user,
                                  panel_id, category_id)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    await send_success(interaction,
                       t('modules.tickets.move.done_title', locale=locale),
                       t('modules.tickets.move.done_description', locale=locale))


# --------------------------------------------------------------------------- #
# Rename
# --------------------------------------------------------------------------- #
@ticket_group.command(name="rename", description="Rename this ticket")
@app_commands.describe(name="The new channel name (leave empty to open a form)")
async def ticket_rename(interaction: discord.Interaction, name: Optional[str] = None):
    locale = i18n.get_user_locale(interaction)

    async def apply(inner: discord.Interaction, new_name: str):
        # Ack first, then resolve + check: the form (when name is omitted) is
        # opened before any lookup, so the permission check lives here, on
        # submit, where it also catches a role removed while the form was open.
        resolved = await _service_and_ticket(inner)
        if not resolved:
            return
        service, ticket, panel, category = resolved
        if PERM_RENAME not in member_permissions(inner.user, category, ticket):
            await send_error(inner,
                             t('modules.tickets.errors.missing_permission',
                               locale=locale), locale)
            return
        try:
            final = await service.rename_ticket(inner.channel, inner.user, new_name)
        except TicketError as e:
            await handle_ticket_error(inner, e)
            return
        await send_success(
            inner, t('modules.tickets.rename.done_title', locale=locale),
            t('modules.tickets.rename.done_description', locale=locale, name=final))

    if name is None:
        modal = TicketRenameModal(locale, interaction.channel.name, apply)
        modal.bot = interaction.client
        await interaction.response.send_modal(modal)
        return
    await apply(interaction, name)


# --------------------------------------------------------------------------- #
# Participants
# --------------------------------------------------------------------------- #
@ticket_group.command(name="add", description="Add a member or a role to this ticket")
@app_commands.describe(target="The member or role to add")
async def ticket_add(interaction: discord.Interaction,
                     target: Union[discord.Member, discord.Role]):
    await _participant_action(interaction, target, add=True)


@ticket_group.command(name="remove",
                      description="Remove a member or a role from this ticket")
@app_commands.describe(target="The member or role to remove")
async def ticket_remove(interaction: discord.Interaction,
                        target: Union[discord.Member, discord.Role]):
    await _participant_action(interaction, target, add=False)


async def _participant_action(interaction: discord.Interaction,
                              target: Union[discord.Member, discord.Role],
                              *, add: bool):
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    service, ticket, _panel, category = resolved
    locale = i18n.get_user_locale(interaction)

    try:
        if add:
            if is_modmail(ticket) and isinstance(target, discord.Member):
                # In the channel or by DM: not the same thing, so it is asked.
                service.require(interaction.user, category, ticket, PERM_PARTICIPANTS)
                problem = service.check_add(target, category, ticket)
                if problem is not None:
                    raise problem
                await interaction.followup.send(
                    view=build_add_choice(target, locale), ephemeral=True)
                return
            # The tickets.add_participant action (P2-02), same path as a shade.
            from actions.adapters.slash import run_interaction
            from utils.ticket_views import as_ticket_error

            result = await run_interaction(interaction, "tickets.add_participant",
                                           target=target.id,
                                           extras={"service": service, "target": target})
            if not result.ok:
                raise as_ticket_error(result)
            change = result.native
        else:
            change = await service.remove_participant(
                interaction.channel, interaction.user, target)
    except TicketError as e:
        await handle_ticket_error(interaction, e)
        return
    await interaction.followup.send(
        view=build_participants_card(change, locale, interaction.client), ephemeral=True)


@ticket_group.command(name="participants",
                      description="See and edit who has access to this ticket")
async def ticket_participants(interaction: discord.Interaction):
    # No ack: the answer is a modal, which must be the first response. The
    # lookup is unavoidable (the form says who is in the ticket and why): one indexed query plus the cached module config.
    resolved = await _service_and_ticket(interaction, ack=False)
    if not resolved:
        return
    service, ticket, panel, category = resolved
    await open_participants_modal(interaction, ticket, category)


# --------------------------------------------------------------------------- #
# Claim
# --------------------------------------------------------------------------- #
@ticket_group.command(name="claim", description="Take this ticket in charge")
async def ticket_claim(interaction: discord.Interaction):
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    await run_claim(interaction, resolved[0], force=True)


@ticket_group.command(name="unclaim",
                      description="Release this ticket so anyone can take it")
async def ticket_unclaim(interaction: discord.Interaction):
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    await run_claim(interaction, resolved[0], force=False)


# --------------------------------------------------------------------------- #
# Nudge
# --------------------------------------------------------------------------- #
@ticket_group.command(name="nudge",
                      description="Ping whoever opened this ticket to get an answer")
async def ticket_nudge(interaction: discord.Interaction):
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    await run_nudge(interaction, resolved[0])


# --------------------------------------------------------------------------- #
# Staff thread
# --------------------------------------------------------------------------- #
@ticket_group.command(name="staff-thread",
                      description="Open or join the private staff thread")
async def ticket_staff_thread(interaction: discord.Interaction):
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    await run_staff_thread(interaction, resolved[0])


# --------------------------------------------------------------------------- #
# Info
# --------------------------------------------------------------------------- #
@ticket_group.command(name="info", description="Show this ticket's details")
async def ticket_info(interaction: discord.Interaction):
    resolved = await _service_and_ticket(interaction)
    if not resolved:
        return
    service, ticket, panel, category = resolved
    locale = i18n.get_user_locale(interaction)

    granted = sorted(member_permissions(interaction.user, category, ticket))
    status = 'waiting' if is_waiting_for_member(category, ticket) else ticket['status']
    fields = [
        {"name": t('modules.tickets.fields.opener', locale=locale),
         "value": f"<@{ticket['owner_id']}>"},
        {"name": t('modules.tickets.fields.category', locale=locale),
         "value": f"`{category['name']}`"},
        {"name": t('modules.tickets.fields.status', locale=locale),
         "value": t(f"modules.tickets.status.{status}", locale=locale)},
    ]
    if ticket.get('escalated'):
        fields.append({
            "name": t('modules.tickets.fields.escalated', locale=locale),
            "value": t('modules.tickets.status.escalated', locale=locale),
        })
    if category.get('claim_enabled', True):
        holder = ticket.get('claimed_by')
        fields.append({
            "name": t('modules.tickets.fields.claimed_by', locale=locale),
            "value": f"<@{holder}>" if holder
                     else t('modules.tickets.claim.nobody', locale=locale),
        })
    participants = [f"<@{uid}>" for uid in ticket.get('participants', [])]
    participants += [f"<@&{rid}>" for rid in ticket.get('participant_roles', [])]
    if participants:
        fields.append({
            "name": t('modules.tickets.fields.participants', locale=locale),
            "value": ", ".join(participants)[:1000],
        })
    fields.append({
        "name": t('modules.tickets.fields.your_permissions', locale=locale),
        "value": ", ".join(
            t(f'modules.tickets.permissions.{p}.name', locale=locale) for p in granted
        ) or t('modules.tickets.fields.none', locale=locale),
    })

    await interaction.followup.send(
        view=create_success_message(
            t('modules.tickets.info.title', locale=locale, number=ticket['number']),
            t('modules.tickets.info.description', locale=locale),
            fields=fields),
        ephemeral=True)


# --------------------------------------------------------------------------- #
# Handling statistics
# --------------------------------------------------------------------------- #
async def _stats_scope(interaction: discord.Interaction, service
                       ) -> Optional[List[str]]:
    """Which categories the caller may read ratings for.

    ``None`` means "all of them" — a server administrator. A list means only
    the categories where one of their roles holds the ``stats`` permission.
    Returning an empty list is a real answer too: they hold it nowhere.
    """
    if interaction.user.guild_permissions.manage_guild:
        return None
    module = await service.get_module(interaction.guild.id)
    if module is None:
        return []
    allowed = []
    for panel in module.all_panels:
        for category in panel['categories']:
            granted = member_permissions(interaction.user, category, None)
            if PERM_STATS in granted or PERM_ADMIN in granted:
                allowed.append(category['id'])
    return allowed


@ticket_group.command(
    name="stats",
    description="Ticket handling statistics: volume and member ratings")
@surfaces(private=True)
@app_commands.describe(
    staff="Whose individual ratings to show (leave empty for the whole team)",
    days="How far back to look, in days (default 30)")
async def ticket_stats(interaction: discord.Interaction,
                       staff: Optional[discord.Member] = None,
                       days: Optional[int] = None):
    locale = i18n.get_user_locale(interaction)
    await interaction.response.defer(ephemeral=True, thinking=True)
    service = getattr(interaction.client, 'tickets', None)
    if service is None or not interaction.client.db or interaction.guild is None:
        await send_error(interaction,
                         t('modules.tickets.errors.unavailable', locale=locale), locale)
        return

    categories = await _stats_scope(interaction, service)
    if categories is not None and not categories:
        await send_error(
            interaction,
            t('modules.tickets.errors.missing_permission', locale=locale), locale)
        return

    days = max(1, min(days or DEFAULT_STATS_DAYS, MAX_STATS_DAYS))
    db = interaction.client.db

    if staff is not None:
        summary = await db.staff_rating_summary(
            interaction.guild.id, staff.id, days=days, categories=categories)
        recent = await db.list_staff_ratings(
            interaction.guild.id, staff.id, days=days,
            limit=INDIVIDUAL_RATINGS_SHOWN, categories=categories)
        handled = (await db.staff_handled_counts(
            interaction.guild.id, days=days, categories=categories)).get(staff.id, 0)
        await interaction.followup.send(
            view=build_staff_stats_card(staff, summary, recent, handled,
                                        days=days, locale=locale),
            ephemeral=True)
        return

    leaderboard = await db.guild_rating_leaderboard(
        interaction.guild.id, days=days, categories=categories)
    handled = await db.staff_handled_counts(
        interaction.guild.id, days=days, categories=categories)
    await interaction.followup.send(
        view=build_stats_leaderboard_card(interaction.guild, leaderboard, handled,
                                          days=days, locale=locale, bot=interaction.client),
        ephemeral=True)


# --------------------------------------------------------------------------- #
# The cog (events + registration)
# --------------------------------------------------------------------------- #
class Tickets(commands.Cog):
    """Keeps the ticket table in step with what actually exists in Discord."""

    def __init__(self, bot):
        self.bot = bot
        self.purge_transcripts.start()
        self.follow_up.start()

    async def cog_load(self):
        # In the background: starting must not wait for an upload.
        spawn(button_color_icons.load(self.bot), name="tickets-button-colors")

    def cog_unload(self):
        self.purge_transcripts.cancel()
        self.follow_up.cancel()

    # ------------------------------------------------------------------ #
    # Retention
    # ------------------------------------------------------------------ #
    @tasks.loop(hours=24)
    async def purge_transcripts(self):
        """Drop transcripts past each guild's retention window.

        Driven by the guilds that actually own transcripts rather than by every
        guild Moddy is in: a server that never enabled tickets costs nothing.
        """
        if not self.bot.db:
            return
        service = getattr(self.bot, 'tickets', None)
        if service is None:
            return
        try:
            guild_ids = await self.bot.db.guilds_with_transcripts()
        except Exception as e:
            logger.error(f"[Tickets] Could not list guilds with transcripts: {e}")
            return
        for guild_id in guild_ids:
            try:
                days = await service.setting(guild_id, SETTING_RETENTION)
                if not days:
                    continue  # 0 = keep forever
                removed = await self.bot.db.purge_expired_transcripts(guild_id, days)
                if removed:
                    logger.info(f"[Tickets] Purged {removed} transcript(s) older "
                                f"than {days}d in guild {guild_id}")
            except Exception as e:
                logger.error(f"[Tickets] Transcript purge failed for guild "
                             f"{guild_id}: {e}")

    @purge_transcripts.before_loop
    async def before_purge(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------ #
    # Automatic follow-up
    # ------------------------------------------------------------------ #
    @tasks.loop(minutes=1)
    async def follow_up(self):
        """Nudge the members who opened a ticket and said nothing, or close it."""
        service = getattr(self.bot, 'ticket_follow_up', None)
        if service is None or not self.bot.db:
            return
        try:
            await service.sweep()
        except Exception as e:  # noqa: BLE001 - the loop must survive
            logger.error(f"[Tickets] Follow-up sweep failed: {e}", exc_info=True)

    @follow_up.before_loop
    async def before_follow_up(self):
        await self.bot.wait_until_ready()

    async def _feed_follow_up(self, message: discord.Message) -> None:
        """The opener wrote in a ticket that waits for them. A modmail's member
        writes by DM: ``services/modmail_service.py`` passes that on."""
        follow_up = getattr(self.bot, 'ticket_follow_up', None)
        if follow_up is None or not follow_up.is_waiting(message.channel.id):
            return
        try:
            ticket = await self.bot.tickets.get_ticket(message.channel.id)
            if ticket and ticket['owner_id'] == message.author.id \
                    and ticket.get('follow_up_since') and not is_modmail(ticket):
                follow_up.heard(message.channel, message)
        except Exception as e:  # noqa: BLE001 - the sweep reads it again
            logger.error(f"[Tickets] Follow-up could not note a message of channel "
                         f"{message.channel.id}: {e}")

    # ------------------------------------------------------------------ #
    # Closure detection
    # ------------------------------------------------------------------ #
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """Feed ticket messages to the follow-up and to the closure detector.

        Ordered cheapest-check-first: the vast majority of messages on a server
        are not in a ticket, and the service's in-memory set answers that
        without a query.
        """
        if message.author.bot or message.guild is None:
            return
        service = getattr(self.bot, 'tickets', None)
        detector = getattr(self.bot, 'ticket_closure', None)
        if service is None or not service.is_open_ticket_channel(message.channel.id):
            return
        await self._feed_follow_up(message)
        if detector is None:
            return
        if not detector.looks_like_closure(message.content):
            return  # free, local, and rules out nearly everything

        try:
            ticket = await service.get_ticket(message.channel.id)
            if not ticket or ticket['status'] != 'open':
                return
            if not await service.setting(ticket['guild_id'], SETTING_CLOSURE_DETECTION):
                return
            await detector.consider(message, ticket)
        except TicketError:
            return  # not a ticket any more, or its category is gone
        except Exception as e:
            logger.error(f"[Tickets] Closure detection failed on channel "
                         f"{message.channel.id}: {e}")

    # ------------------------------------------------------------------ #
    # Membership
    # ------------------------------------------------------------------ #
    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        """The author of a ticket left: say so, and offer the closure.

        Not a setting. A ticket whose author is gone is something the staff
        have to be told; whether it should then be closed is their call (a
        category with the automatic follow-up also starts a countdown), and
        the card's button goes through the same `close` permission as any
        other closure.
        """
        if member.bot:
            return
        service = getattr(self.bot, 'tickets', None)
        if service is None or not self.bot.db:
            return
        try:
            await service.announce_owner_left(member.guild, member)
        except Exception as e:
            logger.error(f"[Tickets] Could not handle the departure of "
                         f"{member.id} from guild {member.guild.id}: {e}")

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        """A member came back: put them back into their still-open tickets.

        Leaving a server drops the per-member channel overwrites with it, so
        without this they return to a ticket they opened and can no longer
        read.
        """
        if member.bot:
            return
        service = getattr(self.bot, 'tickets', None)
        if service is None or not self.bot.db:
            return
        try:
            await service.restore_member_access(member)
        except Exception as e:
            logger.error(f"[Tickets] Could not restore ticket access for "
                         f"{member.id} in guild {member.guild.id}: {e}")

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        """A ticket channel deleted by hand must not leave a row behind.

        Without this, the member's open-ticket quota would count a channel that
        no longer exists and they could never open another one.
        """
        service = getattr(self.bot, 'tickets', None)
        if service is None or not self.bot.db:
            return
        try:
            ticket = await service.get_ticket(channel.id)
            if ticket:
                await service.forget_channel(channel.id)
                logger.info(f"[Tickets] #{ticket['number']} forgotten "
                            f"(channel {channel.id} deleted)")
        except Exception as e:
            logger.error(f"[Tickets] Cleanup failed for channel {channel.id}: {e}")

    @commands.Cog.listener()
    async def on_thread_member_join(self, member: discord.ThreadMember):
        """Keep the staff thread staff-only, whoever gets mentioned in it.

        Mentioning somebody inside a thread adds them to it. In a ticket's
        private staff thread that is enough to hand the member the thread the
        staff are discussing them in — one stray ping, no warning. Anyone who
        is not allowed to see this category's tickets as staff is therefore
        pulled straight back out, and the same applies to the people added to
        the ticket by hand: the staff thread is the one room they are not in.
        """
        thread = member.thread
        service = getattr(self.bot, 'tickets', None)
        if service is None or thread is None or thread.parent is None:
            return
        if member.id == self.bot.user.id:
            return

        try:
            ticket = await service.get_ticket(thread.parent.id)
            if not ticket or ticket.get('staff_thread_id') != thread.id:
                return

            guild_member = await get_or_fetch_member(thread.guild, member.id)
            if guild_member is None:
                guild_member = await thread.guild.fetch_member(member.id)

            _, _, category = await service.resolve(thread.parent)
            if service.may_be_in_staff_thread(guild_member, category, ticket):
                return

            if await service.evict_from_staff_thread(thread, guild_member):
                logger.info(f"[Tickets] Removed {member.id} from the staff "
                            f"thread of ticket #{ticket['number']}")
        except (TicketError, discord.HTTPException):
            # Not a ticket any more, or the member left in the meantime.
            return
        except Exception as e:
            logger.error(f"[Tickets] Staff-thread guard failed on thread "
                         f"{thread.id}: {e}")


async def setup(bot):
    await bot.add_cog(Tickets(bot))
    # Published per guild, only where the module is enabled — never globally.
    bot.register_module_commands(MODULE_ID, [ticket_group])
