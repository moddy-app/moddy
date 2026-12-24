"""
Module Events Handler
Gère tous les événements Discord pour les modules de serveur
"""

import discord
from discord.ext import commands
import logging

logger = logging.getLogger('moddy.cogs.module_events')


class ModuleEvents(commands.Cog):
    """
    Cog qui écoute les événements Discord et les transmet aux modules concernés
    """

    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        """
        Événement déclenché quand un membre rejoint un serveur
        Transmet l'événement aux modules concernés (Welcome, Auto Restore Roles, etc.)
        """
        if not self.bot.module_manager:
            return

        # Anti-raid before everything: a member it removes is neither gated,
        # screened nor welcomed.
        try:
            antiraid_module = await self.bot.module_manager.get_module_instance(
                member.guild.id,
                'discord_automod'
            )

            if antiraid_module and await antiraid_module.on_member_join(member):
                return

        except Exception as e:
            logger.error(
                f"Error in on_member_join (discord_automod) for guild {member.guild.id}: {e}",
                exc_info=True
            )

        # AltGuard first: it decides whether the member is held behind the
        # verification gate, and Auto Role below reads that decision.
        try:
            altguard_module = await self.bot.module_manager.get_module_instance(
                member.guild.id,
                'altguard'
            )

            if altguard_module and altguard_module.enabled:
                await altguard_module.on_member_join(member)

        except Exception as e:
            logger.error(
                f"Error in on_member_join (altguard) for guild {member.guild.id}: {e}",
                exc_info=True
            )

        # Automod AI member profiles: screen the avatar / banner / names. The
        # module only schedules a bounded background task, so a raid of joins
        # never delays the modules below.
        try:
            automod_module = await self.bot.module_manager.get_module_instance(
                member.guild.id,
                'automod_ai'
            )

            if automod_module and automod_module.enabled:
                await automod_module.on_member_join(member)

        except Exception as e:
            logger.error(
                f"Error in on_member_join (automod_ai) for guild {member.guild.id}: {e}",
                exc_info=True
            )

        # Welcome Channel + Welcome DM. The channel module used to be dispatched
        # under the id 'welcome', which no registered module has ever answered to
        # (its MODULE_ID is 'welcome_channel'), so channel welcomes never fired.
        for module_id in ('welcome_channel', 'welcome_dm'):
            try:
                welcome_module = await self.bot.module_manager.get_module_instance(
                    member.guild.id,
                    module_id
                )

                # Si le module est actif, appelle sa méthode
                if welcome_module and welcome_module.enabled:
                    await welcome_module.on_member_join(member)

            except Exception as e:
                logger.error(
                    f"Error in on_member_join ({module_id}) for guild {member.guild.id}: {e}",
                    exc_info=True
                )

        try:
            # Récupère l'instance du module Auto Restore Roles pour ce serveur
            auto_restore_module = await self.bot.module_manager.get_module_instance(
                member.guild.id,
                'auto_restore_roles'
            )

            # Si le module est actif, appelle sa méthode
            if auto_restore_module and auto_restore_module.enabled:
                await auto_restore_module.on_member_join(member)

        except Exception as e:
            logger.error(f"Error in on_member_join (auto_restore_roles) for guild {member.guild.id}: {e}", exc_info=True)

        try:
            # Récupère l'instance du module Auto Role pour ce serveur
            auto_role_module = await self.bot.module_manager.get_module_instance(
                member.guild.id,
                'auto_role'
            )

            # Si le module est actif, appelle sa méthode
            if auto_role_module and auto_role_module.enabled:
                await auto_role_module.on_member_join(member)

        except Exception as e:
            logger.error(f"Error in on_member_join (auto_role) for guild {member.guild.id}: {e}", exc_info=True)

        await self._reward_membership('on_member_join', member)

    async def _reward_membership(self, method: str, member: discord.Member):
        """Levels and Economy: who is still here (leaderboards, XP kept or deleted)."""
        if member.bot:
            return
        for module_id in ('levels', 'economy'):
            try:
                module = await self.bot.module_manager.get_module_instance(
                    member.guild.id, module_id)
                if module and module.enabled:
                    await getattr(module, method)(member)
            except Exception as e:
                logger.error(f"Error in {method} ({module_id}) for guild {member.guild.id}: {e}",
                             exc_info=True)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        """Nickname / server avatar change -> Automod AI member profiles."""
        if after.bot or not self.bot.module_manager:
            return
        if before.nick == after.nick and before.guild_avatar == after.guild_avatar:
            return
        try:
            automod_module = await self.bot.module_manager.get_module_instance(
                after.guild.id, 'automod_ai')
            if automod_module and automod_module.enabled:
                await automod_module.on_member_update(before, after)
        except Exception as e:
            logger.error(
                f"Error in on_member_update (automod_ai) for guild {after.guild.id}: {e}",
                exc_info=True)

    @commands.Cog.listener()
    async def on_user_update(self, before: discord.User, after: discord.User):
        """Account name / display name / avatar change -> Automod AI profiles.

        Fans out to every server the user shares with Moddy (same idiom as
        ``cogs/logs.py``). The avatar itself is screened once globally — the
        verdict is cached per Discord asset key — then applied per server.
        """
        if after.bot or not self.bot.module_manager:
            return
        if (before.name == after.name and before.global_name == after.global_name
                and before.avatar == after.avatar):
            return
        for guild in self.bot.guilds:
            member = guild.get_member(after.id)
            if member is None:
                continue
            try:
                automod_module = await self.bot.module_manager.get_module_instance(
                    guild.id, 'automod_ai')
                if automod_module and automod_module.enabled:
                    await automod_module.on_user_update(before, after, member)
            except Exception as e:
                logger.error(
                    f"Error in on_user_update (automod_ai) for guild {guild.id}: {e}",
                    exc_info=True)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        """
        Événement déclenché quand un membre quitte un serveur
        Transmet l'événement aux modules concernés (Auto Restore Roles, etc.)
        """
        if not self.bot.module_manager:
            return

        try:
            # Récupère l'instance du module Auto Restore Roles pour ce serveur
            auto_restore_module = await self.bot.module_manager.get_module_instance(
                member.guild.id,
                'auto_restore_roles'
            )

            # Si le module est actif, appelle sa méthode
            if auto_restore_module and auto_restore_module.enabled:
                await auto_restore_module.on_member_remove(member)

        except Exception as e:
            logger.error(f"Error in on_member_remove (auto_restore_roles) for guild {member.guild.id}: {e}", exc_info=True)

        await self._reward_membership('on_member_remove', member)

    @commands.Cog.listener()
    async def on_automod_action(self, execution: discord.AutoModAction):
        """A Discord AutoMod rule fired: the escalation counts Moddy's blocks."""
        if not self.bot.module_manager:
            return
        try:
            module = await self.bot.module_manager.get_module_instance(
                execution.guild_id, 'discord_automod')
            if module and module.enabled:
                await module.on_automod_action(execution)
        except Exception as e:
            logger.error(
                f"Error in on_automod_action for guild {execution.guild_id}: {e}",
                exc_info=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """
        Événement déclenché pour chaque message
        Peut être utilisé pour les modules de modération, inter-serveur, etc.
        """
        # Ignore les messages du bot
        if message.author.bot:
            return

        # Ignore les DMs
        if not message.guild:
            return

        if not self.bot.module_manager:
            return

        # Discord AutoMod's own rules first: a message they remove is neither
        # relayed, answered nor sanctioned a second time by automod_ai.
        if await self._filtered(message):
            return

        try:
            # Récupère l'instance du module Inter-Server pour ce serveur
            interserver_module = await self.bot.module_manager.get_module_instance(
                message.guild.id,
                'interserver'
            )

            # Si le module est actif, appelle sa méthode
            if interserver_module and interserver_module.enabled:
                await interserver_module.on_message(message)

        except Exception as e:
            logger.error(f"Error in on_message for guild {message.guild.id}: {e}", exc_info=True)

        try:
            # Adaptive Slowmode: record the message in the rolling window
            slowmode_module = await self.bot.module_manager.get_module_instance(
                message.guild.id,
                'adaptive_slowmode'
            )

            if slowmode_module and slowmode_module.enabled:
                await slowmode_module.on_message(message)

        except Exception as e:
            logger.error(f"Error in on_message (adaptive_slowmode) for guild {message.guild.id}: {e}", exc_info=True)

        try:
            # Automod: run the message through the AI moderation pipeline
            automod_module = await self.bot.module_manager.get_module_instance(
                message.guild.id,
                'automod_ai'
            )

            if automod_module and automod_module.enabled:
                await automod_module.on_message(message)

        except Exception as e:
            logger.error(f"Error in on_message (automod) for guild {message.guild.id}: {e}", exc_info=True)

        try:
            # Voice Transcription: offer (or post) a transcription under a
            # voice message
            transcription_module = await self.bot.module_manager.get_module_instance(
                message.guild.id,
                'voice_transcription'
            )

            if transcription_module and transcription_module.enabled:
                await transcription_module.on_message(message)

        except Exception as e:
            logger.error(f"Error in on_message (voice_transcription) for guild {message.guild.id}: {e}", exc_info=True)

        try:
            # AI Detector: answer images whose origin is C2PA-attested (or that
            # carry unsigned generation parameters). Default-enabled module.
            if message.attachments:
                detector_module = await self.bot.module_manager.get_module_instance(
                    message.guild.id,
                    'ai_detector'
                )

                if detector_module and detector_module.enabled:
                    await detector_module.on_message(message)

        except Exception as e:
            logger.error(f"Error in on_message (ai_detector) for guild {message.guild.id}: {e}", exc_info=True)

        try:
            # Music links: Spotify links get Deezer / Apple Music / YouTube Music
            # buttons. Default-enabled module; replies from a background task.
            from core.tools.music import has_spotify_hint
            if has_spotify_hint(message.content):
                music_module = await self.bot.module_manager.get_module_instance(
                    message.guild.id,
                    'music_links'
                )

                if music_module and music_module.enabled:
                    await music_module.on_message(message)

        except Exception as e:
            logger.error(f"Error in on_message (music_links) for guild {message.guild.id}: {e}", exc_info=True)

        try:
            # Translate Button: offer a translation under a message in a language
            # the server does not speak. Default-enabled module; the cheap
            # length test keeps "ok lol" away from the module lookup.
            if len(message.content) >= 20:
                translate_module = await self.bot.module_manager.get_module_instance(
                    message.guild.id,
                    'translate_button'
                )

                if translate_module and translate_module.enabled:
                    await translate_module.on_message(message)

        except Exception as e:
            logger.error(f"Error in on_message (translate_button) for guild {message.guild.id}: {e}", exc_info=True)

    async def _filtered(self, message: discord.Message, *, edited: bool = False) -> bool:
        try:
            module = await self.bot.module_manager.get_module_instance(
                message.guild.id, 'discord_automod')
            if module and module.enabled:
                return await module.on_message(message, edited=edited)
        except Exception as e:
            logger.error(f"Error in on_message (discord_automod) for guild "
                         f"{message.guild.id}: {e}", exc_info=True)
        return False

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        """An edit cannot smuggle back what a rule would have removed."""
        if after.author.bot or not after.guild or not self.bot.module_manager:
            return
        if before.content != after.content:
            await self._filtered(after, edited=True)

    @commands.Cog.listener()
    async def on_reaction_add(self, reaction: discord.Reaction, user):
        """Cached-message reaction → feed the automod relationship graph (~0 cost).

        Uses the non-raw event so it only fires for messages already in the
        cache: recording a friendly / laughter reaction never costs an API fetch.
        """
        if getattr(user, "bot", False):
            return
        msg = reaction.message
        if not getattr(msg, "guild", None):
            return
        if not self.bot.module_manager:
            return
        try:
            automod_module = await self.bot.module_manager.get_module_instance(
                msg.guild.id, 'automod_ai')
            if automod_module and automod_module.enabled:
                await automod_module.on_reaction(reaction, user)
        except Exception as e:
            logger.error(
                f"Error in on_reaction_add (automod) for guild {msg.guild.id}: {e}",
                exc_info=True)

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        """
        Événement déclenché quand un message est supprimé
        Supprime tous les messages relayés si c'est un message inter-serveur
        """
        # Ignore les messages des bots
        if message.author.bot:
            return

        # Ignore les DMs
        if not message.guild:
            return

        if not self.bot.module_manager or not self.bot.db:
            return

        try:
            # Only a message of an active inter-server channel can have relayed
            # copies: this keeps the database lookup (and its failure modes)
            # off every message deletion of every other server.
            source_module = await self.bot.module_manager.get_module_instance(
                message.guild.id, 'interserver')
            if (source_module is None or not source_module.enabled
                    or message.channel.id != getattr(source_module, 'channel_id', None)):
                return

            # Vérifie si c'est un message inter-serveur
            interserver_msg = await self.bot.db.get_interserver_message_by_original(message.id)
            if not interserver_msg:
                return

            # Supprime tous les messages relayés
            relayed_messages = interserver_msg.get('relayed_messages', [])
            for relayed in relayed_messages:
                try:
                    guild = self.bot.get_guild(relayed['guild_id'])
                    if not guild:
                        continue

                    channel = guild.get_channel(relayed['channel_id'])
                    if not channel:
                        continue

                    # Goes through the destination's webhook (no permission
                    # needed), falling back to a plain delete.
                    await source_module.delete_relayed_copy(channel, relayed['message_id'])
                except discord.NotFound:
                    # Message déjà supprimé
                    pass
                except discord.Forbidden:
                    logger.debug(f"Cannot delete relayed message {relayed.get('message_id')}: forbidden")
                except Exception as e:
                    logger.error(f"Error deleting relayed message {relayed.get('message_id')}: {e}")

            # Marque le message comme supprimé en DB
            await self.bot.db.delete_interserver_message(interserver_msg['moddy_id'])
            logger.info(f"Deleted inter-server message {interserver_msg['moddy_id']} and all relayed copies")

        except Exception as e:
            logger.error(f"Error in on_message_delete for inter-server: {e}", exc_info=True)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        """
        Événement déclenché quand une réaction est ajoutée à un message
        Transmet l'événement au module Starboard si activé
        """
        # Ignore les réactions du bot
        if payload.user_id == self.bot.user.id:
            return

        # Ignore les DMs
        if not payload.guild_id:
            return

        if not self.bot.module_manager:
            return

        try:
            # Récupère l'instance du module Starboard pour ce serveur
            starboard_module = await self.bot.module_manager.get_module_instance(
                payload.guild_id,
                'starboard'
            )

            # Si le module est actif, appelle sa méthode
            if starboard_module and starboard_module.enabled:
                await starboard_module.on_reaction_add(payload)

        except Exception as e:
            logger.error(f"Error in on_raw_reaction_add for guild {payload.guild_id}: {e}", exc_info=True)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        """
        Événement déclenché quand une réaction est retirée d'un message
        Transmet l'événement au module Starboard pour mise à jour
        """
        # Ignore les réactions du bot
        if payload.user_id == self.bot.user.id:
            return

        # Ignore les DMs
        if not payload.guild_id:
            return

        if not self.bot.module_manager:
            return

        try:
            # Récupère l'instance du module Starboard pour ce serveur
            starboard_module = await self.bot.module_manager.get_module_instance(
                payload.guild_id,
                'starboard'
            )

            # Si le module est actif, appelle sa méthode
            if starboard_module and starboard_module.enabled:
                await starboard_module.on_reaction_remove(payload)

        except Exception as e:
            logger.error(f"Error in on_raw_reaction_remove for guild {payload.guild_id}: {e}", exc_info=True)


async def setup(bot):
    """Charge le cog"""
    await bot.add_cog(ModuleEvents(bot))
