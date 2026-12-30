"""
AltGuard module — anti multi-account verification gate.

A new member lands with a single role (``unverified_role_id``) that only opens
the verification channel. There they click one button, accept the consent
modal, receive a personal single-use link, and the external **AltGuard**
service decides. Its verdict arrives on the Redis channel ``altguard:verdict``
(consumed in ``bot._listen_pubsub`` and dispatched to
:meth:`AltGuardModule.apply_verdict`).

What this module owns:

- the guild configuration (channel, both roles, optional log channel) and the
  single verification panel message, re-posted on every save so a deleted
  panel repairs itself. The panel speaks the *server* language, configured
  once in ``/config`` -> Server settings (``utils/guild_language.py``);
- the roles: gating on join, promoting on ``passed``, manual staff overrides;
- the local state (``altguard_members``) other features read — notably
  ``modules/auto_role.py``, which must not hand out its roles to a human who
  has not passed the gate.

What it deliberately does NOT own: the decision. Score, reasons and matches
(the accounts a verification matched with) are audit data for the log
channel only, never shown to the verified user (that would hand out a
bypass oracle). See docs/features/ALTGUARD.md.
"""

from __future__ import annotations

import asyncio
from utils.background import spawn
import logging
from typing import Any, Dict, List, Optional

import discord

from db.repositories.altguard import (
    SOURCE_MODDY_STAFF, SOURCE_SERVER_STAFF, SOURCE_SERVICE,
    STATUS_BLOCKED, STATUS_FLAGGED, STATUS_PENDING, STATUS_VERIFIED,
    VERDICT_PASSED, VERDICT_TO_STATUS,
)
from modules.module_manager import ModuleBase
from utils.bot_permissions import channel_map, channel_validation_error, is_obfuscated
from utils.emojis import FINGERPRINT
from utils.guild_language import DEFAULT_LOCALE, guild_locale

logger = logging.getLogger('moddy.modules.altguard')

MODULE_ID = "altguard"

# The panel speaks the server language (/config -> Server settings, see
# utils/guild_language.py) — AltGuard has no language setting of its own. The
# panel *wording* is fixed either way: every server must state the same thing
# about the same data processing.

# Accent colour of the panel container (matches the spec: 5793266 / #5865F2).
PANEL_ACCENT = 0x5865F2


def gate_configured(config: Optional[Dict[str, Any]]) -> bool:
    """True when a stored AltGuard config runs a gate: the channel and both
    roles are set, and the module is not paused. Pure — used to tell, from the
    database alone, that another app gates this guild."""
    from modules.module_manager import STATE_KEY, STATE_PAUSED
    if not isinstance(config, dict) or config.get(STATE_KEY) == STATE_PAUSED:
        return False
    return bool(config.get('channel_id') and config.get('unverified_role_id')
                and config.get('verified_role_id'))


