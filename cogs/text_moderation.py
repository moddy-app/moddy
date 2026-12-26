"""Moderation commands that exist in text only: lifting a sanction and editing a case.

``!unban``, ``!unmute``, ``!unwarn``, ``!caselist``, ``!note``, ``!proof``,
``!delproof``. The other ``!`` moderation commands are the slash commands
themselves, typed (``!ban``, ``!clear``…); these have no slash twin. Each one
runs a ``moderation.*`` action, so permissions, hierarchy and the audit are
shared. Answers are public and in the server language.

See docs/features/TEXT_COMMANDS.md.
"""

from __future__ import annotations

from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from actions.adapters.slash import run_interaction
from core.textcmd import parsing
from moddy.app_commands import invocation_message, surfaces
from utils.cases_views import CasesBrowserView
from utils.guild_language import guild_locale
from utils.text_moderation_views import (
    NO_MENTIONS, case_not_found, done_card, error_card, refusal_card,
)

HELP_CATEGORY = "moderation"

Reason = app_commands.Range[str, 1, 500]


class TextModeration(commands.Cog):
    """Text-only moderation commands."""

    def __init__(self, bot):
        self.bot = bot

    async def _locale(self, interaction) -> str:
        return await guild_locale(self.bot, interaction.guild)

    async def _send(self, interaction, view) -> None:
        await interaction.response.send_message(view=view, allowed_mentions=NO_MENTIONS)

    async def _run(self, interaction, action_id: str, locale: str, *, extras=None, **params):
        """The action's result when it worked; otherwise answer and return None."""
        result = await run_interaction(interaction, action_id, extras=extras, **params)
        if result.ok:
            return result
        await self._send(interaction, refusal_card(result, action_id, locale))
        return None

    async def _reference(self, interaction, word: str, locale: str) -> Optional[str]:
        reference = parsing.reference(word)
        if reference is None:
            await self._send(interaction, case_not_found(word[:40], locale))
        return reference

    # ── lifting a sanction ───────────────────────────────────────────────────

    async def _lift(self, interaction, action_id: str, kind: str,
                    user: discord.User, reason: Optional[str]) -> None:
        locale = await self._locale(interaction)
        if await self._run(interaction, action_id, locale, user_id=user.id,
                           reason=reason) is not None:
            await self._send(interaction, done_card(
                kind, user_id=user.id, locale=locale, reason=reason))

    @app_commands.command(name="unban", description="Lift the ban of someone")
    @surfaces("text", aliases=("debannir", "débannir", "deban", "untempban"))
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    async def unban(self, interaction: discord.Interaction, user: discord.User,
                    reason: Optional[Reason] = None):
        await self._lift(interaction, "moderation.unban", "unban", user, reason)

    @app_commands.command(name="unmute", description="End the timeout of a member")
    @surfaces("text", aliases=("untimeout", "demute", "démute"))
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    async def unmute(self, interaction: discord.Interaction, user: discord.User,
                     reason: Optional[Reason] = None):
        await self._lift(interaction, "moderation.untimeout", "unmute", user, reason)

    @app_commands.command(name="unwarn", description="Remove the latest warning of someone")
    @surfaces("text")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    async def unwarn(self, interaction: discord.Interaction, user: discord.User,
                     reason: Optional[Reason] = None):
        locale = await self._locale(interaction)
        # A case reference may open the reason; it must hold a digit or be
        # written with "#" so an ordinary six-letter word stays in the reason.
        first, rest = parsing.split_first(reason or "")
        reference = parsing.reference(first)
        if reference and (first.startswith("#") or any(c.isdigit() for c in first)):
            reason = rest or None
        else:
            reference = None
        result = await self._run(interaction, "moderation.unwarn", locale, user_id=user.id,
                                 reference=reference, reason=reason)
        if result is not None:
            await self._send(interaction, done_card(
                "unwarn", user_id=user.id, locale=locale, reason=reason,
                reference=result.done.get("case")))

    # ── cases ────────────────────────────────────────────────────────────────

    @app_commands.command(name="caselist", description="The cases one moderator issued")
    @surfaces("text", private=True)
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def caselist(self, interaction: discord.Interaction,
                       moderator: Optional[discord.User] = None):
        locale = await self._locale(interaction)
        if await self._run(interaction, "moderation.cases_view", locale) is None:
            return
        view = CasesBrowserView(
            self.bot, mode="server", viewer_id=interaction.user.id, locale=locale,
            scope_type="discord_guild", scope_id=interaction.guild.id,
            issuer_id=moderator.id if moderator else interaction.user.id)
        await view.refresh()
        await interaction.response.send_message(view=view, ephemeral=True)

    @app_commands.command(name="note", description="Comment on a case")
    @surfaces("text", aliases=("comment", "commenter"))
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def note(self, interaction: discord.Interaction, case: str,
                   text: app_commands.Range[str, 1, 1500]):
        locale = await self._locale(interaction)
        reference = await self._reference(interaction, case, locale)
        if reference and await self._run(interaction, "moderation.case_comment", locale,
                                         reference=reference, text=text) is not None:
            await self._send(interaction, done_card("note", locale=locale, reference=reference))

    @app_commands.command(name="proof", description="Add a link or files to a case as proof")
    @surfaces("text", aliases=("setproof", "preuve"))
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def proof(self, interaction: discord.Interaction, case: str):
        locale = await self._locale(interaction)
        # One free text: the reference, then an optional link.
        word, rest = parsing.split_first(case)
        reference = await self._reference(interaction, word, locale)
        if reference is None:
            return
        link = parsing.url(rest) if rest else None
        if rest and link is None:
            await self._send(interaction, error_card("bad_link", locale))
            return
        message = invocation_message(interaction)
        files = list(message.attachments) if message else []
        result = await self._run(interaction, "moderation.case_proof_add", locale,
                                 extras={"attachments": files}, reference=reference, url=link)
        if result is not None:
            await self._send(interaction, done_card(
                "proof", locale=locale, reference=reference, count=result.native))

    @app_commands.command(name="delproof", description="Remove the proofs of a case")
    @surfaces("text")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def delproof(self, interaction: discord.Interaction, case: str):
        locale = await self._locale(interaction)
        reference = await self._reference(interaction, case, locale)
        if reference is None:
            return
        result = await self._run(interaction, "moderation.case_proof_remove", locale,
                                 reference=reference)
        if result is not None:
            await self._send(interaction, done_card(
                "delproof", locale=locale, reference=reference, count=result.native))


async def setup(bot):
    await bot.add_cog(TextModeration(bot))
