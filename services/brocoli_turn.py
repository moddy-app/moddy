"""One Brocoli turn shown in Discord.

In the server channel (``cogs/brocoli_chat.py``) the event stream of the backend
becomes one card that updates in place, and a click on a confirmation resumes the
turn. In DMs (``services/brocoli_dm_service.py``) it becomes ordinary messages, as in
the modmail: only a confirmation is a card (:func:`write_turn`).
"""

from __future__ import annotations

import logging
import time
from typing import AsyncIterator, Optional

import discord

from services.brocoli_client import BrocoliError
from utils.brocoli_views import (
    answer_card,
    confirmation_card,
    decided_card,
    loading_card,
    notice_card,
)
from utils.i18n import t

logger = logging.getLogger('moddy.brocoli')

# Minimum delay between two edits of the answer card while a turn streams.
# Discord rate-limits edits per channel; editing on every text_delta would burn
# the bucket and make the card lag further behind than this throttle does.
EDIT_INTERVAL = 1.5

# Longest message accepted from a member. The backend has its own limits; this
# one keeps an accidental paste out of the quota.
MAX_INPUT = 2000

# Tools we have a human sentence for. Anything outside this set — a tool added
# backend-side after this cog shipped — falls back to a generic line rather than
# rendering `[brocoli.tools.x]`: i18n returns the key when it is missing, and a
# bracketed key in a member's channel reads as a bug.
_NAMED_TOOLS = frozenset({
    "search_documentation", "read_documentation_page", "read_internal_guide",
    "get_guild_overview", "list_channels", "list_roles", "lookup_member",
    "get_bot_capabilities", "list_modules", "list_module_catalogue",
    "get_module_config", "describe_module_config", "get_module_schema",
    "validate_module_config", "get_guild_language", "set_module_config",
    "disable_module", "set_guild_language",
})


def tool_label(name: str, locale: str) -> str:
    """What Brocoli is doing right now, in the member's language."""
    key = f"brocoli.tools.{name}" if name in _NAMED_TOOLS else "brocoli.tools.generic"
    return t(key, locale=locale)


async def render_turn(
    stream,
    channel: discord.abc.Messageable,
    conversation_id: str,
    locale: str,
    card: Optional[discord.Message] = None,
) -> None:
    """Turn the event stream into one message that updates in place.

    A Discord message cannot stream token by token — editing on every
    ``text_delta`` would hit the per-channel edit bucket in seconds. The
    card is therefore edited on a throttle and finalised once, which is
    also what makes the "thinking" state readable rather than flickering.
    """
    buffer: list[str] = []
    tool: Optional[str] = None
    last_edit = 0.0

    async def paint(*, thinking: bool, force: bool = False) -> None:
        nonlocal card, last_edit
        now = time.monotonic()
        if not force and now - last_edit < EDIT_INTERVAL:
            return
        last_edit = now

        text = "".join(buffer)
        if not thinking and not text:
            # The turn produced no prose — it went straight to a
            # confirmation card, or ended empty. A container with no
            # content is rejected by Discord, and a stranded "thinking"
            # card would sit there forever, so the placeholder goes away.
            if card is not None:
                await card.delete()
                card = None
            return

        view = answer_card(text, locale=locale, thinking=thinking, tool=tool)
        if card is None:
            card = await channel.send(view=view)
        else:
            await card.edit(view=view)

    async for event in stream:
        name, data = event.get("event"), event.get("data") or {}

        if name == "text_delta":
            buffer.append(data.get("delta", ""))
            await paint(thinking=True)

        elif name == "tool_call":
            tool = tool_label(data.get("name", ""), locale)
            await paint(thinking=True)

        elif name == "tool_result":
            tool = None

        elif name == "permission_request":
            # Finalise whatever Brocoli said first, then ask separately: the
            # question must be a card with buttons, never a sentence in the
            # middle of a paragraph.
            await paint(thinking=False, force=True)
            await channel.send(
                view=confirmation_card(data, conversation_id, locale=locale)
            )

        elif name == "error":
            logger.warning("[Brocoli] stream error: %s", data.get("code"))
            kind = "budget" if data.get("code") == "budget" else "unavailable"
            await channel.send(view=notice_card(kind, locale))

        elif name == "run_end":
            tool = None
            if data.get("status") == "max_iterations":
                buffer.append("\n\n" + t("brocoli.max_iterations", locale=locale))
            if buffer or card is not None:
                await paint(thinking=False, force=True)


async def write_turn(
    stream,
    channel: discord.abc.Messageable,
    conversation_id: str,
    locale: str,
) -> None:
    """Write the turn as ordinary messages, the way a person would.

    What Brocoli says before looking something up is sent at once: the reader is not
    left with a typing indicator alone during a long turn.
    """
    from services.modmail_service import split_text

    buffer: list[str] = []

    async def flush() -> None:
        text = "".join(buffer).strip()
        buffer.clear()
        for part in split_text(text) if text else ():
            await channel.send(part, suppress_embeds=True,
                               allowed_mentions=discord.AllowedMentions.none())

    async for event in stream:
        name, data = event.get("event"), event.get("data") or {}
        if name == "text_delta":
            buffer.append(data.get("delta", ""))
        elif name == "tool_call":
            await flush()
        elif name == "permission_request":
            await flush()
            await channel.send(view=confirmation_card(data, conversation_id, locale=locale))
        elif name == "error":
            await flush()
            code = str(data.get("code"))
            raise BrocoliError("budget" if code == "budget" else "unavailable", detail=code)
        elif name == "run_end" and data.get("status") == "max_iterations":
            buffer.append("\n\n" + t("brocoli.max_iterations", locale=locale))
    await flush()


async def with_first(first: Optional[dict], rest: AsyncIterator[dict]) -> AsyncIterator[dict]:
    if first is not None:
        yield first
    async for event in rest:
        yield event


async def resume_after_decision(
    interaction: discord.Interaction,
    client,
    *,
    guild_id: int,
    conversation_id: str,
    action_id: str,
    approve: bool,
    locale: str,
) -> None:
    """Send a decision and show the resumed turn. The click is already deferred.

    The question only becomes "Applied" once the backend has accepted the
    decision: it may have expired, or be decided already.
    """
    channel = interaction.channel
    try:
        # A decision resumes the turn, which can take several seconds.
        card = await channel.send(view=loading_card(locale))
    except discord.HTTPException:
        # Nothing can be shown here, so nothing is applied.
        await interaction.followup.send(
            view=notice_card("unavailable", locale), ephemeral=True)
        return

    try:
        stream = client.decide(
            conversation_id, action_id, interaction.user.id, guild_id, approve)
        first = await anext(stream, None)
        await interaction.message.edit(view=decided_card(approve, "", locale))
        await render_turn(
            with_first(first, stream), channel, conversation_id, locale,
            card=card)
    except BrocoliError as exc:
        logger.warning("[Brocoli] decision failed (%s): %s", exc.code, exc.detail)
        await edit_card(card, notice_card(exc.code, locale))
    except discord.HTTPException as exc:
        logger.info("[Brocoli] Discord refused an update in %s: %s", channel, exc)
    except Exception:
        logger.exception("[Brocoli] decision crashed on action %s", action_id)
        await edit_card(card, notice_card("unavailable", locale))


async def edit_card(card: discord.Message, view) -> None:
    """Edit a card that may be gone by now."""
    try:
        await card.edit(view=view)
    except discord.HTTPException as exc:
        logger.info("[Brocoli] could not edit card %s: %s", getattr(card, "id", None), exc)