class AltGuardModule(ModuleBase):
    """Anti multi-account verification gate."""

    MODULE_ID = MODULE_ID
    CONFIG_DELETABLE = True
    MODULE_NAME = "AltGuard"
    MODULE_DESCRIPTION = "Anti multi-account verification before server access"
    # The /config picker uses the shield (it is a protection module); the
    # animated AltGuard face is reserved for the panel message itself.
    MODULE_EMOJI = FINGERPRINT
    MODULE_ORDER = 20
    # The verification panel is a message written in the server language.
    LANGUAGE_DEPENDENT_MESSAGES = True
    # Assigns/removes the verified & unverified roles and edits the gate
    # channel's permission overwrites (validate_config already checks this).
    REQUIRED_BOT_PERMISSIONS = ["manage_roles"]

    @classmethod
    def channel_requirements(cls, config):
        # The panel channel needs the baseline; the log channel only a post.
        return channel_map(
            (config.get("channel_id"), ["view_channel", "send_messages"]),
            (config.get("log_channel_id"), ["view_channel", "send_messages"]),
        )

    @classmethod
    async def before_config_delete(cls, bot, guild_id: int) -> None:
        """Take the panel down first: once the config is gone nothing knows
        which message to delete."""
        module = await bot.module_manager.get_module_instance(guild_id, MODULE_ID)
        if module:
            await module.delete_panel()

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)

        self.channel_id: Optional[int] = None
        self.unverified_role_id: Optional[int] = None
        self.verified_role_id: Optional[int] = None
        self.log_channel_id: Optional[int] = None
        # Resolved from the server language on every load, so a language
        # change (which reloads the module) re-posts the panel translated.
        self.panel_locale: str = DEFAULT_LOCALE
        self.message_id: Optional[int] = None

    # ------------------------------------------------------------------ #
    # ModuleBase contract
    # ------------------------------------------------------------------ #

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        try:
            self.config = config_data
            self.channel_id = config_data.get('channel_id')
            self.unverified_role_id = config_data.get('unverified_role_id')
            self.verified_role_id = config_data.get('verified_role_id')
            self.log_channel_id = config_data.get('log_channel_id')
            self.panel_locale = await guild_locale(self.bot, self.guild_id)
            self.message_id = config_data.get('message_id')

            # The gate is meaningless without all three: somewhere to verify,
            # a role that holds people back, a role that lets them in.
            self.enabled = bool(
                self.channel_id and self.unverified_role_id and self.verified_role_id
            )
            if self.enabled:
                self._schedule_invite_warm()
            return True
        except Exception as e:
            logger.error(f"Error loading altguard config: {e}")
            return False

    def get_default_config(self) -> Dict[str, Any]:
        return {
            'channel_id': None,
            'unverified_role_id': None,
            'verified_role_id': None,
            'log_channel_id': None,
            'message_id': None,
        }

    def get_required_fields(self) -> List[str]:
        return ['channel_id', 'unverified_role_id', 'verified_role_id']

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        if not guild:
            return False, "Server not found"

        from utils.bot_permissions import missing_guild_permissions
        from utils.i18n import t
        from utils.guild_language import guild_locale
        locale = await guild_locale(self.bot, self.guild_id)
        gaps = missing_guild_permissions(guild, self.required_permissions())
        if gaps:
            from utils.bot_permissions import format_missing
            return False, t("modules.config.errors.guild_missing_perms", locale=locale,
                            permissions=format_missing(gaps, {}, locale))

        channel = guild.get_channel(config_data.get('channel_id')) if config_data.get('channel_id') else None
        if not channel:
            return False, "Verification channel not found"
        if not isinstance(channel, discord.TextChannel):
            return False, "The verification channel must be a text channel"

        error = channel_validation_error(
            channel, guild, ["view_channel", "send_messages"], locale)
        if error:
            return False, error

        unverified_id = config_data.get('unverified_role_id')
        verified_id = config_data.get('verified_role_id')
        if unverified_id and verified_id and unverified_id == verified_id:
            return False, "The unverified and verified roles must be different"

        for key, label in (('unverified_role_id', "unverified"), ('verified_role_id', "verified")):
            role_id = config_data.get(key)
            if not role_id:
                continue
            role = guild.get_role(role_id)
            if not role:
                return False, f"The {label} role no longer exists"
            if role.id == guild.id:
                return False, "@everyone cannot be used as a verification role"
            if role.managed:
                return False, f"The {label} role is managed by an integration and cannot be assigned"
            if role >= guild.me.top_role:
                return False, f"I cannot assign {role.mention}: it is above my highest role"

        log_channel_id = config_data.get('log_channel_id')
        if log_channel_id:
            log_channel = guild.get_channel(log_channel_id)
            if not log_channel:
                return False, "Log channel not found"
            error = channel_validation_error(
                log_channel, guild, ["view_channel", "send_messages"], locale)
            if error:
                return False, error

        return True, None

    async def on_external_config_change(self, action: str) -> Dict[str, Any]:
        """Apply a configuration pushed by the dashboard/backend to Discord.

        ``/config`` does three things on save that a direct database write
        cannot: it re-posts the panel (the only way a language or channel change
        ever reaches the message), it closes every channel to the unverified
        role, and it hands the guild's membership to the service. A dashboard
        save has to end in the same state, otherwise the gate silently keeps
        running on the previous setup — the worst failure mode here, since it
        looks configured and lets people through the old way.
        """
        from modules.module_manager import EXTERNAL_DELETED

        if action == EXTERNAL_DELETED:
            # The stored config is already gone: take the panel down, and write
            # nothing back (that would resurrect a half-configured module).
            await self.delete_panel(persist=False)
            return {"panel": "deleted"}

        if self.is_force_paused:
            # Paused under this app (FORCED_PAUSE_BY_APP): leave the panel, the
            # channels and the service alone; the config applies once resumed.
            return {"panel": "unchanged", "enabled": False, "force_paused": True}

        if not self.enabled:
            # Channel or a role missing: there is no gate to advertise, so a
            # leftover panel would send members to a button that cannot work.
            await self.delete_panel()
            return {"panel": "deleted", "enabled": False}

        message = await self.refresh_panel()
        recap = await self.sync_channel_permissions()
        await self._resync_membership()

        return {
            "panel": "posted" if message else "failed",
            # Snowflakes cross to the dashboard as strings: this recap is
            # serialised to JSON, where a 64-bit id loses precision.
            "panel_message_id": str(message.id) if message else None,
            "permissions": recap,
        }

    async def on_config_replaced(self, previous: Dict[str, Any]) -> None:
        """The gate moved to another channel: take the panel of the old one down."""
        channel_id, message_id = previous.get('channel_id'), previous.get('message_id')
        guild = self.guild
        if self.is_force_paused or not guild or not message_id \
                or channel_id == self.channel_id:
            return
        channel = guild.get_channel(channel_id or 0)
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            await channel.get_partial_message(message_id).delete()
        except (discord.NotFound, discord.Forbidden):
            pass
        except discord.HTTPException as e:
            logger.info(f"[AltGuard] Could not delete the moved panel in guild "
                        f"{self.guild_id}: {e}")

    async def _resync_membership(self) -> None:
        """Hand the guild's current membership to the AltGuard service.

        A gate configured from the dashboard is live immediately, but the
        service would not know who is already in the guild until the next
        hourly reconciliation. The cog owns the cache-completeness guard (an
        incomplete member list would mark real members as ``left``), so the
        resync goes through it rather than calling the client directly.
        """
        cog = self.bot.get_cog("AltGuard") if self.bot else None
        guild = self.guild
        if cog is None or guild is None:
            return
        try:
            await cog.resync_guild(guild)
        except Exception as e:
            logger.error(
                f"[AltGuard] Membership resync after a pushed config failed for "
                f"guild {self.guild_id}: {e}"
            )

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    @property
    def _invites(self):
        """The invite tracker held by the AltGuard cog (None before it loads)."""
        get_cog = getattr(self.bot, "get_cog", None)
        cog = get_cog("AltGuard") if get_cog else None
        return getattr(cog, "invites", None)

    def _schedule_invite_warm(self) -> None:
        """Take the invite baseline in the background; never blocks the config."""
        tracker, guild = self._invites, self.guild
        if tracker is None or guild is None:
            return  # startup warm-up in the cog covers guilds loaded this early
        try:
            spawn(tracker.warm(guild), name="altguard-invite-warm")
        except RuntimeError:
            pass

    @property
    def guild(self) -> Optional[discord.Guild]:
        return self.bot.get_guild(self.guild_id) if self.bot else None

    def _role(self, role_id: Optional[int]) -> Optional[discord.Role]:
        guild = self.guild
        if not guild or not role_id:
            return None
        return guild.get_role(role_id)

    async def get_status(self, user_id: int) -> str:
        """Gate state of a member in this guild (``pending`` when unknown)."""
        if not self.bot.db:
            return STATUS_PENDING
        row = await self.bot.db.get_altguard_member(self.guild_id, user_id)
        return row['status'] if row else STATUS_PENDING

    async def is_verified(self, user_id: int) -> bool:
        if not self.bot.db:
            return False
        return await self.bot.db.is_altguard_verified(self.guild_id, user_id)

    def has_verified_role(self, member: discord.Member) -> bool:
        """True when the member already carries the verified role.

        The role is the authority the *server* actually sees. Someone who was
        given it by hand (or before AltGuard was installed) has no row in
        ``altguard_members``, and must not be sent through a verification they
        do not need.
        """
        if not self.verified_role_id:
            return False
        return any(role.id == self.verified_role_id for role in member.roles)

    def has_unverified_role(self, member: discord.Member) -> bool:
        """True when the member carries the unverified (held-back) role.

        Same authority as :meth:`has_verified_role`, the other way round: the
        role is what the gate actually enforces on the server. A stale
        ``altguard_members`` row (e.g. left over from before a manual
        unverify was reconciled) must never outrank it.
        """
        if not self.unverified_role_id:
            return False
        return any(role.id == self.unverified_role_id for role in member.roles)

    async def resync_stale_verified_status(self, user_id: int) -> None:
        """Bring a stale ``verified`` DB row back to ``pending``.

        Called when a member still carries the unverified role but the stored
        status says ``verified`` — the role is the ground truth, so the row
        must not be left to block them from clicking through the gate again.
        """
        if not self.bot.db:
            return
        await self.bot.db.set_altguard_member_status(
            self.guild_id, user_id, STATUS_PENDING, source=SOURCE_SERVICE,
        )

    async def resolve_member(self, user_id: int) -> Optional[discord.Member]:
        """Get a member, falling back to the API when the cache misses.

        A verdict typically arrives minutes after the join, by which time the
        member may have been evicted from the cache (or never entered it, with
        a partial member cache). ``guild.get_member`` returning ``None`` there
        used to mean the roles were silently never applied.
        """
        guild = self.guild
        if not guild:
            return None

        member = guild.get_member(user_id)
        if member is not None:
            return member

        try:
            return await guild.fetch_member(user_id)
        except discord.NotFound:
            logger.info(
                f"[AltGuard] User {user_id} is no longer in guild {self.guild_id}"
            )
        except discord.HTTPException as e:
            logger.error(
                f"[AltGuard] Could not fetch member {user_id} in guild {self.guild_id}: {e}"
            )
        return None

    async def _persist(self, updates: Dict[str, Any]) -> None:
        """Write config keys the panel does not own (currently ``message_id``).

        Goes straight through ``update_guild_data`` rather than
        ``save_module_config``: this is bookkeeping, not a configuration
        change, and re-running validation here could refuse to store the id of
        a message that was just posted successfully.
        """
        if not self.bot.db:
            return
        config = dict(self.config or {})
        config.update(updates)
        self.config = config
        await self.bot.db.update_guild_data(self.guild_id, f"modules.{MODULE_ID}", config)
        await self.load_config(config)

    # ------------------------------------------------------------------ #
    # Channel permissions
    # ------------------------------------------------------------------ #

    async def sync_channel_permissions(self) -> Dict[str, int]:
        """Lock every channel for the unverified role, except the gate.

        The gate only works if the unverified role sees nothing but the
        verification channel, and asking an admin to set that by hand on every
        channel is how a server ends up with one forgotten channel wide open.

        Only the channels that actually decide visibility are touched:
        categories, channels outside a category, and channels whose permissions
        are desynchronised from their category. A synchronised child inherits
        its category's denial, so writing the same overwrite on it again would
        just burn rate limit.

        Returns a ``{"updated": n, "failed": n, "skipped": n}`` recap.
        """
        recap = {"updated": 0, "failed": 0, "skipped": 0}

        guild = self.guild
        role = self._role(self.unverified_role_id)
        if not guild or role is None:
            return recap

        verification_channel = guild.get_channel(self.channel_id) if self.channel_id else None

        for channel in guild.channels:
            is_gate = verification_channel is not None and channel.id == verification_channel.id

            # A synchronised child of a category inherits the denial we write on
            # the category itself — except the gate, which must be allowed back
            # explicitly whatever its category says.
            if not is_gate and channel.category is not None and channel.permissions_synced:
                recap["skipped"] += 1
                continue

            if is_gate:
                # Visible and readable, but not writable: the panel is the only
                # thing to interact with.
                overwrite = discord.PermissionOverwrite(
                    view_channel=True,
                    read_message_history=True,
                    send_messages=False,
                    add_reactions=False,
                    create_public_threads=False,
                    create_private_threads=False,
                    send_messages_in_threads=False,
                )
            else:
                overwrite = discord.PermissionOverwrite(view_channel=False)

            if is_obfuscated(channel):
                # The bot cannot see this channel (and so cannot lock it): say
                # so by mention, never by the placeholder name.
                recap["failed"] += 1
                logger.warning(f"[AltGuard] Channel <#{channel.id}> is hidden from the "
                               f"bot in guild {self.guild_id}: it cannot be locked")
                continue
            overwrite = self._clamp_overwrite(channel, overwrite)

            current = channel.overwrites_for(role)
            if current == overwrite:
                recap["skipped"] += 1
                continue

            try:
                await channel.set_permissions(
                    role, overwrite=overwrite,
                    reason="AltGuard: verification gate visibility",
                )
                recap["updated"] += 1
            except discord.Forbidden:
                recap["failed"] += 1
                logger.warning(
                    f"[AltGuard] Missing permissions to lock <#{channel.id}> "
                    f"in guild {self.guild_id}"
                )
            except discord.HTTPException as e:
                recap["failed"] += 1
                logger.error(
                    f"[AltGuard] Could not lock <#{channel.id}> in guild {self.guild_id}: {e}"
                )

        logger.info(
            f"[AltGuard] Channel permissions synced for guild {self.guild_id}: {recap}"
        )
        return recap

    def _clamp_overwrite(self, channel: discord.abc.GuildChannel,
                         overwrite: discord.PermissionOverwrite
                         ) -> discord.PermissionOverwrite:
        """Drop the flags of ``overwrite`` the bot does not hold.

        Discord (Edit Channel Permissions): "Only permissions your bot has in the
        guild or parent channel (if applicable) can be allowed/denied". One
        flag the bot lacks (``create_private_threads`` is not part of every
        server's @everyone) would make Discord refuse the whole overwrite, and
        the channel would stay open to unverified members. ``view_channel`` is
        kept: it is the part that matters.
        """
        guild = self.guild
        me = getattr(guild, "me", None) if guild else None
        if me is None or me.guild_permissions.administrator:
            return overwrite
        held = discord.Permissions(
            me.guild_permissions.value | channel.permissions_for(me).value)
        clamped = discord.PermissionOverwrite()
        for name, value in overwrite:
            if value is None:
                continue
            if name == "view_channel" or getattr(held, name, False):
                setattr(clamped, name, value)
        return clamped

    async def sync_channel(self, channel: discord.abc.GuildChannel) -> None:
        """Apply the gate's visibility rules to a single, newly created channel.

        Without this, every channel created after the setup would be visible to
        unverified members — the gate would quietly develop holes over time.
        """
        role = self._role(self.unverified_role_id)
        if role is None:
            return

        # A channel created inside a category inherits the category's denial.
        if channel.category is not None and channel.permissions_synced:
            return
        if self.channel_id and channel.id == self.channel_id:
            return

        if is_obfuscated(channel):
            logger.warning(f"[AltGuard] New channel <#{channel.id}> is hidden from the "
                           f"bot in guild {self.guild_id}: it cannot be locked")
            return
        try:
            await channel.set_permissions(
                role, overwrite=discord.PermissionOverwrite(view_channel=False),
                reason="AltGuard: new channel hidden from unverified members",
            )
        except discord.Forbidden:
            logger.warning(
                f"[AltGuard] Missing permissions to lock new channel {channel.id} "
                f"in guild {self.guild_id}"
            )
        except discord.HTTPException as e:
            logger.error(
                f"[AltGuard] Could not lock new channel {channel.id} "
                f"in guild {self.guild_id}: {e}"
            )

    # ------------------------------------------------------------------ #
    # Verification panel
    # ------------------------------------------------------------------ #

    async def refresh_panel(self) -> Optional[discord.Message]:
        """Delete the previous panel and post a fresh one.

        Called on every save of the configuration. Re-posting unconditionally is
        the point: it repairs a panel someone deleted, and it is the only way a
        language change or a channel change reaches the message. A panel that
        can no longer be found is simply replaced.
        """
        from utils.altguard_views import build_verification_panel, panel_accent

        guild = self.guild
        if not guild or not self.channel_id:
            return None

        channel = guild.get_channel(self.channel_id)
        if not isinstance(channel, discord.TextChannel):
            return None

        await self.delete_panel()

        try:
            message = await channel.send(view=build_verification_panel(
                self.panel_locale, accent=panel_accent(self.bot)))
        except discord.Forbidden:
            logger.warning(f"[AltGuard] Cannot post the panel in guild {self.guild_id}")
            return None
        except Exception as e:
            logger.error(f"[AltGuard] Failed to post the panel in guild {self.guild_id}: {e}")
            return None

        await self._persist({'message_id': message.id})
        return message

    async def delete_panel(self, *, persist: bool = True) -> None:
        """Remove the currently stored panel message, if it still exists.

        ``persist=False`` is for the case where the configuration has already
        been dropped from the database (a deletion pushed by the dashboard):
        writing ``message_id`` back would recreate the config that was just
        deleted, and the module would come back half-configured.
        """
        guild = self.guild
        if not guild or not self.message_id or not self.channel_id:
            return

        channel = guild.get_channel(self.channel_id)
        if isinstance(channel, discord.TextChannel):
            try:
                message = await channel.fetch_message(self.message_id)
                await message.delete()
            except (discord.NotFound, discord.Forbidden):
                pass
            except Exception as e:
                logger.debug(f"[AltGuard] Could not delete old panel in guild {self.guild_id}: {e}")

        if persist:
            await self._persist({'message_id': None})
        else:
            self.message_id = None

    # ------------------------------------------------------------------ #
    # Role plumbing
    # ------------------------------------------------------------------ #

    async def _apply_gate_roles(self, member: discord.Member, *, verified: bool,
                                reason: str) -> None:
        """Put the member on the right side of the gate (idempotent)."""
        unverified = self._role(self.unverified_role_id)
        verified_role = self._role(self.verified_role_id)

        to_add = []
        to_remove = []
        if verified:
            if verified_role and verified_role not in member.roles:
                to_add.append(verified_role)
            if unverified and unverified in member.roles:
                to_remove.append(unverified)
        else:
            if unverified and unverified not in member.roles:
                to_add.append(unverified)
            if verified_role and verified_role in member.roles:
                to_remove.append(verified_role)

        # Each change is its own call: one refused role must not stop the other.
        # Opening the gate for a member who passed comes first -- a verified
        # role the bot cannot hand out (hierarchy) must never keep them locked
        # behind the unverified role.
        if verified:
            await self._change_roles(member, remove=to_remove, reason=reason)
            await self._change_roles(member, add=to_add, reason=reason)
        else:
            await self._change_roles(member, add=to_add, reason=reason)
            await self._change_roles(member, remove=to_remove, reason=reason)

    async def _change_roles(self, member: discord.Member, *, add=(), remove=(),
                            reason: str) -> bool:
        """Add / remove gate roles; ``False`` (with a precise log) when refused.

        Never raises. Roles the bot cannot assign are filtered out up front
        (managed, @everyone, at or above the bot's top role -- Discord answers
        403 for them) and named in the log so an admin knows which role to move.
        """
        guild = self.guild
        me = getattr(guild, "me", None) if guild else None
        ok = True

        async def _call(roles, method):
            nonlocal ok
            usable = []
            for role in roles:
                if me is not None and not me.guild_permissions.administrator and (
                        role.managed or role.is_default() or role >= me.top_role):
                    ok = False
                    logger.warning(
                        f"[AltGuard] Role {role.id} cannot be assigned by the bot in "
                        f"guild {self.guild_id} (managed or not below Moddy's role): "
                        f"move Moddy's role above it")
                    continue
                usable.append(role)
            if not usable:
                return
            if me is not None and not me.guild_permissions.manage_roles \
                    and not me.guild_permissions.administrator:
                ok = False
                logger.warning(f"[AltGuard] Manage Roles is missing in guild "
                               f"{self.guild_id}: the gate cannot move {member.id}")
                return
            try:
                await getattr(member, method)(*usable, reason=reason)
            except discord.Forbidden as e:
                ok = False
                logger.warning(
                    f"[AltGuard] Discord refused {method} for {member.id} in guild "
                    f"{self.guild_id}: {e.code} {e.text}")
            except discord.NotFound:
                ok = False
                logger.info(f"[AltGuard] {member.id} left guild {self.guild_id} "
                            f"before the gate could be applied")
            except Exception as e:  # noqa: BLE001
                ok = False
                logger.error(f"[AltGuard] Role update failed for {member.id} in "
                             f"guild {self.guild_id}: {e}")

        if add:
            await _call(list(add), "add_roles")
        if remove:
            await _call(list(remove), "remove_roles")
        return ok

    # ------------------------------------------------------------------ #
    # Events
    # ------------------------------------------------------------------ #

    async def on_member_join(self, member: discord.Member) -> None:
        """Gate a joining member (bots are never gated).

        A member who already passed the gate in this guild — someone who left
        and came back — goes straight to the verified role rather than being
        asked to verify again.
        """
        if not self.enabled or member.bot:
            return

        if await self.is_verified(member.id):
            await self._apply_gate_roles(member, verified=True, reason="AltGuard: already verified")
            # Still compared: the comparison refreshes the invite baseline,
            # and a skipped join would make the next attribution wrong.
            self._schedule_inviter(member, store=False)
            return

        if self.bot.db:
            existing = await self.bot.db.get_altguard_member(self.guild_id, member.id)
            if not existing:
                await self.bot.db.set_altguard_member_status(
                    self.guild_id, member.id, STATUS_PENDING, source=SOURCE_SERVICE,
                )

        await self._apply_gate_roles(member, verified=False, reason="AltGuard: verification pending")
        self._schedule_inviter(member, store=True)

    def _schedule_inviter(self, member: discord.Member, *, store: bool) -> None:
        """Resolve the inviter in the background, after the gate is applied.

        The lookup is a REST call serialized per guild: awaiting it inline
        would hold every member of a raid outside the gate one by one.
        """
        tracker = self._invites
        if tracker is None:
            return
        try:
            spawn(self._record_inviter(tracker, member, store), name="altguard-record-inviter")
        except RuntimeError:
            pass

    async def _record_inviter(self, tracker, member: discord.Member, store: bool) -> None:
        try:
            inviter_id = await tracker.resolve_inviter(member)
        except Exception as e:  # noqa: BLE001 - attribution is optional
            logger.debug(f"[AltGuard] Could not resolve the inviter of {member.id}: {e}")
            return
        if not store or not self.bot.db:
            return
        try:
            # The inviter belongs to the current join: a rejoin replaces it
            # (NULL when unknown). Used only at the consent step.
            await self.bot.db.set_altguard_member_inviter(
                self.guild_id, member.id, inviter_id)
        except Exception as e:
            logger.debug(f"[AltGuard] Could not store inviter for {member.id}: {e}")

    # ------------------------------------------------------------------ #
    # Verdicts
    # ------------------------------------------------------------------ #

    async def apply_verdict(self, verdict: Dict[str, Any]) -> None:
        """Act on one ``altguard:verdict`` message (already parsed & validated).

        ``enforced=False`` is the service's shadow mode: the guild has not
        switched enforcement on, so the verdict is logged and recorded but
        **nothing** is applied — no role change, no message to the member.
        """
        from utils.altguard_views import build_log_card

        user_id = verdict['user_id']
        decision = verdict['verdict']
        enforced = verdict['enforced']

        if not enforced:
            logger.info(
                f"[AltGuard] Shadow verdict {decision} for user {user_id} in guild "
                f"{self.guild_id}: logged, nothing applied (enforced=false)"
            )

        if enforced and self.bot.db:
            try:
                await self.bot.db.set_altguard_member_status(
                    self.guild_id, user_id, VERDICT_TO_STATUS[decision],
                    source=SOURCE_SERVICE, verification_id=verdict['verification_id'],
                )
            except Exception as e:  # noqa: BLE001
                # The roles are what lets the member in or keeps them out: a
                # database hiccup must not lose the verdict (it is already
                # recorded as seen, so it will not be replayed).
                logger.error(f"[AltGuard] Could not store the status of {user_id} in "
                             f"guild {self.guild_id}: {e}")

        if enforced:
            # Cache miss is the norm here, not the exception: the verdict lands
            # minutes after the join. Fetch rather than skip in silence.
            member = await self.resolve_member(user_id)
            if member is None:
                logger.warning(
                    f"[AltGuard] Verdict {decision} for user {user_id} in guild "
                    f"{self.guild_id} could not be applied: member not reachable"
                )
            else:
                passed = decision == VERDICT_PASSED
                await self._apply_gate_roles(
                    member, verified=passed, reason=f"AltGuard verdict: {decision}",
                )
                if passed:
                    await self._run_auto_role(member)
                await self.notify_member(member, kind=decision)

        await self.log_event(build_log_card(
            locale=self.panel_locale,
            kind="verdict",
            user_id=user_id,
            verdict=decision,
            score=verdict['score'],
            reasons=verdict['reasons'],
            matches=verdict.get('matches', []),
            enforced=enforced,
            enforced_missing=verdict.get('enforced_missing', False),
            verification_id=verdict['verification_id'],
        ))

    async def _run_auto_role(self, member: discord.Member) -> None:
        """Hand the member over to Auto Role, which was held back until now.

        Auto Role skips humans that have not passed the gate (see
        ``modules/auto_role.py``), so its roles are applied here instead — the
        moment the gate opens.
        """
        try:
            auto_role = await self.bot.module_manager.get_module_instance(self.guild_id, 'auto_role')
            if auto_role and auto_role.enabled:
                await auto_role.apply_roles(member)
                return
        except Exception as e:
            logger.error(f"[AltGuard] Auto Role hand-off failed for {member.id}: {e}")
            return
        await self._hand_off_to_moddy(member)

    async def _hand_off_to_moddy(self, member: discord.Member) -> None:
        """Under a mini-bot (the AltGuard bot), Auto Role is Moddy's: tell it.

        Moddy's Auto Role holds its roles back while a gate another app runs
        is closed (``AutoRoleModule._altguard_holds_back``), so without this
        message a member who passed would never get them. Moddy re-reads the
        gate state before granting anything. Never raises.
        """
        from minibots.ownership import MODDY_APP
        app = getattr(getattr(self.bot, "module_manager", None), "app", MODDY_APP)
        redis = getattr(self.bot, "redis", None)
        if app == MODDY_APP or redis is None:
            return
        from minibots import status as mstatus
        try:
            await redis.publish(mstatus.MODDY_CONTROL_CHANNEL, mstatus.moddy_event(
                mstatus.EVT_ALTGUARD_GATE_OPENED, app=app,
                guild_id=str(self.guild_id), user_id=str(member.id)))
        except Exception as e:  # noqa: BLE001 — the gate itself is already open
            logger.error(f"[AltGuard] Auto Role hand-off to Moddy failed for "
                         f"{member.id} in guild {self.guild_id}: {e}")

    # ------------------------------------------------------------------ #
    # Manual staff decisions
    # ------------------------------------------------------------------ #

    async def verify_member(self, member: discord.Member, *, actor_id: int,
                            moddy_staff: bool = False) -> None:
        """Manually let a member through (server moderator or Moddy staff)."""
        source = SOURCE_MODDY_STAFF if moddy_staff else SOURCE_SERVER_STAFF
        if self.bot.db:
            await self.bot.db.set_altguard_member_status(
                self.guild_id, member.id, STATUS_VERIFIED,
                source=source, decided_by=actor_id,
            )
        await self._apply_gate_roles(
            member, verified=True, reason=f"AltGuard: manual verification by {actor_id}",
        )
        await self._run_auto_role(member)
        await self.notify_member(member, kind="manual_verify")

        from utils.altguard_views import build_log_card
        await self.log_event(build_log_card(
            locale=self.panel_locale, kind="manual_verify",
            user_id=member.id, actor_id=actor_id, moddy_staff=moddy_staff,
        ))

    async def unverify_member(self, member: discord.Member, *, actor_id: int,
                              moddy_staff: bool = False) -> None:
        """Send a member back behind the gate."""
        source = SOURCE_MODDY_STAFF if moddy_staff else SOURCE_SERVER_STAFF
        if self.bot.db:
            await self.bot.db.set_altguard_member_status(
                self.guild_id, member.id, STATUS_PENDING,
                source=source, decided_by=actor_id,
            )
        await self._apply_gate_roles(
            member, verified=False, reason=f"AltGuard: manual unverification by {actor_id}",
        )
        await self.notify_member(member, kind="manual_unverify")

        from utils.altguard_views import build_log_card
        await self.log_event(build_log_card(
            locale=self.panel_locale, kind="manual_unverify",
            user_id=member.id, actor_id=actor_id, moddy_staff=moddy_staff,
        ))

    async def reset_member(self, user_id: int) -> None:
        """Take back a pass because the member erased their AltGuard data.

        Raises when Discord could not say whether they are still here: the
        caller tries again later (services/altguard_reset.py). No private
        message: they were told before confirming, on every server at once.
        """
        from services.altguard_reset import find_member
        from utils.altguard_views import build_log_card

        guild = self.guild
        member = await find_member(guild, user_id) if guild else None
        if member is not None:
            await self._apply_gate_roles(member, verified=False,
                                         reason="AltGuard: the member erased their data")
        # Last: the stored state is what says there is still something to do.
        await self.bot.db.set_altguard_member_status(self.guild_id, user_id, STATUS_PENDING,
                                                     source=SOURCE_SERVICE)
        if member is not None:
            await self.log_event(build_log_card(
                locale=self.panel_locale, kind="data_erased", user_id=user_id))

    # ------------------------------------------------------------------ #
    # Member notifications
    # ------------------------------------------------------------------ #

    async def notify_member(self, member: discord.Member, *, kind: str) -> None:
        """DM the member the outcome of their verification; never raises.

        The member is the one person who cannot see the log channel, so without
        this a refusal reads as "the button did nothing". The DM says what
        happened and what to do next — never the score or the matched signals,
        which would let someone iterate against the detection.

        The card is rendered in the guild's panel language, like the panel the
        member just used: their Discord client language is unknown here (a DM
        carries no interaction locale).
        """
        from utils.altguard_views import build_member_dm

        guild = self.guild
        view = build_member_dm(
            locale=self.panel_locale,
            kind=kind,
            guild_name=guild.name if guild else "",
        )
        if view is None:
            return

        from notifications.models import NotificationContent, NotificationSource
        from utils.emojis import ALTGUARD
        from utils.i18n import t

        try:
            # Through the notification system: AltGuard's wording is Moddy's,
            # so the DM is attributed (service + server) but not reportable.
            result = await self.bot.notifications.send_dm(
                member,
                content=NotificationContent(
                    title=t(f'modules.altguard.dm.{kind}.title', locale=self.panel_locale),
                    body=t(f'modules.altguard.dm.{kind}.description',
                           locale=self.panel_locale,
                           server=f"**{guild.name}**" if guild else ""),
                    icon=ALTGUARD,
                    footer=t(f'modules.altguard.dm.{kind}.footer', locale=self.panel_locale),
                    template_id=f"altguard.dm.{kind}",
                ),
                source=NotificationSource.service_guild("altguard", self.guild_id),
                view=view,
                locale=self.panel_locale,
            )
            if result.forbidden:
                logger.info(
                    f"[AltGuard] Cannot DM {member.id} in guild {self.guild_id} (DMs closed)"
                )
        except Exception as e:
            logger.error(f"[AltGuard] DM failed for {member.id} in guild {self.guild_id}: {e}")

    # ------------------------------------------------------------------ #
    # Logging
    # ------------------------------------------------------------------ #

    async def log_event(self, view) -> None:
        """Post a card in the optional log channel; never raises."""
        guild = self.guild
        if not guild or not self.log_channel_id or view is None:
            return
        channel = guild.get_channel(self.log_channel_id)
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return
        try:
            await channel.send(view=view)
        except discord.Forbidden:
            logger.info(f"[AltGuard] Cannot post logs in guild {self.guild_id}")
        except Exception as e:
            logger.error(f"[AltGuard] Log post failed in guild {self.guild_id}: {e}")


__all__ = [
    "AltGuardModule", "MODULE_ID", "gate_configured", "PANEL_ACCENT", "STATUS_PENDING", "STATUS_VERIFIED", "STATUS_FLAGGED",
    "STATUS_BLOCKED",
]
