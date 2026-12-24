"""
Text moderation commands — ``!ban``, ``!mute``, ``!warn``, ``!clear``, ``!lock``…

They answer the server's prefix (``!`` by default) and a mention of Moddy.
This cog only reads what was typed and draws the answer: every command runs an
action (``services/moderation_actions.py``, ``services/channel_actions.py``)
through ``actions/adapters/prefix.py``, so permissions, hierarchy and the audit
are the same as everywhere else.

See docs/features/TEXT_COMMANDS.md.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord.ext import commands

from actions import guard, registry
from actions.adapters.prefix import context_from_message, run_message
from core.channelmod.clean import KIND_ATTACHMENTS, KIND_BOTS, KIND_LINKS, MAX_AMOUNT, MIN_AMOUNT
from core.channelmod import slowmode as slowmode_rules
from core.textcmd import parsing
from utils import emojis
from utils.cases_views import CasesBrowserView
from utils.clean_views import build_result_card
from utils.guild_language import guild_locale
from utils.i18n import t
from utils.lock_views import build_locked_answer, build_unlocked_answer
from utils.slowmode_views import build_slowmode_card
from utils.sanction_cards import sanction_confirmation
from utils.text_moderation_views import (
    NO_MENTIONS, case_not_found, done_card, error_card, help_card, refusal_card,
    untempban_card, usage_card,
)

logger = logging.getLogger("moddy.text_moderation")

#: How long the ``!clear`` answer stays before it cleans itself up.
CLEAN_ANSWER_SECONDS = 15

#: command -> (action it runs, aliases, help group)
COMMANDS = {
    "ban": ("moderation.ban", ("bannir", "tempban"), "sanctions"),
    "unban": ("moderation.unban", ("debannir", "débannir", "deban"), "sanctions"),
    "untempban": ("moderation.untempban", ("detempban",), "sanctions"),
    "kick": ("moderation.kick", ("expulser",), "sanctions"),
    "mute": ("moderation.timeout", ("timeout", "to", "exclure"), "sanctions"),
    "unmute": ("moderation.untimeout", ("untimeout", "demute", "démute"), "sanctions"),
    "warn": ("moderation.warn", ("avertir",), "sanctions"),
    "unwarn": ("moderation.unwarn", (), "sanctions"),
    "case": ("moderation.cases_view", ("dossier",), "cases"),
    "cases": ("moderation.cases_view",
              ("historique", "history", "sanctions", "dossiers"), "cases"),
    "caselist": ("moderation.cases_view", (), "cases"),
    "note": ("moderation.case_comment", ("comment", "commenter"), "cases"),
    "proof": ("moderation.case_proof_add", ("setproof", "preuve"), "cases"),
    "delproof": ("moderation.case_proof_remove", (), "cases"),
    "clear": ("moderation.clean", ("clean", "purge", "nettoyer"), "channels"),
    "lock": ("moderation.lock", ("verrouiller",), "channels"),
    "unlock": ("moderation.unlock", ("deverrouiller", "déverrouiller"), "channels"),
    "slowmode": ("moderation.slowmode", ("slow", "lent"), "channels"),
}
GROUPS = ("sanctions", "cases", "channels")

_CLEAN_KINDS = {
    "bots": KIND_BOTS, "bot": KIND_BOTS,
    "links": KIND_LINKS, "liens": KIND_LINKS, "link": KIND_LINKS,
    "attachments": KIND_ATTACHMENTS, "fichiers": KIND_ATTACHMENTS, "files": KIND_ATTACHMENTS,
    "images": KIND_ATTACHMENTS,
}


class Usage(Exception):
    """What was typed does not fit the command: answer with its syntax."""


class Invalid(Exception):
    """A value was refused (``commands.text.errors.<code>``)."""

    def __init__(self, code: str, **values):
        super().__init__(code)
        self.code = code
        self.values = values


class UnknownCase(Exception):
    """No such case on this server."""

    def __init__(self, reference: str):
        super().__init__(reference)
        self.reference = reference


def _command(name: str):
    """A text command named and aliased as :data:`COMMANDS` says."""
    action_id, aliases, _ = COMMANDS[name]

    def decorator(handler):
        async def callback(self, ctx: commands.Context, *, args: str = ""):
            await self._dispatch(ctx, name, handler, args)

        callback.__name__ = f"text_{name}"
        # discord.py reads the qualified name to know whether there is a
        # ``self`` to skip: without this, ``ctx`` is parsed as typed input.
        callback.__qualname__ = f"TextModeration.text_{name}"
        return commands.command(name=name, aliases=list(aliases))(callback)

    return decorator


def _target(args: str) -> tuple:
    """``"<@1> rest"`` -> ``(1, "rest")``."""
    first, rest = parsing.split_first(args)
    user_id = parsing.user_id(first)
    if user_id is None:
        raise Usage
    return user_id, rest


def _reference(args: str) -> tuple:
    first, rest = parsing.split_first(args)
    reference = parsing.reference(first)
    if reference is None:
        raise Usage
    return reference, rest


class TextModeration(commands.Cog):
    """Prefix moderation commands."""

    def __init__(self, bot):
        self.bot = bot

    # ── plumbing ─────────────────────────────────────────────────────────────

    async def _dispatch(self, ctx: commands.Context, name: str, handler, args: str) -> None:
        if ctx.guild is None:
            return
        locale = await guild_locale(self.bot, ctx.guild)
        # Permissions first: a member without them gets the refusal, not the syntax.
        refusal = self._static_refusal(ctx, COMMANDS[name][0])
        if refusal is not None:
            await self._send(ctx, refusal_card(refusal, COMMANDS[name][0], locale))
            return
        try:
            await handler(self, ctx, args.strip(), locale)
        except Usage:
            prefix = await self._prefix(ctx)
            await self._send(ctx, usage_card(name, COMMANDS[name][1], prefix, locale))
        except Invalid as error:
            await self._send(ctx, error_card(error.code, locale, **error.values))
        except UnknownCase as error:
            await self._send(ctx, case_not_found(error.reference, locale))

    def _static_refusal(self, ctx, action_id: str):
        spec = registry.get(action_id)
        if spec is None:
            return None
        return guard.check_static(spec, context_from_message(self.bot, ctx.message))

    async def _prefix(self, ctx) -> str:
        try:
            prefixes = await self.bot.get_prefix(ctx.message)
        except Exception:  # noqa: BLE001 - the syntax is still worth showing
            return ctx.clean_prefix
        return prefixes if isinstance(prefixes, str) else prefixes[0]

    async def _send(self, ctx, view, **kwargs) -> None:
        try:
            await ctx.reply(view=view, mention_author=False, allowed_mentions=NO_MENTIONS,
                            **kwargs)
        except discord.HTTPException:
            # The command message is gone, or replying is not allowed here.
            try:
                await ctx.send(view=view, allowed_mentions=NO_MENTIONS, **kwargs)
            except discord.HTTPException as exc:
                logger.info("Could not answer a text command in %s: %s",
                            getattr(ctx.channel, "id", "?"), exc)

    async def _react_done(self, ctx) -> None:
        try:
            await ctx.message.add_reaction(emojis.CHECK)
        except discord.HTTPException:
            pass

    async def _run(self, ctx, action_id: str, locale: str, *, extras=None, **params):
        """The action's result when it worked; otherwise answer and return None."""
        result = await run_message(self.bot, ctx.message, action_id, locale=locale,
                                   extras=extras, **params)
        if result.ok:
            return result
        if result.status == "failed":
            logger.info("[%s] failed in guild %s: %s", action_id, ctx.guild.id, result.reason)
        await self._send(ctx, refusal_card(result, action_id, locale))
        return None

    # ── sanctions ────────────────────────────────────────────────────────────

    async def _sanction(self, ctx, locale: str, action_id: str, kind: str, user_id: int,
                        reason: str, duration_s: Optional[int] = None) -> None:
        if not reason:
            raise Usage
        if len(reason) > 1000:
            raise Invalid("reason_too_long")
        result = await self._run(
            ctx, action_id, locale, extras={"attachments": list(ctx.message.attachments)},
            user_id=user_id, reason=reason, duration_s=duration_s)
        if result is None:
            return
        # The card of /ban, /kick, /mute and /warn.
        outcome = result.native
        await self._send(ctx, sanction_confirmation(
            kind, [{"user": outcome.user, "case": outcome.case}], reason,
            outcome.expires_at, locale))

    @_command("ban")
    async def ban(self, ctx, args: str, locale: str):
        user_id, rest = _target(args)
        first, after = parsing.split_first(rest)
        duration = parsing.duration(first)
        if duration is not None or parsing.is_permanent(first):
            rest = after
        await self._sanction(
            ctx, locale, "moderation.ban", "ban", user_id, rest,
            int(duration.total_seconds()) if duration else None)

    @_command("kick")
    async def kick(self, ctx, args: str, locale: str):
        user_id, reason = _target(args)
        await self._sanction(ctx, locale, "moderation.kick", "kick", user_id, reason)

    @_command("mute")
    async def mute(self, ctx, args: str, locale: str):
        user_id, rest = _target(args)
        first, reason = parsing.split_first(rest)
        duration = parsing.duration(first)
        if duration is None:
            raise Usage
        seconds = int(duration.total_seconds())
        if seconds > 28 * 86400:
            raise Invalid("timeout_too_long")
        await self._sanction(ctx, locale, "moderation.timeout", "mute", user_id, reason, seconds)

    @_command("warn")
    async def warn(self, ctx, args: str, locale: str):
        user_id, reason = _target(args)
        await self._sanction(ctx, locale, "moderation.warn", "warn", user_id, reason)

    async def _lift(self, ctx, locale: str, action_id: str, kind: str, args: str) -> None:
        user_id, reason = _target(args)
        if await self._run(ctx, action_id, locale, user_id=user_id,
                           reason=reason[:500] or None) is not None:
            await self._send(ctx, done_card(kind, user_id=user_id, locale=locale,
                                            reason=reason[:500] or None))

    @_command("unban")
    async def unban(self, ctx, args: str, locale: str):
        await self._lift(ctx, locale, "moderation.unban", "unban", args)

    @_command("untempban")
    async def untempban(self, ctx, args: str, locale: str):
        user_id, reason = _target(args)
        result = await self._run(ctx, "moderation.untempban", locale, user_id=user_id,
                                 reason=reason[:500] or None)
        if result is not None:
            await self._send(ctx, untempban_card(result.native, reason[:500] or None, locale))

    @_command("unmute")
    async def unmute(self, ctx, args: str, locale: str):
        await self._lift(ctx, locale, "moderation.untimeout", "unmute", args)

    @_command("unwarn")
    async def unwarn(self, ctx, args: str, locale: str):
        user_id, rest = _target(args)
        first, after = parsing.split_first(rest)
        # A case reference is optional; it must hold a digit or be written with
        # "#" so an ordinary six-letter word stays part of the reason.
        reference = parsing.reference(first)
        if reference and (first.startswith("#") or any(c.isdigit() for c in first)):
            rest = after
        else:
            reference = None
        result = await self._run(ctx, "moderation.unwarn", locale, user_id=user_id,
                                 reference=reference, reason=rest[:500] or None)
        if result is not None:
            await self._send(ctx, done_card(
                "unwarn", user_id=user_id, locale=locale, reason=rest[:500] or None,
                reference=result.done.get("case")))

    # ── cases ────────────────────────────────────────────────────────────────

    def _browser(self, ctx, locale: str, **anchor) -> CasesBrowserView:
        return CasesBrowserView(
            self.bot, mode="server", viewer_id=ctx.author.id, locale=locale,
            scope_type="discord_guild", scope_id=ctx.guild.id, **anchor)

    @_command("case")
    async def case(self, ctx, args: str, locale: str):
        reference, _ = _reference(args)
        if await self._run(ctx, "moderation.cases_view", locale) is None:
            return
        view = self._browser(ctx, locale)
        if not await view.open_reference(reference):
            raise UnknownCase(reference)
        await self._send(ctx, view)

    @_command("cases")
    async def cases(self, ctx, args: str, locale: str):
        user_id = None
        if args:
            user_id, _ = _target(args)
        if await self._run(ctx, "moderation.cases_view", locale) is None:
            return
        view = self._browser(ctx, locale)
        view.f_subject_id = user_id
        await view.refresh()
        await self._send(ctx, view)

    @_command("caselist")
    async def caselist(self, ctx, args: str, locale: str):
        moderator_id = ctx.author.id
        if args:
            moderator_id, _ = _target(args)
        if await self._run(ctx, "moderation.cases_view", locale) is None:
            return
        view = self._browser(ctx, locale, issuer_id=moderator_id)
        await view.refresh()
        await self._send(ctx, view)

    @_command("note")
    async def note(self, ctx, args: str, locale: str):
        reference, text = _reference(args)
        if not text:
            raise Usage
        if len(text) > 1500:
            raise Invalid("reason_too_long")
        if await self._run(ctx, "moderation.case_comment", locale,
                           reference=reference, text=text) is not None:
            await self._send(ctx, done_card("note", locale=locale, reference=reference))

    @_command("proof")
    async def proof(self, ctx, args: str, locale: str):
        reference, rest = _reference(args)
        link = None
        if rest:
            link = parsing.url(rest)
            if link is None:
                raise Invalid("bad_link")
        files = list(ctx.message.attachments)
        if not link and not files:
            raise Usage
        result = await self._run(ctx, "moderation.case_proof_add", locale,
                                 extras={"attachments": files}, reference=reference, url=link)
        if result is not None:
            await self._send(ctx, done_card("proof", locale=locale, reference=reference,
                                            count=result.native))

    @_command("delproof")
    async def delproof(self, ctx, args: str, locale: str):
        reference, _ = _reference(args)
        result = await self._run(ctx, "moderation.case_proof_remove", locale,
                                 reference=reference)
        if result is not None:
            await self._send(ctx, done_card("delproof", locale=locale, reference=reference,
                                            count=result.native))

    # ── channels ─────────────────────────────────────────────────────────────

    @_command("clear")
    async def clear(self, ctx, args: str, locale: str):
        words = parsing.tokens(args)
        if not words or not words[0].isdigit():
            raise Usage
        amount = int(words[0])
        if not MIN_AMOUNT <= amount <= MAX_AMOUNT:
            raise Invalid("bad_amount", max=MAX_AMOUNT)
        member_id = kind = None
        for word in words[1:]:
            if parsing.user_id(word) is not None and member_id is None:
                member_id = parsing.user_id(word)
            elif word.lower() in _CLEAN_KINDS and kind is None:
                kind = _CLEAN_KINDS[word.lower()]
            else:
                raise Usage
        # ``before``: the command message is not one of the messages asked for.
        result = await self._run(ctx, "moderation.clean", locale,
                                 extras={"before": ctx.message},
                                 amount=amount, member_id=member_id, kind=kind)
        if result is None:
            return
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
        try:
            await ctx.send(view=build_result_card(result.native, channel_id=ctx.channel.id,
                                                  locale=locale),
                           allowed_mentions=NO_MENTIONS, delete_after=CLEAN_ANSWER_SECONDS)
        except discord.HTTPException as exc:
            logger.info("Could not report a clean in %s: %s", ctx.channel.id, exc)

    @_command("lock")
    async def lock(self, ctx, args: str, locale: str):
        channel_id, rest = ctx.channel.id, args
        first, after = parsing.split_first(rest)
        if parsing.channel_mention(first):
            channel_id, rest = parsing.channel_mention(first), after
            first, after = parsing.split_first(rest)
        duration = parsing.duration(first)
        if duration is not None:
            rest = after
        if len(rest) > 300:
            raise Invalid("reason_too_long")
        result = await self._run(
            ctx, "moderation.lock", locale, channel_id=channel_id, reason=rest or None,
            duration_s=int(duration.total_seconds()) if duration else None)
        if result is None:
            return
        outcome = result.native
        # In the locked channel the public notice already says it all.
        if channel_id == ctx.channel.id and outcome.notice_posted:
            await self._react_done(ctx)
        else:
            await self._send(ctx, build_locked_answer(outcome, locale=locale))

    @_command("unlock")
    async def unlock(self, ctx, args: str, locale: str):
        channel_id = ctx.channel.id
        if args:
            channel_id = parsing.channel_id(parsing.split_first(args)[0])
            if channel_id is None:
                raise Usage
        result = await self._run(ctx, "moderation.unlock", locale, channel_id=channel_id)
        if result is None:
            return
        if channel_id == ctx.channel.id:
            await self._react_done(ctx)
        else:
            await self._send(ctx, build_unlocked_answer(result.native, locale=locale))

    @_command("slowmode")
    async def slowmode(self, ctx, args: str, locale: str):
        channel_id = ctx.channel.id
        words = []
        for word in parsing.tokens(args):
            if parsing.channel_mention(word):
                channel_id = parsing.channel_mention(word)
            else:
                words.append(word)
        if not words:
            raise Usage
        value = "".join(words)
        try:
            delay = slowmode_rules.parse_delay(value)
        except slowmode_rules.SlowmodeError as error:
            # The card of /slowmode.
            await self._send(ctx, error_card(error.code, locale, value=value[:50],
                                             namespace="commands.slowmode.errors"))
            return
        result = await self._run(ctx, "moderation.slowmode", locale,
                                 channel_id=channel_id, delay_s=delay)
        if result is not None:
            await self._send(ctx, build_slowmode_card(result.native, locale=locale))

    # ── help ─────────────────────────────────────────────────────────────────

    @commands.command(name="help", aliases=["aide", "modhelp"])
    async def help(self, ctx: commands.Context):
        if ctx.guild is None:
            return
        usable = [name for name, (action_id, _, _) in COMMANDS.items()
                  if self._static_refusal(ctx, action_id) is None]
        if not usable:
            return  # nothing to show a member who cannot moderate
        groups = [(group, [n for n in usable if COMMANDS[n][2] == group]) for group in GROUPS]
        locale = await guild_locale(self.bot, ctx.guild)
        await self._send(ctx, help_card([g for g in groups if g[1]],
                                        await self._prefix(ctx), locale))


async def setup(bot):
    await bot.add_cog(TextModeration(bot))
