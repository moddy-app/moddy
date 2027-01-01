"""
Ticket service — every action a ticket can undergo, in one place.

``modules/tickets.py`` owns the *configuration*; this owns the *verbs*. The
slash commands (``cogs/tickets.py``) and the buttons on the ticket message
(``utils/ticket_views.py``) are both thin shells over the methods here, which
is what makes "every ticket action is available as a slash command" true by
construction rather than by discipline.

Reachable as ``bot.tickets``.

Failures are raised as :class:`TicketError` carrying an **i18n key**, never a
formatted string: the caller decides whether to answer in the actor's language
(a slash command) or the ticket's (a message posted in the channel).

Two rules shape the side effects here:

- **A ping is its own message, deleted immediately** (:meth:`TicketService.ping`).
  Discord has delivered the notification by the time it goes, so nothing is
  lost, and a ticket is not left with a permanent wall of blue names on every
  card.
- **The channel's coloured status dot is applied in the background**
  (:meth:`TicketService.sync_status_prefix`). Discord allows two renames per
  channel per ten minutes; making a claim wait that out would be far worse
  than a name catching up late.

See docs/features/TICKETS.md.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple, Union
from weakref import WeakValueDictionary

import discord

from core.tickets.follow_up import starts_at_opening, starts_on_claim
from modules.tickets import (
    BTN_CLOSE,
    BTN_PARTICIPANTS,
    MAX_OPEN_PER_USER_CEILING,
    MODMAIL_PANEL_ID,
    MODULE_ID,
    PERM_ADMIN,
    PERM_CLAIM,
    PERM_CLOSE,
    PERM_MOVE,
    PERM_PARTICIPANTS,
    PERM_RENAME,
    PERM_STAFF_THREAD,
    PERM_UNCLAIM_OTHERS,
    PERM_VIEW,
    PRESENCE_CATEGORY,
    PRESENCE_DM,
    PRESENCE_MANUAL,
    SETTING_KEEP_CHANNEL,
    SETTING_LOG_CHANNEL,
    SETTING_RATING,
    SETTING_TRANSCRIPTS,
    SOURCE_MODMAIL,
    SOURCE_PANEL,
    DEFAULT_SETTINGS,
    apply_status_prefix,
    can_open,
    default_open_message,
    dm_members,
    is_elsewhere,
    is_modmail,
    locate_category,
    member_permissions,
    module_config,
    presence_of,
    render_channel_name,
    render_text,
    staff_guild_id,
    staff_role_ids,
    ticket_status_dot,
)
from utils.background import spawn
from utils.i18n import t
from utils.members import get_or_fetch_member

logger = logging.getLogger('moddy.services.tickets')

# --------------------------------------------------------------------------- #
# Moddy staff tickets
#
# A ticket the Moddy team opens in a server, without going through — or even
# needing — that server's own ticket configuration. It is a normal row in the
# `tickets` table, so every verb, button and command already written works on
# it; these two sentinels are what tell it apart from a configured ticket, and
# `TicketService.staff_ticket_context` builds its panel and category on the fly
# from the guild's Moddy Team role. See docs/features/LINKED_ROLES.md.
# --------------------------------------------------------------------------- #
STAFF_PANEL_ID = "__moddy_staff__"
STAFF_CATEGORY_ID = "__moddy_staff__"
STAFF_NAME_FORMAT = "moddy-{number}"

# Seconds between two nudges of the same ticket: the button is one click away,
# and every click rings somebody's phone.
NUDGE_COOLDOWN = 300

# Permissions the ticket opener (and anyone added by hand) gets in the channel.
_MEMBER_OVERWRITE = discord.PermissionOverwrite(
    view_channel=True,
    send_messages=True,
    read_message_history=True,
    attach_files=True,
    embed_links=True,
    add_reactions=True,
)

# Staff get the same plus the ability to tidy the channel up.
_STAFF_OVERWRITE = discord.PermissionOverwrite(
    view_channel=True,
    send_messages=True,
    read_message_history=True,
    attach_files=True,
    embed_links=True,
    add_reactions=True,
    manage_messages=True,
)

# Same, minus the right to speak: a claimed ticket under `claim_lock` keeps
# every other agent reading along, and an escalation can keep the people added
# by hand in the loop without letting them weigh in.
_STAFF_MUTED_OVERWRITE = discord.PermissionOverwrite(
    view_channel=True,
    send_messages=False,
    read_message_history=True,
    add_reactions=False,
    manage_messages=True,
)

_MEMBER_MUTED_OVERWRITE = discord.PermissionOverwrite(
    view_channel=True,
    send_messages=False,
    read_message_history=True,
    add_reactions=False,
)

_HIDDEN_OVERWRITE = discord.PermissionOverwrite(view_channel=False)


# --------------------------------------------------------------------------- #
# Overwrites and the bot's own permissions
#
# Discord refuses (50013 Missing Permissions) any channel create / edit whose
# overwrites ALLOW *or DENY* a permission the bot does not hold itself in that
# spot -- unless the bot is Administrator. The bot is never required to be
# Administrator (see CLAUDE.md rule 12), so every overwrite map is clamped to
# what the bot effectively has before it is sent. Extras such as
# `manage_messages` for staff then simply degrade: staff keep everything the
# bot can give them, and the ticket still opens.
# --------------------------------------------------------------------------- #
# The permissions without which a ticket cannot work at all, and the English
# label shown to the admin when one is missing. Order = order of the message.
CORE_BOT_PERMISSIONS: Tuple[str, ...] = (
    'view_channel', 'manage_channels', 'manage_roles', 'send_messages',
)

# Where Discord actually checks each of them when a ticket channel is created
# in a category — verified on Top.gg's review server: with `manage_roles`
# denied to @everyone on the category (and Moddy's role holding it
# server-wide), Discord ACCEPTS the create with overwrites; with the category
# hidden from the bot, it refuses (50013). Requiring `manage_roles` inside the
# category was stricter than Discord, and only Administrator got past it.
CATEGORY_CORE_PERMISSIONS: Tuple[str, ...] = ('view_channel', 'manage_channels')
GUILD_CORE_PERMISSIONS: Tuple[str, ...] = ('manage_roles', 'send_messages')


def bot_permissions_for(guild: discord.Guild,
                        parent: Optional[discord.abc.GuildChannel] = None,
                        ) -> discord.Permissions:
    """What the bot holds where a ticket channel is (about to be) created.

    Inside a Discord category that is the bot's permissions *there*; with no
    category, its guild-level permissions. Never looks a role up by name: it is
    whatever Discord computes for the bot member, with or without a Moddy role.
    """
    me = guild.me
    if me is None:
        return discord.Permissions.none()
    if parent is not None:
        return parent.permissions_for(me)
    return me.guild_permissions


def grantable_permissions(guild: discord.Guild,
                          parent: Optional[discord.abc.GuildChannel] = None,
                          ) -> discord.Permissions:
    """What the bot may put in a ticket channel's overwrites.

    Discord checks a *channel create* against the bot's guild-level
    permissions, and a *channel edit* against its permissions in the guild or
    the parent category. A category overwrite can therefore give the bot a
    permission it is not allowed to hand out at creation time (e.g.
    ``manage_messages`` granted on the category only): passing it on to staff
    makes Discord refuse the whole create with 50013 — and Administrator, which
    bypasses the check, would look like the fix. Only what the bot holds in
    BOTH places is safe for every call, so that is what overwrites are clamped
    to. Staff simply lose the extras the bot cannot give them everywhere.
    """
    me = guild.me
    if me is None:
        return discord.Permissions.none()
    guild_perms = me.guild_permissions
    if guild_perms.administrator:
        return guild_perms
    if parent is None:
        return guild_perms
    return discord.Permissions(guild_perms.value & parent.permissions_for(me).value)


def destination_blockers(guild: discord.Guild,
                         parent: Optional[discord.abc.GuildChannel]) -> list:
    """Core permissions the bot lacks in a ticket destination (empty = fine).

    Read where the ticket channel is created: a category's overwrites override
    the bot's server-wide permissions, so a category hidden from ``@everyone``
    (or denying ``manage_channels`` / ``manage_roles``) blocks tickets even
    when the bot's role holds everything but Administrator. Discord itself
    refuses the create in that case (verified: 50013), so this is shown in
    /config as soon as the category is picked rather than on the first click.
    """
    if guild is None or parent is None:
        return []
    # Only what the category itself takes away: the guild-level half is what
    # /config's module permission check already reports.
    return [m for m in missing_core_for(guild, parent)
            if m in CATEGORY_CORE_PERMISSIONS]


def missing_core_for(guild: discord.Guild,
                     parent: Optional[discord.abc.GuildChannel] = None) -> list:
    """Core permissions the bot lacks to create a ticket under ``parent``.

    ``view_channel`` / ``manage_channels`` are read in the category (its
    overwrites can take them away, and Discord then refuses the create);
    ``manage_roles`` / ``send_messages`` at guild level, which is what Discord
    checks for the overwrites the bot sets on the new channel. Order follows
    ``CORE_BOT_PERMISSIONS``. Empty for Administrator.
    """
    me = guild.me
    if me is None:
        return list(CORE_BOT_PERMISSIONS)
    guild_perms = me.guild_permissions
    if guild_perms.administrator:
        return []
    local = bot_permissions_for(guild, parent)
    missing = []
    for name in CORE_BOT_PERMISSIONS:
        where = local if name in CATEGORY_CORE_PERMISSIONS else guild_perms
        if not getattr(where, name):
            missing.append(name)
    return missing


def category_label(parent: Optional[discord.abc.GuildChannel]) -> str:
    """How an error names a category: its name, or a mention when it is hidden.

    A category the bot cannot see is obfuscated by Discord (name
    ``___hidden___``): the mention is resolved by the reader's own client.
    """
    if parent is None:
        return ""
    from utils.bot_permissions import is_obfuscated
    if is_obfuscated(parent):
        return f"<#{parent.id}>"
    return parent.name


def missing_sync_permissions(guild: discord.Guild,
                             channel: discord.abc.GuildChannel) -> list:
    """What the bot lacks to rewrite the overwrites of an EXISTING ticket channel.

    Discord (Edit Channel Permissions): ``MANAGE_ROLES``, held in the guild or
    through an overwrite in the channel. The ticket channel carries the bot's own
    overwrite, so what counts is the bot's permissions IN the channel, not in
    the category it lives in (a category denying ``manage_channels`` to
    @everyone does not matter once the channel has been created). Empty for
    Administrator.
    """
    me = guild.me
    if me is None:
        return ['view_channel', 'manage_roles']
    guild_perms = me.guild_permissions
    if guild_perms.administrator:
        return []
    local = channel.permissions_for(me)
    missing = []
    if not local.view_channel:
        missing.append('view_channel')
    if not (guild_perms.manage_roles or local.manage_roles):
        missing.append('manage_roles')
    return missing


def editable_permissions(guild: discord.Guild,
                         channel: discord.abc.GuildChannel,
                         *, strict: bool = False) -> discord.Permissions:
    """What the bot may put in the overwrites of an existing ticket channel.

    Discord: "Only permissions your bot has in the guild or parent channel (if
    applicable) can be allowed/denied" -- the UNION of both. ``strict`` gives the
    intersection, the retry fallback when Discord disagrees with the union.
    """
    me = guild.me
    if me is None:
        return discord.Permissions.none()
    guild_perms = me.guild_permissions
    if guild_perms.administrator:
        return guild_perms
    parent = getattr(channel, 'category', None)
    parent_perms = parent.permissions_for(me) if parent is not None \
        else discord.Permissions.none()
    if strict:
        return discord.Permissions(guild_perms.value & parent_perms.value) \
            if parent is not None else guild_perms
    return discord.Permissions(guild_perms.value | parent_perms.value)


def missing_core_permissions(perms: discord.Permissions) -> list:
    """Core permissions absent from ``perms`` (empty for Administrator)."""
    if perms.administrator:
        return []
    return [name for name in CORE_BOT_PERMISSIONS if not getattr(perms, name)]


def clamp_overwrite(overwrite: discord.PermissionOverwrite,
                    bot_perms: discord.Permissions) -> discord.PermissionOverwrite:
    """A copy of ``overwrite`` that only touches permissions the bot holds."""
    if bot_perms.administrator:
        return overwrite
    clamped = discord.PermissionOverwrite()
    for name, value in overwrite:
        if value is None:
            continue
        if getattr(bot_perms, name, False):
            setattr(clamped, name, value)
    return clamped


def clamp_overwrites(overwrites: Dict[Any, discord.PermissionOverwrite],
                     bot_perms: discord.Permissions,
                     ) -> Dict[Any, discord.PermissionOverwrite]:
    """Clamp a whole overwrite map (see :func:`clamp_overwrite`)."""
    return {target: clamp_overwrite(ow, bot_perms)
            for target, ow in overwrites.items()}


def _bot_overwrite_flags(modmail: bool = False) -> Iterable[str]:
    """The bot's own overwrite, minus flags this discord.py does not know.

    A modmail also needs ``manage_webhooks`` (the member's messages are posted
    under their own name and avatar) and ``add_reactions`` (the check mark on a
    message that went through). Clamped away like any other when the bot does
    not hold them: the relay then does without.
    """
    wanted = ('view_channel', 'send_messages', 'read_message_history',
              'manage_channels', 'manage_messages', 'pin_messages', 'embed_links',
              'attach_files', 'manage_threads', 'create_private_threads')
    if modmail:
        wanted += ('manage_webhooks', 'add_reactions')
    return [f for f in wanted if f in discord.Permissions.VALID_FLAGS]


class TicketError(Exception):
    """An action that could not be performed, with a translatable reason."""

    def __init__(self, key: str, **params: Any):
        super().__init__(key)
        self.key = key
        self.params = params

    def message(self, locale: str) -> str:
        return t(self.key, locale=locale, **self.params)


#: Where somebody added by hand comes in.
VIA_CHANNEL = "channel"
VIA_DM = "dm"
#: Every message is copied to each of them.
MAX_DM_PARTICIPANTS = 10


@dataclass
class ParticipantChange:
    """What :meth:`TicketService.update_participants` did."""

    ticket: Dict[str, Any]
    category: Dict[str, Any]
    via: str
    added: List[Any] = field(default_factory=list)
    removed: List[Any] = field(default_factory=list)
    refused: List[TicketError] = field(default_factory=list)


class TicketService:
    """Open, close, escalate, move, rename and staff a ticket."""

    def __init__(self, bot):
        self.bot = bot
        self._participant_locks: "WeakValueDictionary[int, asyncio.Lock]" = \
            WeakValueDictionary()
        # Background renames, kept referenced: asyncio only holds a weak
        # reference to a running task, so a fire-and-forget one can be
        # collected mid-flight and the channel would silently keep the wrong
        # status dot.
        self._renames: set = set()
        # Channel id → the dot its running rename has to end on.
        self._dots: Dict[int, Optional[str]] = {}
        # Channel ids of currently open tickets — see the cache section below.
        self._open_channels: set = set()
        self._cache_ready = False
        # Channel id → when its opener was last nudged. In memory on purpose:
        # a restart forgetting it costs one early ping.
        self._nudged: Dict[int, float] = {}

    # ------------------------------------------------------------------ #
    # Resolution
    # ------------------------------------------------------------------ #
    async def get_module(self, guild_id: int):
        """The guild's Tickets module instance, or ``None`` when unconfigured."""
        if not getattr(self.bot, 'module_manager', None):
            return None
        try:
            return await self.bot.module_manager.get_module_instance(guild_id, MODULE_ID)
        except Exception as e:
            logger.error(f"[Tickets] Could not load module for guild {guild_id}: {e}")
            return None

    async def get_ticket(self, channel_id: int) -> Optional[Dict[str, Any]]:
        if not self.bot.db:
            return None
        return await self.bot.db.get_ticket_by_channel(channel_id)

    async def settings(self, guild_id: int) -> Dict[str, Any]:
        """The guild's module-wide ticket settings, defaults when unconfigured."""
        module = await self.get_module(guild_id)
        if module is None:
            return dict(DEFAULT_SETTINGS)
        return getattr(module, 'settings', None) or dict(DEFAULT_SETTINGS)

    async def setting(self, guild_id: int, key: str) -> Any:
        return (await self.settings(guild_id)).get(key, DEFAULT_SETTINGS.get(key))

    # ------------------------------------------------------------------ #
    # Open-ticket channel cache
    #
    # The closure detector looks at every message of every guild. Asking the
    # database "is this channel a ticket?" on each one would be one query per
    # message on a busy server; this set answers it for free. It is a cache of
    # *identities*, never of state: a hit still goes to the database for the
    # ticket itself.
    # ------------------------------------------------------------------ #
    def remember_open_ticket(self, channel_id: int) -> None:
        self._open_channels.add(int(channel_id))

    def forget_open_ticket(self, channel_id: int) -> None:
        self._open_channels.discard(int(channel_id))

    def is_open_ticket_channel(self, channel_id: int) -> bool:
        """Whether this channel is a known open ticket.

        Before the cache is hydrated it answers ``True`` for everything rather
        than risk missing real tickets during the first seconds after a boot —
        a false positive costs one query, a false negative loses the feature.
        """
        if not self._cache_ready:
            return True
        return int(channel_id) in self._open_channels

    async def hydrate_open_tickets(self) -> None:
        """Fill the cache from the database, once, at startup."""
        if not self.bot.db:
            return
        try:
            rows = await self.bot.db.list_open_ticket_channels()
        except Exception as e:
            logger.error(f"[Tickets] Could not hydrate the open-ticket cache: {e}")
            return
        self._open_channels = {int(cid) for cid in rows}
        self._cache_ready = True
        logger.info(f"[Tickets] Open-ticket cache: {len(self._open_channels)} channels")

    async def resolve(self, channel: discord.abc.GuildChannel
                      ) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        """``(ticket, panel, category)`` for a ticket channel.

        Raises :class:`TicketError` when the channel is not a ticket, or when
        the category it was opened in has since been deleted from the config —
        the two states every caller has to handle anyway.
        """
        ticket = await self.get_ticket(channel.id)
        if not ticket:
            raise TicketError('modules.tickets.errors.not_a_ticket')

        # A Moddy staff ticket carries no server configuration at all: its
        # category is built on the spot from the guild's Moddy Team role, so it
        # keeps working in a server that never enabled the module — and stops
        # depending on a config an admin could delete mid-conversation.
        if ticket['panel_id'] == STAFF_PANEL_ID:
            return (ticket, *await self.staff_ticket_context(channel.guild))

        module = await self.get_module(ticket['guild_id'])
        if not module:
            raise TicketError('modules.tickets.errors.module_disabled')

        panel, category = locate_category(
            module_config(module), ticket['panel_id'], ticket['category_id'])
        if not category:
            raise TicketError('modules.tickets.errors.category_gone')
        return ticket, panel, category

    # ------------------------------------------------------------------ #
    # The two servers of a modmail
    #
    # ``guild_id`` is the members' server: its configuration, its name in every
    # DM, its log, its archives. ``channel_guild_id`` is where the staff answer:
    # the channel, its roles, what is written in it. They are the same server
    # unless the modmail is answered from another one.
    # ------------------------------------------------------------------ #
    def home_guild(self, channel: discord.abc.GuildChannel,
                   ticket: Dict[str, Any]) -> discord.Guild:
        if ticket.get('guild_id') in (None, channel.guild.id):
            return channel.guild
        return self.bot.get_guild(ticket['guild_id']) or channel.guild

    def ticket_channel(self, ticket: Dict[str, Any]) -> Optional[discord.abc.GuildChannel]:
        guild = self.bot.get_guild(ticket.get('channel_guild_id') or ticket['guild_id'])
        return guild.get_channel(ticket['channel_id']) if guild else None

    async def ticket_locale(self, guild: discord.Guild) -> str:
        """Language a ticket speaks: the server language.

        Categories used to carry one each, which meant the same server could
        greet a member in French in one category and in English in the next.
        See ``utils/guild_language.py``.
        """
        from utils.guild_language import guild_locale
        return await guild_locale(self.bot, guild)

    # ------------------------------------------------------------------ #
    # Authorization
    # ------------------------------------------------------------------ #
    def require(self, member: discord.Member, category: Dict[str, Any],
                ticket: Dict[str, Any], permission: str) -> set:
        """Assert ``member`` holds ``permission`` here; return all their perms."""
        granted = member_permissions(member, category, ticket)
        if permission not in granted:
            raise TicketError('modules.tickets.errors.missing_permission')
        return granted

    # ------------------------------------------------------------------ #
    # Channel permissions
    # ------------------------------------------------------------------ #
    async def resolve_ticket_members(
        self, guild: discord.Guild, ticket: Dict[str, Any]
    ) -> Dict[int, discord.Member]:
        """Resolve everyone who needs a personal overwrite on a ticket channel.

        One REST fetch per person missing from the cache, only for the handful
        of people actually on a ticket. Feed the result to `build_overwrites`.
        """
        # The opener of a modmail is never in the channel.
        wanted = {None if is_modmail(ticket) else ticket.get('owner_id'), ticket.get('claimed_by'),
                  *ticket.get('participants', [])}
        resolved: Dict[int, discord.Member] = {}
        for uid in wanted:
            if not uid:
                continue
            member = await get_or_fetch_member(guild, int(uid))
            if member is not None:
                resolved[int(uid)] = member
        return resolved

    def build_overwrites(self, guild: discord.Guild, category: Dict[str, Any],
                         ticket: Dict[str, Any],
                         members: Optional[Dict[int, discord.Member]] = None,
                         ) -> Dict[Union[discord.Role, discord.Member],
                                   discord.PermissionOverwrite]:
        """The full overwrite map for a ticket channel, from scratch.

        Rebuilding the whole map on every change (instead of patching it) is
        what keeps escalation, closure and participant edits from drifting into
        states nobody can explain.

        - **Escalated** tickets only keep the roles holding ``admin``. The
          people kept in them can be muted rather than dropped
          (``escalation_mute``): still reading, no longer weighing in.
        - **Claimed** tickets under ``claim_lock`` let only the claimer, the
          responsibles, the opener and the manually added people speak.
          Everyone else on the staff side keeps reading — a locked ticket is
          not a private one.
        - **Modmails** never include their opener, whatever their state: they
          read and answer from their DMs.
        - **Closed** tickets keep staff and hide the channel from the member
          side, so a closed ticket disappears from the opener's channel list
          without losing anything: reopening restores it exactly.
        """
        # Guilds are no longer chunked at startup (config.CHUNK_GUILDS_AT_STARTUP),
        # so an opener who has not spoken recently may not be in the member cache
        # -- and a missing overwrite locks them out of their own ticket. Callers
        # resolve the people involved beforehand with `resolve_ticket_members()`
        # and pass them in; `guild.get_member` stays the fallback so this method
        # remains synchronous and usable on its own.
        def _lookup(uid: int) -> Optional[discord.Member]:
            if members is not None:
                found = members.get(uid)
                if found is not None:
                    return found
            return guild.get_member(uid)

        escalated = bool(ticket.get('escalated'))
        closed = ticket.get('status') == 'closed'
        muted = escalated and bool(ticket.get('escalation_mute'))

        claimer_id = ticket.get('claimed_by')
        # The lock only bites while somebody actually holds the ticket: an
        # unclaimed ticket that nobody may answer would be a dead end.
        locked = bool(
            category.get('claim_enabled', True)
            and category.get('claim_lock')
            and claimer_id and not closed and not escalated
        )
        responsible_ids = set(staff_role_ids(category, permission=PERM_ADMIN))

        overwrites: Dict[Any, discord.PermissionOverwrite] = {
            guild.default_role: _HIDDEN_OVERWRITE,
        }
        if guild.me:
            overwrites[guild.me] = discord.PermissionOverwrite(
                **{flag: True for flag in _bot_overwrite_flags(is_modmail(ticket))})

        # Staff roles.
        wanted = PERM_ADMIN if escalated else PERM_VIEW
        for role_id in staff_role_ids(category, permission=wanted):
            role = guild.get_role(role_id)
            if not role:
                continue
            silence = locked and role_id not in responsible_ids
            overwrites[role] = _STAFF_MUTED_OVERWRITE if silence else _STAFF_OVERWRITE

        if not closed:
            # The opener and everyone added by hand, members and roles alike.
            # Escalation deliberately keeps them (the opener has to stay, and
            # the manual participants are an explicit staff decision — the
            # escalate flow offers to drop them, or to keep them read-only).
            for role_id in ticket.get('participant_roles', []):
                role = guild.get_role(role_id)
                if role:
                    overwrites.setdefault(role, _MEMBER_MUTED_OVERWRITE if muted
                                          else _MEMBER_OVERWRITE)
            member_ids = [*([] if is_modmail(ticket) else [ticket['owner_id']]),
                          *ticket.get('participants', [])]
            for user_id in member_ids:
                member = _lookup(user_id)
                if member and member not in overwrites:
                    overwrites[member] = (_MEMBER_MUTED_OVERWRITE if muted
                                          else _MEMBER_OVERWRITE)

        # The claimer, last: a member overwrite outranks the role one they were
        # just muted through, which is the whole point of claiming.
        if locked and claimer_id:
            claimer = _lookup(claimer_id)
            if claimer:
                overwrites[claimer] = _STAFF_OVERWRITE

        return overwrites

    def safe_overwrites(self, guild: discord.Guild, category: Dict[str, Any],
                        ticket: Dict[str, Any],
                        members: Optional[Dict[int, discord.Member]] = None,
                        parent: Optional[discord.abc.GuildChannel] = None,
                        ) -> Dict[Union[discord.Role, discord.Member],
                                  discord.PermissionOverwrite]:
        """:meth:`build_overwrites`, clamped to what the bot may actually set.

        Raises ``TicketError('missing_bot_permissions')`` naming the missing
        core permissions rather than letting Discord answer a bare 50013.
        Hiding the channel from ``@everyone`` is part of the map, so a bot that
        cannot see the channel refuses instead of silently leaking the ticket.
        """
        missing = missing_core_for(guild, parent)
        if missing:
            listed = ", ".join(f"`{m}`" for m in missing)
            if parent is not None and all(m in CATEGORY_CORE_PERMISSIONS for m in missing):
                # Server-wide permissions do not help here: the category's own
                # overwrites take precedence over them (only Administrator
                # ignores them), so the fix must be named as "on the category".
                raise TicketError(
                    'modules.tickets.errors.missing_bot_permissions_category',
                    permissions=listed, category=category_label(parent))
            raise TicketError('modules.tickets.errors.missing_bot_permissions',
                              permissions=listed)
        return clamp_overwrites(
            self.build_overwrites(guild, category, ticket, members),
            grantable_permissions(guild, parent))

    # ------------------------------------------------------------------ #
    # Pings
    # ------------------------------------------------------------------ #
    # ------------------------------------------------------------------ #
    # Membership changes
    #
    # Neither of these is optional, and neither closes or opens anything on
    # its own. A ticket whose author has left is not automatically over — the
    # staff may still have work to finish or a decision to record — so Moddy
    # says so and leaves the decision to somebody who holds `close`. And a
    # member who comes back gets their channel back rather than a ticket they
    # can no longer read, which is what a plain rejoin would otherwise mean.
    # ------------------------------------------------------------------ #
    async def announce_owner_left(self, guild: discord.Guild,
                                  user: discord.abc.User) -> int:
        """Tell each of this member's open tickets that they left the server.

        Only the tickets they *opened*: a ticket does not lose its purpose
        because somebody who had been added to it left. Returns how many were
        announced in.
        """
        from utils.ticket_views import build_owner_left_card

        if not self.bot.db:
            return 0
        tickets = await self.bot.db.list_member_open_tickets(
            guild.id, user.id, owned_only=True)
        if not tickets:
            return 0

        locale = await self.ticket_locale(guild)
        announced = 0
        for ticket in tickets:
            channel = self.ticket_channel(ticket)
            if not isinstance(channel, discord.TextChannel):
                continue
            try:
                if channel.guild.id != guild.id:
                    locale = await self.ticket_locale(channel.guild)
                closes_at = await self._start_departure(channel)
                await channel.send(view=build_owner_left_card(
                    user, locale=locale, modmail=is_modmail(ticket),
                    closes_at=closes_at))
                announced += 1
            except (discord.Forbidden, discord.HTTPException) as e:
                # Nobody was told: nothing may close behind their back.
                await self._stop_follow_up(channel.id)
                logger.warning(f"[Tickets] Could not announce the departure of "
                               f"{user.id} in {channel.id}: {e}")
        if announced:
            logger.info(f"[Tickets] {user.id} left guild {guild.id}: "
                        f"{announced} open ticket(s) announced")
        return announced

    async def _start_departure(self, channel: discord.TextChannel):
        """When the ticket closes by itself, or ``None``: the card must go out."""
        follow_up = getattr(self.bot, 'ticket_follow_up', None)
        if follow_up is None:
            return None
        try:
            return await follow_up.owner_left(channel)
        except Exception as e:  # noqa: BLE001 - then the staff decide, as without it
            logger.error(f"[Tickets] Could not start the countdown of {channel.id}: {e}",
                         exc_info=True)
            return None

    async def restore_member_access(self, member: discord.Member) -> int:
        """Put a returning member back into the open tickets they belong to.

        Their channel overwrite went with them when they left, so without this
        they come back to a ticket they cannot read — including the one they
        opened themselves. Rebuilt from the stored ticket rather than patched,
        so a claim lock or an escalation that happened while they were away is
        honoured exactly as it would be for anyone else.
        """
        if not self.bot.db:
            return 0
        tickets = await self.bot.db.list_member_open_tickets(
            member.guild.id, member.id)
        restored = 0
        for ticket in tickets:
            channel = member.guild.get_channel(ticket['channel_id'])
            if not isinstance(channel, discord.TextChannel):
                continue
            try:
                _t, _panel, category = await self.resolve(channel)
            except TicketError:
                continue  # the category is gone; nothing to rebuild against
            try:
                await self.sync_permissions(channel, category, ticket)
                restored += 1
            except (discord.Forbidden, discord.HTTPException) as e:
                logger.warning(f"[Tickets] Could not restore {member.id}'s "
                               f"access to {channel.id}: {e}")
            if ticket['owner_id'] == member.id and ticket.get('owner_left_at'):
                await self.bot.ticket_follow_up.owner_back(channel, member)
        if restored:
            logger.info(f"[Tickets] {member.id} rejoined guild "
                        f"{member.guild.id}: access restored to {restored} ticket(s)")
        return restored

    # ------------------------------------------------------------------ #
    # Ticket logs
    #
    # A dedicated channel, configured on the module rather than through
    # `core/serverlogs/`: that registry catalogues the 163 *Discord* events, and a
    # ticket closing is an application event of Moddy's own making. One card
    # per closure, edited in place when a rating lands afterwards — which is
    # why the transcript row remembers where it was posted.
    # ------------------------------------------------------------------ #
    async def post_ticket_log(self, guild: discord.Guild, ticket: Dict[str, Any],
                              category: Dict[str, Any], actor: discord.abc.User,
                              reason: Optional[str], *,
                              transcript: Optional[Dict[str, Any]] = None,
                              locale: Optional[str] = None) -> None:
        """Post the closing card in the ticket log channel. Never fatal."""
        from utils.ticket_views import build_ticket_log_card

        channel_id = await self.setting(guild.id, SETTING_LOG_CHANNEL)
        if not channel_id:
            return
        channel = guild.get_channel(int(channel_id))
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return

        locale = locale or await self.ticket_locale(guild)
        try:
            message = await channel.send(view=build_ticket_log_card(
                guild, ticket, category, actor, reason,
                transcript=transcript, locale=locale, bot=self.bot))
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning(f"[Tickets] Could not post the ticket log in "
                           f"{channel_id}: {e}")
            return

        if transcript and self.bot.db:
            try:
                await self.bot.db.set_transcript_log_message(
                    transcript['id'], channel_id=channel.id, message_id=message.id)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[Tickets] Could not remember the log message "
                               f"of transcript {transcript['id']}: {e}")

    async def refresh_ticket_log(self, transcript: Dict[str, Any]) -> None:
        """Re-render a posted log card, now that its rating exists.

        Best effort by design: a log card that cannot be edited (deleted
        message, revoked permission, channel gone) must never turn a member's
        rating into an error.
        """
        from utils.ticket_views import build_ticket_log_card

        channel_id = transcript.get('log_channel_id')
        message_id = transcript.get('log_message_id')
        if not channel_id or not message_id:
            return
        guild = self.bot.get_guild(transcript['guild_id'])
        if guild is None:
            return
        channel = guild.get_channel(int(channel_id))
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return

        rating = None
        if self.bot.db:
            rating = await self.bot.db.get_ticket_rating(transcript['id'])

        ticket = {
            'number': transcript['ticket_number'],
            'owner_id': transcript['owner_id'],
            'claimed_by': transcript.get('claimed_by'),
            'participants': transcript.get('participants') or [],
            'opened_at': transcript['opened_at'],
            'closed_at': transcript['closed_at'],
        }
        category = {'name': transcript['category_name']}
        actor = (guild.get_member(transcript['closed_by'])
                 or self.bot.get_user(transcript['closed_by']))
        locale = await self.ticket_locale(guild)
        try:
            message = channel.get_partial_message(int(message_id))
            await message.edit(view=build_ticket_log_card(
                guild, ticket, category, actor, transcript.get('close_reason'),
                transcript=transcript, rating=rating, locale=locale, bot=self.bot))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as e:
            logger.warning(f"[Tickets] Could not refresh the ticket log card "
                           f"for transcript {transcript['id']}: {e}")

    async def ping(self, channel: discord.TextChannel,
                   mentions: Optional[str]) -> None:
        """Notify people with a message that deletes itself immediately.

        A mention printed inside the ticket card would stay there forever,
        turning every ticket into a wall of blue names nobody reads twice. A
        throwaway message rings exactly once and leaves the channel clean —
        Discord has already delivered the notification by the time it goes.
        Best effort: a ping that cannot be sent is never worth an error.
        """
        if not mentions:
            return
        try:
            message = await channel.send(
                mentions,
                allowed_mentions=discord.AllowedMentions(users=True, roles=True),
            )
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not ping in {channel.id}: {e}")
            return
        try:
            await message.delete()
        except discord.HTTPException:
            # Left behind rather than retried: the notification is already out,
            # and a stray mention line is a cosmetic problem, not a failure.
            pass

    # ------------------------------------------------------------------ #
    # Channel name status
    # ------------------------------------------------------------------ #
    async def sync_status_prefix(self, channel: discord.TextChannel,
                                 category: Dict[str, Any],
                                 ticket: Dict[str, Any]) -> None:
        """Bring the coloured dot in the channel name in line with the state.

        Fired and forgotten on purpose. Discord allows two channel renames per
        ten minutes; a busy ticket that is claimed, released and re-claimed
        would otherwise make the *action* wait out the rate limit while
        discord.py sleeps on the request. The claim itself is already stored
        and its permissions already applied — the name catching up late is the
        cheap half. One rename at a time per channel: states that come and go
        while it waits cost nothing, and the last one always wins.
        """
        dot = ticket_status_dot(category, ticket)
        if channel.id in self._dots:
            self._dots[channel.id] = dot
            return
        if apply_status_prefix(channel.name, dot) == channel.name:
            return
        self._dots[channel.id] = dot

        async def rename():
            try:
                while True:
                    sent = self._dots[channel.id]
                    await channel.edit(name=apply_status_prefix(channel.name, sent),
                                       reason="Moddy tickets: status")
                    if self._dots[channel.id] == sent:
                        return
            except discord.HTTPException as e:
                logger.warning(f"[Tickets] Could not update the status of "
                               f"channel {channel.id}: {e}")
            finally:
                self._dots.pop(channel.id, None)

        task = asyncio.create_task(rename())
        self._renames.add(task)
        task.add_done_callback(self._renames.discard)

    async def sync_permissions(self, channel: discord.TextChannel,
                               category: Dict[str, Any],
                               ticket: Dict[str, Any]) -> bool:
        """Push the rebuilt overwrite map onto the channel.

        Checked IN the ticket channel (the bot's own overwrite lives there), not
        in its category. Discord compares the overwrites to the permissions the
        bot holds "in the guild or parent channel": the union is tried first and
        the safer intersection if Discord still answers 403 (two-factor servers
        and odd setups). Never raises: callers treat ``False`` as "the channel
        keeps its previous permissions".
        """
        guild = channel.guild
        missing = missing_sync_permissions(guild, channel)
        if missing:
            logger.warning(f"[Tickets] Cannot sync overwrites on {channel.id}: "
                           f"bot lacks {', '.join(missing)}")
            return False
        try:
            members = await self.resolve_ticket_members(guild, ticket)
            wanted = self.build_overwrites(guild, category, ticket, members)
        except Exception as e:  # noqa: BLE001 - a lookup must not break a ticket action
            logger.error(f"[Tickets] Could not build overwrites for {channel.id}: {e}",
                         exc_info=True)
            return False

        attempts = [editable_permissions(guild, channel),
                    editable_permissions(guild, channel, strict=True)]
        if attempts[0].value == attempts[1].value:
            attempts = attempts[:1]
        for index, allowed in enumerate(attempts):
            try:
                await channel.edit(
                    overwrites=clamp_overwrites(wanted, allowed),
                    reason="Moddy tickets: permission sync",
                )
                return True
            except discord.Forbidden as e:
                if index + 1 < len(attempts) and e.code != 50001:
                    continue
                logger.warning(f"[Tickets] Missing permissions to sync overwrites on "
                               f"channel {channel.id}: {e.code} {e.text}")
            except discord.NotFound:
                logger.info(f"[Tickets] Channel {channel.id} is gone, nothing to sync")
            except discord.HTTPException as e:
                logger.error(f"[Tickets] Could not sync overwrites on {channel.id}: {e}")
            break
        return False

    # ------------------------------------------------------------------ #
    # Open
    # ------------------------------------------------------------------ #
    async def open_ticket(self, member: discord.Member, panel: Dict[str, Any],
                          category: Dict[str, Any]) -> discord.TextChannel:
        """Create the ticket channel and post its pinned control message.

        A category of the modmail entry gives a modmail: same channel, minus
        its opener (see :meth:`build_overwrites`). The DM side — the picker,
        the opening card, the relay — is ``services/modmail_service.py``, which
        is also the only caller that passes such a category.
        """
        from utils.ticket_views import build_ticket_message

        guild = member.guild
        source = (SOURCE_MODMAIL if panel['id'] == MODMAIL_PANEL_ID else SOURCE_PANEL)
        modmail = source == SOURCE_MODMAIL

        if not category.get('enabled'):
            raise TicketError('modules.tickets.errors.category_disabled')
        if not can_open(member, category):
            raise TicketError('modules.tickets.errors.cannot_open')

        # Everything about the channel happens on `host`, the rest on `guild`.
        host = guild
        if modmail:
            host = self.bot.get_guild(staff_guild_id(panel, guild.id))
            if host is None:
                raise TicketError('modules.tickets.errors.destination_missing')
        parent = host.get_channel(category['discord_category_id']) \
            if category.get('discord_category_id') else None
        if not isinstance(parent, discord.CategoryChannel):
            raise TicketError('modules.tickets.errors.destination_missing')

        if not self.bot.db:
            raise TicketError('modules.tickets.errors.unavailable')

        if modmail:
            # One conversation at a time across every server: with two of them
            # open, a DM would not say which server it is meant for.
            await self._require_no_open_modmail(member.id)
        else:
            open_count = await self.bot.db.count_open_tickets(
                guild.id, member.id, category['id'])
            if open_count >= category.get('max_open_per_user', 1):
                raise TicketError('modules.tickets.errors.too_many_open',
                                  max=category.get('max_open_per_user', 1))

        # The number is predicted first so the channel can be created with its
        # final name, its final overwrites and its topic in ONE call. Renaming
        # afterwards would spend one of the two renames Discord allows per
        # channel per 10 minutes, and a staffer's /ticket rename right after
        # opening would then hang.
        locale = await self.ticket_locale(host)
        number = await self.bot.db.next_ticket_number(guild.id)
        draft = {'owner_id': member.id, 'status': 'open', 'escalated': False,
                 'participants': [], 'participant_roles': [], 'claimed_by': None,
                 'source': source}
        follow_up = getattr(self.bot, 'ticket_follow_up', None)
        if follow_up is not None and starts_at_opening(category):
            draft['follow_up_since'] = discord.utils.utcnow()  # it starts below
        members = await self.resolve_ticket_members(host, draft)
        try:
            channel = await host.create_text_channel(
                name=apply_status_prefix(
                    render_channel_name(category, member=member, number=number),
                    ticket_status_dot(category, draft)),
                category=parent,
                overwrites=self.safe_overwrites(host, category, draft, members, parent),
                topic=t('modules.tickets.channel.topic', locale=locale,
                        number=number, category=category['name'],
                        user=str(member), user_id=member.id)[:1024],
                reason=f"Moddy ticket opened by {member} ({member.id})",
            )
        except discord.Forbidden as e:
            # Logged with Discord's own code and text: a bare 50013 shown to the
            # member is otherwise the only trace, and it cannot be diagnosed.
            logger.warning(f"[Tickets] Channel creation refused in guild {guild.id} "
                           f"(category {category.get('id')}): {e.code} {e.text}")
            raise TicketError('modules.tickets.errors.cannot_create_channel_category',
                              category=category_label(parent))
        except discord.HTTPException as e:
            logger.error(f"[Tickets] Channel creation failed in guild {guild.id}: {e}")
            raise TicketError('modules.tickets.errors.cannot_create_channel')

        # The channel id is part of the row, so the channel comes first and the
        # row is written immediately after; a channel whose insert fails is
        # deleted again rather than left dangling.
        ticket = await self.bot.db.create_ticket(
            guild_id=guild.id, channel_id=channel.id, panel_id=panel['id'],
            category_id=category['id'], owner_id=member.id, number=number,
            source=source,
            **({'channel_guild_id': host.id} if host.id != guild.id else {}),
        )
        if not ticket:
            try:
                await channel.delete(reason="Moddy tickets: could not register the ticket")
            except discord.HTTPException as e:
                logger.warning(f"[Tickets] Could not remove the unregistered channel "
                               f"{channel.id}: {e}")
            raise TicketError('modules.tickets.errors.unavailable')

        self.remember_open_ticket(channel.id)

        # The control message: pinned, so it stays reachable however long the
        # conversation gets. The whole of its text is the category's opening
        # message — title line and footer included — so an admin controls every
        # word their members read.
        rendered = await self._control_body(channel, ticket, category, member,
                                            guild, locale)
        try:
            message = await channel.send(
                view=build_ticket_message(ticket, category, rendered, locale=locale))
            await message.pin(reason="Moddy tickets: control message")
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not post the control message in "
                           f"{channel.id}: {e}")

        # The pings come after, in their own throwaway message: they ring once
        # and leave nothing behind in the ticket.
        # With the automatic follow-up, only the member is: the staff are rung
        # once there is a request to read (unless it waits for the claim).
        followed = False
        if follow_up is not None and starts_at_opening(category):
            try:
                await follow_up.start(channel, ticket, category, member)
                followed = True
            except Exception as e:  # noqa: BLE001 - then open like any other ticket
                logger.error(f"[Tickets] Could not start the follow-up of "
                             f"{channel.id}: {e}", exc_info=True)
        if not followed:
            await self.sync_status_prefix(channel, category, ticket)
            await self.ping(channel, self._open_ping_content(
                host, category, None if modmail else member))

        logger.info(f"[Tickets] #{ticket['number']} opened in guild {guild.id} "
                    f"by {member.id} (category {category['id']})")
        stats = getattr(self.bot, "stats", None)
        if stats is not None:
            stats.incr("ticket.opened", guild_id=guild.id,
                       dims={"panel": str(panel.get('id'))})
        return channel

    async def _control_body(self, channel: discord.TextChannel, ticket: Dict[str, Any],
                            category: Dict[str, Any], member: discord.abc.User,
                            guild: discord.Guild, locale: str) -> str:
        """The text of the pinned message. ``guild`` is the members' server.

        In a modmail the member never sees this channel: their opening message
        goes to their DM, and the staff get a card saying who is writing.
        """
        if is_modmail(ticket):
            from utils.modmail_views import staff_card_body
            return await staff_card_body(
                self.bot, member, ticket, category, locale,
                server=guild.name if channel.guild.id != guild.id else None)
        body = category.get('open_message') or default_open_message(locale)
        return render_text(body, member=member, guild=guild, category=category,
                           number=ticket['number'], channel=channel)

    async def _find_control_message(self, channel: discord.TextChannel
                                    ) -> Optional[discord.Message]:
        """The pinned message of a ticket: no id is stored, its buttons tell it.

        Looked for in the pins, then among the first messages of the channel
        (Moddy may not have been allowed to pin it, or somebody unpinned it).
        """
        from utils.ticket_views import is_control_message

        me = channel.guild.me
        for messages in (channel.pins(), channel.history(limit=10, oldest_first=True)):
            async for message in messages:
                if message.author.id == me.id and is_control_message(message):
                    return message
        return None

    async def refresh_control_message(self, channel: discord.TextChannel,
                                      ticket: Dict[str, Any],
                                      category: Dict[str, Any]) -> bool:
        """Redraw the pinned message for ``category``: its text and its buttons.

        Best effort: the ticket has already changed category, and its buttons
        read the category on every click whatever the message shows.
        """
        from utils.ticket_views import build_ticket_message

        try:
            guild = self.home_guild(channel, ticket)
            owner = await get_or_fetch_member(guild, ticket['owner_id']) \
                or await self.bot.fetch_user(ticket['owner_id'])
            message = await self._find_control_message(channel)
            if message is None:
                logger.info(f"[Tickets] No control message to refresh in {channel.id}")
                return False
            locale = await self.ticket_locale(channel.guild)
            body = await self._control_body(channel, ticket, category, owner, guild, locale)
            await message.edit(view=build_ticket_message(ticket, category, body,
                                                         locale=locale))
            return True
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not refresh the control message of "
                           f"{channel.id}: {e}")
        except Exception as e:  # noqa: BLE001 - the move itself is already done
            logger.error(f"[Tickets] Could not refresh the control message of "
                         f"{channel.id}: {e}", exc_info=True)
        return False

    async def _require_no_open_modmail(self, user_id: int) -> None:
        """Refuse a second conversation, naming the server of the first one."""
        relay = getattr(self.bot, 'modmail', None)
        current = [ticket for ticket in await relay.open_modmails(user_id)
                   if ticket['owner_id'] == user_id] if relay is not None else []
        if current:
            guild = self.bot.get_guild(current[0]['guild_id'])
            raise TicketError('modules.tickets.modmail.errors.already_open',
                              server=guild.name if guild else "—")

    def _open_ping_content(self, guild: discord.Guild, category: Dict[str, Any],
                           member: Optional[discord.Member]) -> Optional[str]:
        """Who is rung when a ticket opens: the opener, the ping roles, the staff.

        ``member`` is ``None`` for a modmail, whose opener is not in the channel.

        The staff half is the roles that can actually work this category —
        pinging a role that cannot even see the ticket would be noise — and it
        is opt-out per category (``ping_staff_roles``), because a server with a
        dedicated ping role does not want both.
        """
        parts = [member.mention] if member else []
        seen = set()
        role_ids = list(category.get('ping_role_ids', []))
        if category.get('ping_staff_roles', True):
            role_ids += staff_role_ids(category, permission=PERM_VIEW)
        for role_id in role_ids:
            if role_id in seen:
                continue
            seen.add(role_id)
            role = guild.get_role(role_id)
            if role:
                parts.append(role.mention)
        return " ".join(parts) if parts else None

    # ------------------------------------------------------------------ #
    # Moddy staff tickets
    # ------------------------------------------------------------------ #
    async def staff_ticket_context(self, guild: discord.Guild
                                   ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """``(panel, category)`` for the staff tickets of ``guild``.

        Built on every call rather than stored: the only thing it depends on is
        which roles are the guild's Moddy Team roles *right now*. A role deleted
        and recreated therefore fixes an existing ticket, and a server that
        never touched the Tickets module has a working category all the same.
        """
        from modules.tickets import normalize_category
        from utils.moddy_team_role import KINDS, find_team_role

        locale = await self.ticket_locale(guild)
        name = t('staff.team.ticket.category', locale=locale)

        # Both Moddy Team roles, whichever of them the server has. A manager
        # holds the base role too, so this changes nothing for them — what it
        # covers is a server that only ever created the manager role, where
        # granting the base role alone would open the ticket to nobody.
        permissions = {}
        for kind in KINDS:
            role = await find_team_role(self.bot, guild, kind)
            if role is not None:
                permissions[str(role.id)] = [PERM_ADMIN]

        category = normalize_category({
            'id': STAFF_CATEGORY_ID,
            'name': name,
            # The Moddy Team roles are the *only* roles that get anything here
            # — the same rule as t.access. Server administrators keep full
            # access through member_permissions' administrator branch, which is
            # what makes this readable to the people who own the server.
            'permissions': permissions,
            'buttons': [BTN_CLOSE, BTN_PARTICIPANTS],
            # Claiming is a queue-management tool for a server's own support
            # team. A staff ticket has exactly one team on it already.
            'claim_enabled': False,
            'name_format': STAFF_NAME_FORMAT,
            'ping_staff_roles': False,
            # The quota exists to stop members flooding a server. It has no
            # meaning for a ticket only the Moddy team can open.
            'max_open_per_user': MAX_OPEN_PER_USER_CEILING,
            'enabled': True,
        })
        return {'id': STAFF_PANEL_ID, 'name': name}, category

    async def open_staff_ticket(self, guild: discord.Guild,
                                actor: discord.abc.User,
                                reason: Optional[str] = None
                                ) -> discord.TextChannel:
        """Open a Moddy staff ticket in ``guild`` — no server config involved.

        This is the same ticket as any other (same table, same buttons, same
        verbs), opened straight into a channel of its own instead of through a
        panel the server configured. Two things differ, and both follow from
        who it is for:

        - It is created **outside any Discord category**, so it never inherits
          overwrites from a category chosen for the server's own tickets.
        - Its opener is the staffer, who may well not be a member of the guild.
          They are then simply absent from the overwrites — the ticket belongs
          to the Moddy Team role and to the server's administrators, and reads
          exactly the same either way.
        """
        from utils.ticket_views import build_ticket_message

        if not self.bot.db:
            raise TicketError('modules.tickets.errors.unavailable')

        me = guild.me
        if not me:
            raise TicketError('modules.tickets.errors.cannot_create_channel')
        missing = missing_core_permissions(me.guild_permissions)
        if missing:
            raise TicketError('modules.tickets.errors.missing_bot_permissions',
                              permissions=", ".join(f"`{m}`" for m in missing))

        locale = await self.ticket_locale(guild)
        _panel, category = await self.staff_ticket_context(guild)
        number = await self.bot.db.next_ticket_number(guild.id)
        draft = {'owner_id': actor.id, 'status': 'open', 'escalated': False,
                 'participants': [], 'participant_roles': [], 'claimed_by': None}

        members = await self.resolve_ticket_members(guild, draft)
        try:
            channel = await guild.create_text_channel(
                name=render_channel_name(category, member=actor, number=number),
                overwrites=self.safe_overwrites(guild, category, draft, members),
                topic=t('staff.team.ticket.topic', locale=locale, number=number,
                        user=str(actor), user_id=actor.id)[:1024],
                reason=f"Moddy staff ticket opened by {actor} ({actor.id})",
            )
        except discord.Forbidden:
            raise TicketError('modules.tickets.errors.cannot_create_channel')
        except discord.HTTPException as e:
            logger.error(f"[Tickets] Staff ticket creation failed in guild "
                         f"{guild.id}: {e}")
            raise TicketError('modules.tickets.errors.cannot_create_channel')

        ticket = await self.bot.db.create_ticket(
            guild_id=guild.id, channel_id=channel.id, panel_id=STAFF_PANEL_ID,
            category_id=STAFF_CATEGORY_ID, owner_id=actor.id, number=number,
        )
        if not ticket:
            await channel.delete(reason="Moddy tickets: could not register the ticket")
            raise TicketError('modules.tickets.errors.unavailable')

        # The same card every other ticket opens with — the opening message is
        # simply written here instead of by an admin, since no configuration of
        # this server has anything to say about it.
        try:
            message = await channel.send(view=build_ticket_message(
                ticket, category,
                self._staff_open_message(actor, reason, number, locale),
                locale=locale))
            await message.pin(reason="Moddy tickets: control message")
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not post the staff control message "
                           f"in {channel.id}: {e}")

        # The people this ticket is *for*: whoever owns the server, and the
        # Moddy Team role if anybody in the guild already holds it.
        await self.ping(channel, self._staff_ping_content(guild, category))

        logger.info(f"[Tickets] staff ticket #{ticket['number']} opened in guild "
                    f"{guild.id} by {actor.id}")
        return channel

    def _staff_open_message(self, actor: discord.abc.User, reason: Optional[str],
                            number: int, locale: str) -> str:
        """The opening card's text, in the **server's** language.

        Whoever reads it is on the server's side of the conversation, so it
        follows the server language like every other ticket message — not the
        staffer's, and not the staffer's Discord client.
        """
        from utils import emojis

        lines = [
            f"### {emojis.TICKET} " + t('staff.team.ticket.title', locale=locale,
                                        number=number),
            t('staff.team.ticket.intro', locale=locale),
        ]
        if reason:
            lines.append("---")
            lines.append(f"**{t('staff.team.ticket.reason', locale=locale)}**\n{reason}")
        lines.append(f"-# {t('staff.team.ticket.footer', locale=locale, user=actor.mention)}")
        return "\n".join(lines)

    def _staff_ping_content(self, guild: discord.Guild,
                            category: Dict[str, Any]) -> Optional[str]:
        """Ring the server owner and the Moddy Team role, once."""
        parts = []
        if guild.owner:
            parts.append(guild.owner.mention)
        for role_id in staff_role_ids(category, permission=PERM_VIEW):
            role = guild.get_role(role_id)
            if role:
                parts.append(role.mention)
        return " ".join(parts) or None

    def _role_mentions(self, guild: discord.Guild, category: Dict[str, Any],
                       permission: str) -> Optional[str]:
        """Mentions for every role holding ``permission`` in this category."""
        mentions = []
        for role_id in staff_role_ids(category, permission=permission):
            role = guild.get_role(role_id)
            if role:
                mentions.append(role.mention)
        return " ".join(mentions) or None

    # ------------------------------------------------------------------ #
    # Close / reopen
    # ------------------------------------------------------------------ #
    async def close_ticket(self, channel: discord.TextChannel, actor: discord.Member,
                           reason: Optional[str] = None, *,
                           bypass_permission: bool = False,
                           before_delete: Optional[Callable[[], Awaitable[None]]] = None,
                           ) -> Dict[str, Any]:
        """Lock the ticket, archive it if configured, then either delete the
        channel or keep it around behind a Reopen/Delete card.

        Deleting is the **default**: the channel is destroyed at the end of
        this call, once the opener has been notified and the log channel
        (and transcript, if enabled) have been written — those become the
        conversation's permanent record. A guild can opt into the older
        behaviour instead (``SETTING_KEEP_CHANNEL``): the channel survives,
        locked, behind a closing card offering **Reopen** and **Delete the
        channel** (``admin`` only).

        ``bypass_permission`` is for the callers that have already done the
        checking themselves: :meth:`accept_close_request`, where the opener — who
        holds no ``close`` permission — closes their own ticket because the
        staff asked them to, and for the automatic follow-up, which closes as
        Moddy. Nothing else may set it. The opener of a modmail
        needs no permission either: they close it from their DMs, where asking
        the staff first would leave them stuck with their only conversation.

        ``before_delete`` is awaited right before the channel is destroyed (never
        when it is kept). An interaction answered from inside the ticket channel
        lives *in* that channel: once it is deleted, Discord rejects the
        follow-up with ``10008 Unknown Message``. Callers therefore send their
        confirmation through this hook instead of after the call. Whatever it
        raises is logged and never blocks the deletion.
        """
        ticket, panel, category = await self.resolve(channel)
        if ticket['status'] == 'closed':
            raise TicketError('modules.tickets.errors.already_closed')
        if not bypass_permission and not (
                is_modmail(ticket) and actor.id == ticket['owner_id']):
            self.require(actor, category, ticket, PERM_CLOSE)

        await self.bot.db.set_ticket_status(
            channel.id, 'closed', actor_id=actor.id, reason=reason)
        ticket = await self.get_ticket(channel.id) or ticket

        await self.sync_permissions(channel, category, ticket)
        await self.sync_status_prefix(channel, category, ticket)

        self.forget_open_ticket(channel.id)
        detector = getattr(self.bot, 'ticket_closure', None)
        if detector is not None:
            detector.forget(channel.id)

        locale = await self.ticket_locale(channel.guild)
        home = self.home_guild(channel, ticket)
        settings = await self.settings(home.id)
        keep_channel = bool(settings.get(SETTING_KEEP_CHANNEL))

        closing = category.get('close_message')
        rendered = render_text(
            closing, member=actor, guild=home, category=category,
            number=ticket['number'], channel=channel,
        ) if closing else None

        transcript = None
        if keep_channel:
            # The channel survives, so the closing card is where close_message
            # belongs, exactly like it always has — no need to also DM it.
            if settings.get(SETTING_TRANSCRIPTS):
                archiver = getattr(self.bot, 'ticket_transcripts', None)
                if archiver is not None:
                    transcript = await archiver.capture(channel, ticket, category, actor.id)
            from utils.ticket_views import build_closed_message
            try:
                await channel.send(view=build_closed_message(
                    ticket, category, actor, reason, rendered, locale=locale,
                    transcript_key=transcript['key'] if transcript else None))
            except discord.HTTPException as e:
                logger.warning(f"[Tickets] Could not post the closing card in "
                               f"{channel.id}: {e}")
        else:
            # The channel is deleted at the end of this call — a transcript
            # capture is the only step slow enough that leaving it silent for
            # it would read as broken, hence the spinner card.
            if settings.get(SETTING_TRANSCRIPTS):
                from utils.ticket_views import build_archiving_message
                try:
                    await channel.send(view=build_archiving_message(locale=locale))
                except discord.HTTPException as e:
                    logger.warning(f"[Tickets] Could not post the archiving card "
                                   f"in {channel.id}: {e}")
                archiver = getattr(self.bot, 'ticket_transcripts', None)
                if archiver is not None:
                    transcript = await archiver.capture(channel, ticket, category, actor.id)

        # Neither the DM nor the log post may keep the channel from closing:
        # the ticket is already marked closed, so a crash here would strand it.
        try:
            await self._notify_owner_closed(
                channel, ticket, category, actor, reason,
                body=rendered if not keep_channel else None,
                transcript=transcript,
                rating_available=bool(settings.get(SETTING_RATING)))
        except Exception as e:  # noqa: BLE001
            logger.error(f"[Tickets] Closure DM failed for {channel.id}: {e}",
                         exc_info=True)
        try:
            await self.post_ticket_log(home, ticket, category, actor,
                                       reason, transcript=transcript)
        except Exception as e:  # noqa: BLE001
            logger.error(f"[Tickets] Closure log failed for {channel.id}: {e}",
                         exc_info=True)
        logger.info(f"[Tickets] #{ticket['number']} closed by {actor.id}")
        stats = getattr(self.bot, "stats", None)
        if stats is not None:
            stats.incr(
                "ticket.closed", guild_id=home.id,
                # Not the free-text reason — a dimension has to have bounded
                # cardinality (see stats/registry.py).
                dims={"reason": "with_reason" if reason else "none"},
            )

        if not keep_channel:
            if before_delete is not None:
                try:
                    await before_delete()
                except Exception as e:  # noqa: BLE001 - never block the deletion
                    logger.warning(f"[Tickets] before_delete hook failed for "
                                   f"{channel.id}: {e}")
            deleted = True
            try:
                await channel.delete(
                    reason=f"Moddy ticket #{ticket['number']} closed by {actor} ({actor.id})")
            except discord.NotFound:
                pass  # already gone
            except (discord.Forbidden, discord.HTTPException) as e:
                deleted = False
                logger.warning(f"[Tickets] Could not delete closed ticket channel "
                               f"{channel.id}: {e}")
            if deleted:
                await self.bot.db.delete_ticket(channel.id)
            # Otherwise the row stays (status 'closed'): the channel is still
            # there, and removing the row would orphan it. `forget_channel`
            # drops it when somebody deletes the channel by hand.
        return ticket

    async def _notify_owner_closed(self, channel, ticket, category, actor, reason,
                                   *, body: Optional[str] = None,
                                   transcript: Optional[Dict[str, Any]] = None,
                                   rating_available: bool = False):
        """DM the opener that their ticket is closed — best effort, never fatal.

        The card carries the transcript link when there is an archive, and the
        "rate it" button when the server collects ratings and none was left on
        the way out. That button is the catch-all of the three rating entry
        points: whatever happened in the channel, the opener always has a way
        back to it from here. ``body`` is the category's own ``close_message``
        (rendered) — the channel it used to be posted in is gone by the time
        this runs, so the DM is the only place left carrying it.
        """
        from utils.ticket_views import build_close_dm

        home = self.home_guild(channel, ticket)
        locale = await self.ticket_locale(home)
        rating = None
        if transcript and self.bot.db:
            try:
                rating = await self.bot.db.get_ticket_rating(transcript['id'])
            except Exception as e:  # noqa: BLE001 - a DM is never worth failing
                logger.warning(f"[Tickets] Could not read the rating of "
                               f"transcript {transcript['id']}: {e}")
        await self._dm_owner(
            channel, ticket,
            build_close_dm(home, ticket, category, actor, reason,
                           locale=locale, body=body,
                           transcript_key=transcript['key'] if transcript else None,
                           rating=rating, rating_available=rating_available),
            kind="close", category=category, locale=locale)
        await self._tell_dm_participants(channel, ticket, category, 'participant_closed')

    async def _dm_owner(self, channel: discord.TextChannel,
                        ticket: Dict[str, Any], view, *,
                        kind: str = "close", category: Optional[Dict[str, Any]] = None,
                        locale: str = "en-US", to: Optional[int] = None,
                        **values: str) -> bool:
        """Send one card to the ticket's opener, or to ``to``, somebody else who
        follows it by DM. Closed DMs are not an error.

        ``kind`` names the wording (``modules.tickets.<kind>.dm_*``), ``values``
        its extra placeholders. Returns whether the card arrived.

        Routed through the notification system like every other DM: the card is
        Moddy's own wording about a ticket on that server, so it carries the
        service + server attribution and a greyed-out report flag.
        """
        user_id = to or ticket['owner_id']
        home = self.home_guild(channel, ticket)
        owner = home.get_member(user_id)
        if owner is None and is_modmail(ticket):
            # A modmail lives in the DM: it goes on without the member being
            # cached here, or even on the server any more.
            try:
                owner = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            except discord.HTTPException:
                return False
        if not owner or owner.bot:
            return False
        from notifications.models import NotificationContent, NotificationSource
        from utils.emojis import TICKET
        try:
            result = await self.bot.notifications.send_dm(
                owner,
                content=NotificationContent(
                    title=t(f"modules.tickets.{kind}.dm_title", locale=locale),
                    body=t(f"modules.tickets.{kind}.dm_description", locale=locale,
                           server="{server}", number="{number}", category="{category}",
                           **{key: "{" + key + "}" for key in values}),
                    icon=TICKET,
                    template_id=f"tickets.dm.{kind}",
                ),
                variables={
                    "server": home.name,
                    "number": str(ticket.get("number", "—")),
                    "category": (category or {}).get("name", "—"),
                    **values,
                },
                source=NotificationSource.service_guild("tickets", home.id),
                view=view,
                locale=locale,
            )
        except (discord.Forbidden, discord.HTTPException):
            return False  # closed DMs are the norm, not an error
        return bool(getattr(result, 'delivered', True))

    async def _tell_dm_participants(self, channel: discord.TextChannel,
                                    ticket: Dict[str, Any], category: Dict[str, Any],
                                    event: str, *, to: Optional[Iterable[int]] = None,
                                    **who: discord.abc.User) -> List[int]:
        """Send one of the conversation's cards to the people who follow a modmail
        by DM (by default the ones who were added). Returns who got it."""
        from utils.modmail_views import build_conversation_notice

        reached = []
        for user_id in (ticket.get('dm_participants') or []) if to is None else to:
            try:
                home = self.home_guild(channel, ticket)
                locale = await self.ticket_locale(home)
                names = {key: getattr(user, 'display_name', None) or user.name
                         for key, user in who.items()}
                if await self._dm_owner(
                        channel, ticket,
                        await build_conversation_notice(
                            self.bot, event, home, ticket, locale, **who),
                        kind=f"modmail.{event}", category=category, locale=locale,
                        to=user_id, **names):
                    reached.append(user_id)
            except Exception as e:  # noqa: BLE001 - one closed DM costs that DM only
                logger.error(f"[Tickets] Modmail notice {event} failed for {user_id} in "
                             f"{channel.id}: {e}", exc_info=True)
        return reached

    async def _tell_modmail_member(self, channel: discord.TextChannel,
                                   ticket: Dict[str, Any], category: Dict[str, Any],
                                   event: str, actor: discord.abc.User) -> bool:
        """DM a modmail's member what a ticket's opener would read in the channel.

        ``event`` is ``claim``, ``escalate``, ``move`` or ``nudge``. Best
        effort: returns whether it arrived.
        """
        if not is_modmail(ticket):
            return False
        from utils.modmail_views import build_member_notice
        try:
            home = self.home_guild(channel, ticket)
            locale = await self.ticket_locale(home)
            staff = getattr(actor, 'display_name', None) or actor.name
            return await self._dm_owner(
                channel, ticket,
                await build_member_notice(self.bot, event, home, ticket,
                                          category, actor, locale),
                kind=f"modmail.{event}", category=category, locale=locale, staff=staff)
        except Exception as e:  # noqa: BLE001
            logger.error(f"[Tickets] Modmail notice {event} failed for "
                         f"{channel.id}: {e}", exc_info=True)
            return False

    async def reopen_ticket(self, channel: discord.TextChannel,
                            actor: discord.Member) -> Dict[str, Any]:
        """Reopen a ticket closed with ``SETTING_KEEP_CHANNEL`` on.

        Only reachable from the closing card's Reopen button — a ticket
        closed with the setting off has no channel left to reopen.
        """
        from utils.ticket_views import build_reopen_dm

        ticket, panel, category = await self.resolve(channel)
        if ticket['status'] != 'closed':
            raise TicketError('modules.tickets.errors.not_closed')
        self.require(actor, category, ticket, PERM_CLOSE)
        if is_modmail(ticket):
            # The staff learn that there is another conversation, not with whom.
            if any(other['owner_id'] == ticket['owner_id'] for other in
                   await self.bot.modmail.open_modmails(ticket['owner_id'])):
                raise TicketError('modules.tickets.modmail.errors.already_open_member')

        await self.bot.db.set_ticket_status(channel.id, 'open')
        ticket = await self.get_ticket(channel.id) or ticket
        await self.sync_permissions(channel, category, ticket)
        await self.sync_status_prefix(channel, category, ticket)
        # A reopened ticket is a fresh conversation as far as the detector is
        # concerned: it gets its suggestion budget back.
        self.remember_open_ticket(channel.id)
        detector = getattr(self.bot, 'ticket_closure', None)
        if detector is not None:
            detector.forget(channel.id)

        # The closure was announced in a DM, so its cancellation has to be too:
        # a member told their ticket was over has no reason to look at a
        # channel that had disappeared from their list.
        home = self.home_guild(channel, ticket)
        locale = await self.ticket_locale(home)
        await self._dm_owner(
            channel, ticket,
            build_reopen_dm(home, ticket, category, actor,
                            None if is_modmail(ticket) else channel,
                            locale=locale),
            kind="reopen", category=category, locale=locale)
        await self._tell_dm_participants(channel, ticket, category, 'participant_reopened')

        logger.info(f"[Tickets] #{ticket['number']} reopened by {actor.id}")
        return ticket

    async def delete_ticket(self, channel: discord.TextChannel,
                            actor: discord.Member) -> None:
        """Delete a closed ticket's channel for good. Requires ``admin``.

        Only reachable from the closing card, so only relevant when
        ``SETTING_KEEP_CHANNEL`` is on — the default path deletes the channel
        itself as part of :meth:`close_ticket`.
        """
        ticket, panel, category = await self.resolve(channel)
        self.require(actor, category, ticket, PERM_ADMIN)
        try:
            await channel.delete(reason=f"Moddy ticket deleted by {actor} ({actor.id})")
        except discord.NotFound:
            pass  # already gone: the row below is all that is left to remove
        except discord.HTTPException as e:
            # Not a bug of ours: the member is told, the ticket stays as it was.
            logger.warning("[Tickets] Could not delete channel %s: %s", channel.id, e)
            raise TicketError('modules.tickets.errors.cannot_edit_channel')
        await self.bot.db.delete_ticket(channel.id)

    # ------------------------------------------------------------------ #
    # Close request — it points both ways
    # ------------------------------------------------------------------ #
    async def request_close(self, channel: discord.TextChannel, actor: discord.Member,
                            reason: Optional[str] = None
                            ) -> Tuple[Dict[str, Any], bool]:
        """Propose the closure to the *other* side of the ticket.

        One action, two directions, decided by who runs it:

        - a **member** (anyone who can see the ticket but not close it) asks the
          staff to close — the staff is rung and answers on the card;
        - a **staffer** (``close``) offers the closure to the opener instead of
          ending the conversation under their nose — the opener is rung and
          answers.

        Either way nobody is forced: the other side closes the ticket or keeps
        it open. Returns ``(ticket, to_staff)``, ``to_staff`` telling the caller
        which of the two just happened so it can word its reply.
        """
        from utils.ticket_views import build_close_request_message

        ticket, panel, category = await self.resolve(channel)
        if ticket['status'] == 'closed':
            raise TicketError('modules.tickets.errors.already_closed')

        granted = member_permissions(actor, category, ticket)
        if PERM_VIEW not in granted:
            raise TicketError('modules.tickets.errors.missing_permission')
        if ticket.get('close_requested_by'):
            raise TicketError('modules.tickets.errors.close_already_requested')

        # Whoever cannot close is asking; whoever can is offering.
        to_staff = PERM_CLOSE not in granted

        await self.bot.db.set_close_request(channel.id, actor.id, reason,
                                            to_staff=to_staff)
        ticket = await self.get_ticket(channel.id) or ticket

        locale = await self.ticket_locale(channel.guild)
        try:
            await channel.send(view=build_close_request_message(
                ticket, actor, reason, locale=locale, to_staff=to_staff))
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not post the close request in "
                           f"{channel.id}: {e}")

        # The side that has to answer is the side that gets rung.
        if to_staff:
            await self.ping(channel,
                            self._role_mentions(channel.guild, category, PERM_CLOSE))
        elif is_modmail(ticket):
            from utils.modmail_views import build_close_offer
            home = self.home_guild(channel, ticket)
            locale = await self.ticket_locale(home)
            await self._dm_owner(
                channel, ticket,
                await build_close_offer(self.bot, home, ticket, category,
                                        actor, reason, locale),
                kind="modmail.close_offer", category=category, locale=locale,
                staff=getattr(actor, 'display_name', None) or actor.name)
        else:
            await self.ping(channel, self._owner_mention(channel, ticket))
        return ticket, to_staff

    def _owner_mention(self, channel: discord.TextChannel,
                       ticket: Dict[str, Any]) -> Optional[str]:
        """The opener's mention, when they are still on the server."""
        owner = channel.guild.get_member(ticket['owner_id'])
        return owner.mention if owner and not owner.bot else None

    def _may_answer_close_request(self, actor: discord.Member,
                                  ticket: Dict[str, Any], granted: set) -> bool:
        """Whether ``actor`` is the side a pending request is waiting on.

        A request made *to the staff* is answered by the staff; one made *to the
        opener* is answered by the opener — and by the staff too, who could have
        closed the ticket outright and may just as well conclude their own offer.
        """
        if PERM_CLOSE in granted:
            return True
        return (not ticket.get('close_request_to_staff')
                and actor.id == ticket['owner_id'])

    async def accept_close_request(self, channel: discord.TextChannel,
                                   actor: discord.Member, *,
                                   before_delete: Optional[Callable[[], Awaitable[None]]] = None,
                                   ) -> Dict[str, Any]:
        """Accept a pending request: close the ticket, whichever side asked.

        The opener holds no ``close`` permission — that is the whole point of
        being asked — so the check is *this* method's, and the reason given for
        asking becomes the closing reason.
        """
        ticket, panel, category = await self.resolve(channel)
        if ticket['status'] == 'closed':
            raise TicketError('modules.tickets.errors.already_closed')
        if not ticket.get('close_requested_by'):
            raise TicketError('modules.tickets.errors.no_close_request')

        granted = member_permissions(actor, category, ticket)
        if not self._may_answer_close_request(actor, ticket, granted):
            raise TicketError('modules.tickets.errors.missing_permission')

        return await self.close_ticket(
            channel, actor, ticket.get('close_request_reason'),
            bypass_permission=True, before_delete=before_delete)

    async def cancel_close_request(self, channel: discord.TextChannel,
                                   actor: discord.Member) -> Dict[str, Any]:
        """Turn a pending request down, or withdraw the one you made."""
        ticket, panel, category = await self.resolve(channel)
        if not ticket.get('close_requested_by'):
            raise TicketError('modules.tickets.errors.no_close_request')

        granted = member_permissions(actor, category, ticket)
        if (not self._may_answer_close_request(actor, ticket, granted)
                and actor.id != ticket['close_requested_by']):
            raise TicketError('modules.tickets.errors.missing_permission')

        await self.bot.db.set_close_request(channel.id, None, None)
        return await self.get_ticket(channel.id) or ticket

    # ------------------------------------------------------------------ #
    # Claim
    # ------------------------------------------------------------------ #
    def claim_permission(self, ticket: Dict[str, Any]) -> str:
        """Which permission taking this ticket needs right now.

        An escalated ticket belongs to the responsibles: letting a plain agent
        claim it back would undo the escalation through the side door.
        """
        return PERM_ADMIN if ticket.get('escalated') else PERM_CLAIM

    async def claim_ticket(self, channel: discord.TextChannel,
                           actor: discord.Member) -> Dict[str, Any]:
        """Take the ticket in charge."""
        ticket, panel, category = await self.resolve(channel)
        if not category.get('claim_enabled', True):
            raise TicketError('modules.tickets.errors.claim_disabled')
        if ticket['status'] == 'closed':
            raise TicketError('modules.tickets.errors.already_closed')
        self.require(actor, category, ticket, self.claim_permission(ticket))

        holder = ticket.get('claimed_by')
        if holder == actor.id:
            raise TicketError('modules.tickets.errors.already_claimed_by_you')
        if holder:
            raise TicketError('modules.tickets.errors.already_claimed',
                              user=f"<@{holder}>")

        await self.bot.db.set_ticket_claim(channel.id, actor.id)
        await self._stop_follow_up(channel.id)
        ticket = await self.get_ticket(channel.id) or ticket
        await self.sync_permissions(channel, category, ticket)
        follow_up = getattr(self.bot, 'ticket_follow_up', None)
        if follow_up is None or not starts_on_claim(category):
            await self.sync_status_prefix(channel, category, ticket)
            follow_up = None
        await self._announce_claim(channel, category, actor, claimed=True)
        if follow_up is not None:
            # Reads the conversation first, then sets the dot: one rename, not two.
            spawn(follow_up.claimed(channel), name=f"ticket-claimed-{channel.id}")
        await self._tell_modmail_member(channel, ticket, category, 'claim', actor)
        logger.info(f"[Tickets] #{ticket['number']} claimed by {actor.id}")
        return ticket

    async def _stop_follow_up(self, channel_id: int) -> None:
        """Somebody of the staff has the ticket in hand: Moddy stops nudging."""
        follow_up = getattr(self.bot, 'ticket_follow_up', None)
        if follow_up is not None:
            await follow_up.stop(channel_id)

    async def _announce_claim(self, channel: discord.TextChannel,
                              category: Dict[str, Any], actor: discord.Member, *,
                              claimed: bool) -> None:
        """Say in the channel who took the ticket, or that it is free again.

        A claim changes who may answer, so it belongs where the conversation
        is: the coloured dot in the channel name tells the staff, this tells
        the member who they are now talking to.
        """
        from utils.ticket_views import build_claim_notice

        try:
            await channel.send(view=build_claim_notice(
                actor, claimed=claimed,
                locale=await self.ticket_locale(channel.guild)))
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not post the claim notice in "
                           f"{channel.id}: {e}")

    async def unclaim_ticket(self, channel: discord.TextChannel,
                             actor: discord.Member) -> Dict[str, Any]:
        """Release the ticket — yours, or somebody else's with the permission."""
        ticket, panel, category = await self.resolve(channel)
        if not category.get('claim_enabled', True):
            raise TicketError('modules.tickets.errors.claim_disabled')

        holder = ticket.get('claimed_by')
        if not holder:
            raise TicketError('modules.tickets.errors.not_claimed')

        granted = member_permissions(actor, category, ticket)
        if holder != actor.id and PERM_UNCLAIM_OTHERS not in granted:
            # Releasing somebody else's ticket is its own permission: an agent
            # must not be able to take a case off a colleague, a responsible
            # must be able to.
            raise TicketError('modules.tickets.errors.claimed_by_someone_else',
                              user=f"<@{holder}>")
        if holder == actor.id and self.claim_permission(ticket) not in granted:
            raise TicketError('modules.tickets.errors.missing_permission')

        await self.bot.db.set_ticket_claim(channel.id, None)
        if starts_on_claim(category):
            await self._stop_follow_up(channel.id)  # nobody is waiting any more
        ticket = await self.get_ticket(channel.id) or ticket
        await self.sync_permissions(channel, category, ticket)
        await self.sync_status_prefix(channel, category, ticket)
        await self._announce_claim(channel, category, actor, claimed=False)
        logger.info(f"[Tickets] #{ticket['number']} released by {actor.id}")
        return ticket

    async def toggle_claim(self, channel: discord.TextChannel,
                           actor: discord.Member) -> Tuple[Dict[str, Any], bool]:
        """What the **Claim** button does. Returns ``(ticket, claimed_now)``.

        One button, three outcomes, decided by who is clicking:

        - nobody holds it → the clicker takes it;
        - the clicker holds it → they release it, so pressing twice undoes a
          mis-click without hunting for a second button;
        - somebody else holds it → released only by whoever may release
          another's ticket (a responsible, typically), refused otherwise.
        """
        ticket = await self.get_ticket(channel.id)
        if not ticket:
            raise TicketError('modules.tickets.errors.not_a_ticket')
        if ticket.get('claimed_by'):
            await self.unclaim_ticket(channel, actor)
            return await self.get_ticket(channel.id) or ticket, False
        return await self.claim_ticket(channel, actor), True

    # ------------------------------------------------------------------ #
    # Escalate
    # ------------------------------------------------------------------ #
    async def escalate(self, channel: discord.TextChannel, actor: discord.Member,
                       *, reason: Optional[str] = None,
                       keep_participants: bool = True,
                       mute_participants: bool = False) -> Dict[str, Any]:
        """Restrict the ticket to the responsibles, its opener and (optionally)
        the people added by hand.

        Everyone else — every staff role that is not ``admin`` — loses access.
        The people who are kept can be kept **read-only**
        (``mute_participants``): an escalation often needs them to follow along
        without adding to a conversation that is now between responsibles.

        Escalating also releases the claim, and parks it: whoever had the
        ticket gets it back when the escalation is cancelled.
        """
        from utils.ticket_views import build_escalation_notice

        ticket, panel, category = await self.resolve(channel)
        if ticket['status'] == 'closed':
            raise TicketError('modules.tickets.errors.already_closed')
        if ticket.get('escalated'):
            raise TicketError('modules.tickets.errors.already_escalated')
        self.require(actor, category, ticket, PERM_ADMIN)

        if not staff_role_ids(category, permission=PERM_ADMIN):
            # Escalating with nobody to escalate *to* would lock the ticket
            # down to its opener and the server admins alone.
            raise TicketError('modules.tickets.errors.no_responsible_role')

        dropped = []
        if not keep_participants:
            dropped = list(ticket.get('dm_participants') or [])
            await self.bot.db.set_participants(channel.id, users=[], roles=[], dm=[], info={})
        await self.bot.db.set_escalated(
            channel.id, True,
            mute_participants=bool(keep_participants and mute_participants))
        await self._stop_follow_up(channel.id)
        ticket = await self.get_ticket(channel.id) or ticket

        await self.sync_permissions(channel, category, ticket)
        await self.sync_status_prefix(channel, category, ticket)

        locale = await self.ticket_locale(channel.guild)
        try:
            await channel.send(
                view=build_escalation_notice(ticket, actor, reason, locale=locale))
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not post the escalation notice in "
                           f"{channel.id}: {e}")
        await self.ping(channel,
                        self._role_mentions(channel.guild, category, PERM_ADMIN))
        await self._tell_modmail_member(channel, ticket, category, 'escalate', actor)
        await self._tell_dm_participants(channel, ticket, category, 'removed', to=dropped)

        logger.info(f"[Tickets] #{ticket['number']} escalated by {actor.id}")
        return ticket

    async def deescalate(self, channel: discord.TextChannel,
                         actor: discord.Member) -> Dict[str, Any]:
        """Undo an escalation — access, speech and the previous claim all return."""
        ticket, panel, category = await self.resolve(channel)
        if not ticket.get('escalated'):
            raise TicketError('modules.tickets.errors.not_escalated')
        self.require(actor, category, ticket, PERM_ADMIN)

        await self.bot.db.set_escalated(channel.id, False)
        ticket = await self.get_ticket(channel.id) or ticket
        await self.sync_permissions(channel, category, ticket)
        await self.sync_status_prefix(channel, category, ticket)
        return ticket

    # ------------------------------------------------------------------ #
    # Nudge
    # ------------------------------------------------------------------ #
    async def nudge_owner(self, channel: discord.TextChannel,
                          actor: discord.Member) -> Dict[str, Any]:
        """Ping the opener of a ticket that is waiting for their answer.

        For the staff of the category: the opener and the people added by hand
        hold no role there. In the channel for a ticket, by DM for a modmail,
        whose member never sees the channel. Once per ``NUDGE_COOLDOWN``.
        """
        from utils.ticket_views import build_nudge

        ticket, panel, category = await self.resolve(channel)
        if ticket['status'] == 'closed':
            raise TicketError('modules.tickets.errors.already_closed')
        # Without the ticket: being in it is not being staff.
        self.require(actor, category, None, PERM_VIEW)

        now = time.time()
        self._nudged = {cid: at for cid, at in self._nudged.items()
                        if now - at < NUDGE_COOLDOWN}
        last = self._nudged.get(channel.id)
        if last is not None:
            raise TicketError('modules.tickets.errors.nudged_recently',
                              when=f"<t:{int(last + NUDGE_COOLDOWN)}:R>")
        # Taken before the first request, so two clicks at once ring once.
        self._nudged[channel.id] = now
        try:
            if is_modmail(ticket):
                if not await self._tell_modmail_member(channel, ticket, category,
                                                       'nudge', actor):
                    raise TicketError('modules.tickets.modmail.problems.dm_closed')
            else:
                owner = await get_or_fetch_member(channel.guild, ticket['owner_id'])
                if owner is None:
                    raise TicketError('modules.tickets.errors.owner_gone')
                await channel.send(
                    view=build_nudge(owner, actor,
                                     await self.ticket_locale(channel.guild)),
                    allowed_mentions=discord.AllowedMentions(
                        everyone=False, roles=False, users=[owner], replied_user=False))
        except BaseException:
            self._nudged.pop(channel.id, None)
            raise
        follow_up = getattr(self.bot, 'ticket_follow_up', None)
        if follow_up is not None:
            await follow_up.postpone(channel.id)
        logger.info(f"[Tickets] #{ticket['number']}: opener nudged by {actor.id}")
        return ticket

    # ------------------------------------------------------------------ #
    # Move
    # ------------------------------------------------------------------ #
    async def move_ticket(self, channel: discord.TextChannel, actor: discord.Member,
                          panel_id: str, category_id: str) -> Dict[str, Any]:
        """Move the ticket to another category (any panel of the guild).

        The destination's permissions replace the current ones — that is the
        point of moving. The staff of the old category leave with it, the people
        added by hand stay, and a claim is released when its holder is not staff
        of the new category. The actor needs ``move`` **here**; a category they
        could not work in is still a valid destination, exactly like handing a
        ticket over to another team. The pinned message becomes the one of the
        new category, and the move is announced in the channel.
        """
        ticket, panel, category = await self.resolve(channel)
        self.require(actor, category, ticket, PERM_MOVE)

        module = await self.get_module(ticket['guild_id'])
        target_panel, target = locate_category(
            module_config(module), panel_id, category_id)
        if not target or (panel_id == MODMAIL_PANEL_ID and not is_modmail(ticket)):
            # A modmail may go to any team. The other way round makes no sense:
            # the member of a panel ticket is in the channel, not in a DM.
            raise TicketError('modules.tickets.errors.unknown_category')
        if ticket.get('channel_guild_id') and panel_id != MODMAIL_PANEL_ID:
            # Its Discord category and roles are on the members' server.
            raise TicketError('modules.tickets.errors.unknown_category')
        if target['id'] == category['id']:
            raise TicketError('modules.tickets.errors.same_category')

        parent = channel.guild.get_channel(target.get('discord_category_id')) \
            if target.get('discord_category_id') else None
        if not isinstance(parent, discord.CategoryChannel):
            raise TicketError('modules.tickets.errors.destination_missing')

        # Discord (Modify Channel, moving to another parent): MANAGE_CHANNELS on
        # the channel AND on the destination. The destination half is read by
        # `safe_overwrites` below; the channel half is the bot's own overwrite.
        me = channel.guild.me
        if me is not None and not me.guild_permissions.administrator \
                and not channel.permissions_for(me).manage_channels:
            raise TicketError('modules.tickets.errors.cannot_move_channel',
                              category=category_label(parent))

        previous = (ticket.get('panel_id'), ticket.get('category_id'))
        await self.bot.db.set_ticket_category(channel.id, target_panel['id'], target['id'])
        ticket = await self.get_ticket(channel.id) or ticket

        async def _rollback() -> None:
            # The row must keep telling where the channel really is.
            if previous[0] and previous[1]:
                try:
                    await self.bot.db.set_ticket_category(channel.id, *previous)
                except Exception as e:  # noqa: BLE001
                    logger.error(f"[Tickets] Could not roll back the category of "
                                 f"{channel.id}: {e}")

        released = False
        try:
            members = await self.resolve_ticket_members(channel.guild, ticket)
            holder = members.get(ticket.get('claimed_by'))
            if ticket.get('claimed_by') and (
                    holder is None
                    or self.claim_permission(ticket) not in member_permissions(holder, target)):
                released = True
                ticket = {**ticket, 'claimed_by': None, 'claimed_at': None}
            overwrites = self.safe_overwrites(channel.guild, target, ticket, members, parent)
            # Overwrites sent with a move are checked like a create: against
            # what the bot holds in the guild.
            await channel.edit(
                category=parent,
                # The destination decides whether the ticket carries a status
                # dot at all, so the name is rebuilt here rather than left
                # showing the previous category's convention.
                name=apply_status_prefix(channel.name,
                                         ticket_status_dot(target, ticket)),
                overwrites=overwrites,
                reason=f"Moddy ticket moved by {actor} ({actor.id})",
            )
        except TicketError:
            await _rollback()
            raise
        except discord.Forbidden as e:
            await _rollback()
            logger.warning(f"[Tickets] Move of {channel.id} refused: {e.code} {e.text}")
            raise TicketError('modules.tickets.errors.cannot_move_channel',
                              category=category_label(parent))
        except discord.HTTPException as e:
            await _rollback()
            logger.error(f"[Tickets] Could not move channel {channel.id}: {e}")
            raise TicketError('modules.tickets.errors.cannot_edit_channel')

        if released:
            await self.bot.db.set_ticket_claim(channel.id, None)
        await self.refresh_control_message(channel, ticket, target)
        await self._announce_move(channel, target, actor, released=released)
        await self._tell_modmail_member(channel, ticket, target, 'move', actor)
        logger.info(f"[Tickets] #{ticket['number']} moved to {target['id']} "
                    f"by {actor.id}")
        return ticket

    async def _announce_move(self, channel: discord.TextChannel,
                             category: Dict[str, Any], actor: discord.Member, *,
                             released: bool) -> None:
        """Say in the channel where the ticket went: whoever reads it changed."""
        from utils.ticket_views import build_move_notice

        try:
            await channel.send(view=build_move_notice(
                actor, category,
                released=released and category.get('claim_enabled', True),
                locale=await self.ticket_locale(channel.guild)))
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not post the move notice in "
                           f"{channel.id}: {e}")

    # ------------------------------------------------------------------ #
    # Rename
    # ------------------------------------------------------------------ #
    async def rename_ticket(self, channel: discord.TextChannel, actor: discord.Member,
                            name: str) -> str:
        ticket, panel, category = await self.resolve(channel)
        self.require(actor, category, ticket, PERM_RENAME)

        cleaned = render_channel_name(
            {'name_format': name, 'name': category['name']},
            member=actor, number=ticket['number'])
        if not cleaned:
            raise TicketError('modules.tickets.errors.invalid_name')
        # A rename must not drop the status dot: it is state, not decoration,
        # and the staffer typing a new name is not asking to hide it.
        cleaned = apply_status_prefix(cleaned, ticket_status_dot(category, ticket))

        try:
            await channel.edit(name=cleaned,
                               reason=f"Moddy ticket renamed by {actor} ({actor.id})")
        except discord.Forbidden:
            raise TicketError('modules.tickets.errors.cannot_edit_channel')
        except discord.HTTPException as e:
            logger.error(f"[Tickets] Could not rename channel {channel.id}: {e}")
            raise TicketError('modules.tickets.errors.cannot_edit_channel')
        return cleaned

    # ------------------------------------------------------------------ #
    # Participants
    # ------------------------------------------------------------------ #
    @staticmethod
    def check_add(target: Union[discord.Member, discord.Role], category: Dict[str, Any],
                  ticket: Dict[str, Any], via: str = VIA_CHANNEL) -> Optional["TicketError"]:
        """Why ``target`` cannot be added, or ``None``.

        Somebody who is already there is an error, and it says why they are:
        an access given by the category is not the one a manual add gives.
        """
        present = presence_of(target, category, ticket)
        if present:
            why, role_id = present
            if isinstance(target, discord.Role) and why == PRESENCE_CATEGORY:
                why = 'category_role'
            return TicketError(f'modules.tickets.participants.already.{why}',
                               who=target.mention, role=f"<@&{role_id}>")
        if via != VIA_DM and is_elsewhere(target, ticket):
            return TicketError('modules.tickets.participants.elsewhere', who=target.mention)
        if via == VIA_DM:
            if not is_modmail(ticket):
                return TicketError('modules.tickets.participants.dm.only_modmail')
            if isinstance(target, discord.Role):
                return TicketError('modules.tickets.participants.dm.role', who=target.mention)
            if target.bot:
                return TicketError('modules.tickets.participants.dm.bot', who=target.mention)
            if not isinstance(target, discord.Member):
                return TicketError('modules.tickets.participants.dm.left', who=target.mention)
            if len(ticket.get('dm_participants') or []) >= MAX_DM_PARTICIPANTS:
                return TicketError('modules.tickets.participants.dm.full',
                                   max=MAX_DM_PARTICIPANTS)
        return None

    @staticmethod
    def check_remove(target: Union[discord.abc.User, discord.Role], category: Dict[str, Any],
                     ticket: Dict[str, Any]) -> Optional["TicketError"]:
        """Why ``target`` cannot be removed, or ``None``: only what was added by
        hand can be taken back by hand."""
        why, role_id = presence_of(target, category, ticket) or ('absent', None)
        if why in (PRESENCE_MANUAL, PRESENCE_DM):
            return None
        if isinstance(target, discord.Role) and why == PRESENCE_CATEGORY:
            why = 'category_role'
        return TicketError(f'modules.tickets.participants.cannot_remove.{why}',
                           who=target.mention, role=f"<@&{role_id}>")

    async def find_member(self, channel: discord.abc.GuildChannel, ticket: Dict[str, Any],
                          text: str) -> Optional[discord.abc.User]:
        """Who ``text`` (an id, a mention or an exact username) names, on the
        members' server of a modmail. Somebody who is on both servers is
        returned as a member of the channel's: that is where their access is."""
        home = self.home_guild(channel, ticket)
        text = text.strip().lstrip('@')
        digits = re.fullmatch(r'<?@?!?(\d{15,20})>?', text)
        if digits:
            found = await get_or_fetch_member(home, int(digits[1]))
            if found is None and int(digits[1]) in (ticket.get('dm_participants') or []):
                # Gone from the server, but still in the conversation.
                try:
                    found = await self.bot.fetch_user(int(digits[1]))
                except discord.HTTPException:
                    return None
        else:
            try:
                near = await home.query_members(query=text[:32], limit=20, cache=False)
            except (asyncio.TimeoutError, discord.ClientException, discord.HTTPException) as e:
                logger.warning(f"[Tickets] Member search failed in {home.id}: {e}")
                return None
            found = next((m for m in near if m.name.lower() == text.lower()), None)
        if found is None:
            return None
        return await get_or_fetch_member(channel.guild, found.id) or found

    async def update_participants(
            self, channel: discord.TextChannel, actor: discord.Member, *,
            add: Iterable[Union[discord.Member, discord.Role]] = (),
            remove: Iterable[Union[discord.abc.User, discord.Role]] = (),
            via: str = VIA_CHANNEL) -> "ParticipantChange":
        """Add and remove people by hand, remembering who did it and when.

        ``via`` is where the added ones come in: the channel, or, in a modmail,
        the conversation itself from their DMs. Each target is judged on its
        own: the refused ones are in the result, the others go through.
        """
        lock = self._participant_locks.get(channel.id)
        if lock is None:
            lock = self._participant_locks[channel.id] = asyncio.Lock()
        async with lock:  # the lists are read, then written back whole
            return await self._update_participants(channel, actor, add, remove, via)

    async def _update_participants(self, channel, actor, add, remove, via
                                   ) -> "ParticipantChange":
        ticket, _panel, category = await self.resolve(channel)
        self.require(actor, category, ticket, PERM_PARTICIPANTS)
        if ticket['status'] == 'closed':
            raise TicketError('modules.tickets.errors.already_closed')
        before = ticket
        change = ParticipantChange(ticket=ticket, category=category, via=via)
        lists = {key: list(ticket.get(key) or []) for key in
                 ('participants', 'participant_roles', 'dm_participants')}
        info = dict(ticket.get('participant_info') or {})

        for target in add:
            problem = self.check_add(target, category, {**ticket, **lists}, via)
            if problem is None and via == VIA_DM:
                # The invitation is what makes it real: somebody Moddy cannot
                # write to would be listed in a conversation they never see.
                owner = (self.bot.get_user(ticket['owner_id'])
                         or await self.bot.fetch_user(ticket['owner_id']))
                if not await self._tell_dm_participants(
                        channel, ticket, category, 'invited', to=[target.id],
                        staff=actor, who=owner):
                    problem = TicketError('modules.tickets.participants.dm.closed',
                                          who=target.mention)
            if problem is not None:
                change.refused.append(problem)
                continue
            key = ('dm_participants' if via == VIA_DM else 'participant_roles'
                   if isinstance(target, discord.Role) else 'participants')
            lists[key].append(target.id)
            info[str(target.id)] = {'by': actor.id, 'at': int(time.time())}
            change.added.append(target)
        for target in remove:
            problem = self.check_remove(target, category, {**ticket, **lists})
            if problem is not None:
                change.refused.append(problem)
                continue
            for ids in lists.values():
                if target.id in ids:
                    ids.remove(target.id)
            info.pop(str(target.id), None)
            change.removed.append(target)
        if not (change.added or change.removed):
            return change

        async def store(values: Dict[str, list], who: Dict[str, Any]) -> None:
            await self.bot.db.set_participants(
                channel.id, users=values['participants'], roles=values['participant_roles'],
                dm=values['dm_participants'], info=who)

        await store(lists, info)
        ticket = change.ticket = {**ticket, **lists, 'participant_info': info}
        if any(lists[key] != (before.get(key) or []) for key in
               ('participants', 'participant_roles')) \
                and not await self.sync_permissions(channel, category, ticket):
            # Never confirm an access Discord did not give.
            await store({key: list(before.get(key) or []) for key in lists},
                        before.get('participant_info') or {})
            raise TicketError('modules.tickets.errors.cannot_edit_channel')

        followed = before.get('dm_participants') or []
        for target in change.added if via == VIA_DM else ():
            await self._tell_dm_participants(
                channel, ticket, category, 'joined', staff=actor, who=target,
                to=[uid for uid in dm_members(ticket) if uid != target.id])
        for target in change.removed:
            if target.id in followed:
                await self._tell_dm_participants(channel, ticket, category, 'removed',
                                                 to=[target.id])
                await self._tell_dm_participants(channel, ticket, category, 'left',
                                                 to=dm_members(ticket), who=target)
        return change

    async def add_participant(self, channel: discord.TextChannel, actor: discord.Member,
                              target: Union[discord.Member, discord.Role],
                              via: str = VIA_CHANNEL) -> "ParticipantChange":
        """One person or role; a refusal is raised."""
        change = await self.update_participants(channel, actor, add=[target], via=via)
        if change.refused:
            raise change.refused[0]
        return change

    async def remove_participant(self, channel: discord.TextChannel, actor: discord.Member,
                                 target: Union[discord.abc.User, discord.Role]
                                 ) -> "ParticipantChange":
        change = await self.update_participants(channel, actor, remove=[target])
        if change.refused:
            raise change.refused[0]
        return change

    async def leave_conversation(self, channel: discord.TextChannel,
                                 user: discord.abc.User) -> None:
        """Somebody added to a modmail by DM leaves it, which takes no permission."""
        from utils.modmail_views import build_left_line

        ticket, _panel, category = await self.resolve(channel)
        remaining = [uid for uid in ticket.get('dm_participants') or [] if uid != user.id]
        info = {key: value for key, value in (ticket.get('participant_info') or {}).items()
                if key != str(user.id)}
        await self.bot.db.set_participants(channel.id, dm=remaining, info=info)
        ticket = {**ticket, 'dm_participants': remaining}
        try:
            await channel.send(view=build_left_line(
                user, await self.ticket_locale(channel.guild)))
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] No departure line in {channel.id}: {e}")
        await self._tell_dm_participants(channel, ticket, category, 'left',
                                         to=dm_members(ticket), who=user)

    # ------------------------------------------------------------------ #
    # Staff thread
    # ------------------------------------------------------------------ #
    async def open_staff_thread(self, channel: discord.TextChannel,
                                actor: discord.Member) -> discord.Thread:
        """Create (or join) the ticket's private staff thread.

        A **private** thread, so the opener never sees it. Discord has no
        role-based membership for threads, so the thread is not pre-filled with
        every staff member: each staffer joins by running the action once,
        which is also what makes it cheap on a busy server.
        """
        ticket, panel, category = await self.resolve(channel)
        self.require(actor, category, ticket, PERM_STAFF_THREAD)

        locale = await self.ticket_locale(channel.guild)
        thread = None
        if ticket.get('staff_thread_id'):
            thread = channel.guild.get_channel_or_thread(ticket['staff_thread_id'])
            if thread is None:
                try:
                    thread = await self.bot.fetch_channel(ticket['staff_thread_id'])
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    thread = None

        if thread is None:
            try:
                thread = await channel.create_thread(
                    name=t('modules.tickets.staff_thread.name', locale=locale,
                           number=ticket['number'])[:100],
                    type=discord.ChannelType.private_thread,
                    invitable=False,
                    reason=f"Moddy ticket staff thread opened by {actor} ({actor.id})",
                )
            except discord.Forbidden:
                raise TicketError('modules.tickets.errors.cannot_create_thread')
            except discord.HTTPException as e:
                logger.error(f"[Tickets] Could not create staff thread in "
                             f"{channel.id}: {e}")
                raise TicketError('modules.tickets.errors.cannot_create_thread')

            await self.bot.db.set_staff_thread(channel.id, thread.id)
            try:
                await thread.send(t('modules.tickets.staff_thread.intro',
                                    locale=locale, number=ticket['number']))
            except discord.HTTPException:
                pass

        try:
            await thread.add_user(actor)
        except discord.HTTPException:
            pass
        return thread

    def may_be_in_staff_thread(self, member: discord.Member,
                               category: Dict[str, Any],
                               ticket: Dict[str, Any]) -> bool:
        """Is this member allowed inside the ticket's private staff thread?

        Only the people who may see this category's tickets as **staff**. The
        opener and anyone added to the ticket by hand hold ``view`` through the
        ticket itself, not through the category, and the staff thread is
        precisely the room they must not be in — so their role grant is what
        decides, never their presence in the ticket.
        """
        if getattr(member, 'bot', False):
            return True
        return PERM_VIEW in member_permissions(member, category)

    async def evict_from_staff_thread(self, thread: discord.Thread,
                                      user: discord.abc.User) -> bool:
        """Remove somebody who should not be reading the staff thread.

        Mentioning a member inside a thread adds them to it — one stray ping is
        all it takes to hand a ticket's opener the staff-only conversation
        about them. Pulling them straight back out is the only way that stays
        true whoever typed the mention.
        """
        try:
            await thread.remove_user(user)
            return True
        except discord.HTTPException as e:
            logger.warning(f"[Tickets] Could not remove {user.id} from staff "
                           f"thread {thread.id}: {e}")
            return False

    # ------------------------------------------------------------------ #
    # Housekeeping
    # ------------------------------------------------------------------ #
    async def forget_channel(self, channel_id: int) -> None:
        """Drop the row of a ticket whose channel no longer exists.

        The transcript and the rating are deliberately left alone: they live in
        their own tables precisely so that deleting a ticket channel does not
        erase what happened in it.
        """
        self.forget_open_ticket(channel_id)
        detector = getattr(self.bot, 'ticket_closure', None)
        if detector is not None:
            detector.forget(channel_id)
        if self.bot.db:
            await self.bot.db.delete_ticket(channel_id)
