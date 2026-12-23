"""Actions from a slash command or a button (PLAN §6.2, P1-08).

A command becomes a thin adapter::

    @app_commands.command(name="open")
    async def ticket_open(self, interaction, reason: str | None = None):
        await run_from_interaction(interaction, "tickets.open", reason=reason)

The answer is ephemeral (Components V2): the human line of the result on
success, an expected-error card (``build_error_card``) with the translated
reason on refusal or failure.

A command that keeps its own answer (its own card, a public reply, a
loading message, P2-02) calls :func:`run_interaction` instead: the same
runner, no answer sent, the :class:`~actions.spec.ActionResult` back (with
``native``, the raw object to render).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import discord
from discord import ui

from actions import runner
from actions.spec import ActionContext, ActionResult, Actor

logger = logging.getLogger("moddy.actions.slash")


def context_from_interaction(interaction: discord.Interaction) -> ActionContext:
    surface = ("button" if getattr(interaction, "type", None) in
               (discord.InteractionType.component, discord.InteractionType.modal_submit)
               else "slash")
    # A typed command (actions/adapters/text) is seen as a command interaction.
    extras = getattr(interaction, "extras", None)
    if isinstance(extras, dict) and extras.get("surface") == "text":
        surface = "text"
    user = interaction.user
    locale = getattr(interaction, "locale", None)
    return ActionContext(bot=interaction.client, guild=interaction.guild,
                         channel=interaction.channel,
                         actor=Actor(surface=surface, member=user, user_id=getattr(user, "id", None)),
                         locale=str(locale) if locale is not None else None)


async def run_interaction(interaction: discord.Interaction, action_id: str, *,
                          extras: Optional[dict] = None, **params: Any) -> ActionResult:
    """Run ``action_id`` for whoever clicked / typed and send **nothing** (P2-02).

    The caller answers the interaction itself. ``extras`` goes to
    ``ActionContext.extras``: what the surface already holds (the message a
    context menu was opened on, a hook to post a loading card before the slow
    part). ``None`` parameters are dropped, as in :func:`run_from_interaction`.
    """
    ctx = context_from_interaction(interaction)
    if extras:
        ctx.extras.update(extras)
    return await runner.run(action_id, ctx, {k: v for k, v in params.items() if v is not None})


def reason_text(result: ActionResult, locale: str, *, ticks: bool = False) -> str:
    """The translated reason of a refusal / failure (``actions.reasons.internal`` by default)."""
    from utils.i18n import t

    values = _vars(result.reason_vars) if ticks else {
        k: (", ".join(str(x) for x in v) if isinstance(v, (list, tuple)) else v)
        for k, v in result.reason_vars.items()}
    return t(result.reason or "actions.reasons.internal", locale=locale, **values)


def _vars(values: dict) -> dict:
    return {k: (", ".join(f"`{x}`" for x in v) if isinstance(v, (list, tuple)) else f"`{v}`")
            for k, v in values.items()}


def result_view(result: ActionResult, locale: str) -> ui.LayoutView:
    """The ephemeral card a human reads about ``result``."""
    from utils.components_v2 import create_success_message
    from utils.errors import build_error_card
    from utils.i18n import t

    if result.status == "ok":
        body = (t(result.human_key, locale=locale, **_vars(result.human_vars))
                if result.human_key else "")
        return create_success_message(t("actions.slash.done", locale=locale), body)
    if result.status == "simulated":
        return build_error_card(t("actions.slash.simulated_title", locale=locale),
                                t("actions.slash.simulated", locale=locale), severity="info")
    title_key = "actions.slash.refused" if result.status == "refused" else "actions.slash.failed"
    description = t(result.reason or "actions.reasons.internal", locale=locale,
                    **_vars(result.reason_vars))
    return build_error_card(t(title_key, locale=locale), description,
                            severity="warning" if result.status == "refused" else "error")


async def run_from_interaction(interaction: discord.Interaction, action_id: str,
                               **params: Any) -> ActionResult:
    """Run ``action_id`` for whoever clicked / typed, answer ephemerally."""
    from utils.i18n import i18n

    if not interaction.response.is_done():
        await interaction.response.defer(ephemeral=True, thinking=True)
    result = await run_interaction(interaction, action_id, **params)
    locale = i18n.get_user_locale(interaction)
    try:
        await interaction.followup.send(view=result_view(result, locale), ephemeral=True)
    except discord.HTTPException as exc:
        logger.info("Could not answer action %s: %s", action_id, exc)
    return result
