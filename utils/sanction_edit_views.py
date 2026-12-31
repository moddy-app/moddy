"""The "Edit case" button under a sanction typed without a reason.

A kick has no case: its button only edits the reason.
"""

from __future__ import annotations

import re
from typing import Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView, report_component_error
from utils import sanction_cards
from utils.emojis import EDIT
from utils.errors import MissingPermissions
from utils.i18n import i18n, t


def _title(action: str, locale: str) -> str:
    return t("commands.cases.browser.action_edit" if action == "kick"
             else "commands.moderation.edit.title", locale=locale)


class EditSanctionButton(ui.DynamicItem[ui.Button], template=(
        r"moddy:moderation:confirm:edit:(?P<action>ban|kick|mute|warn)"
        r":(?P<user>\d+):(?P<case>\w+):(?P<dm>\d+)")):
    """Carries the sanction (``0``: no case, no DM). Rights are read on each click."""

    def __init__(self, action: str, user_id: int, reference: Optional[str],
                 dm_id: Optional[int], *, locale: str = "en-US"):
        self.action, self.user_id = action, int(user_id)
        self.reference, self.dm_id = reference or None, int(dm_id or 0)
        super().__init__(ui.Button(
            label=_title(action, locale)[:80],
            style=discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(EDIT),
            custom_id=f"moddy:moderation:confirm:edit:{action}:{self.user_id}"
                      f":{self.reference or 0}:{self.dm_id}",
        ))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: re.Match):
        case = match["case"]
        button = cls(match["action"], int(match["user"]), None if case == "0" else case,
                     int(match["dm"]))
        button.item.label = item.label  # the card keeps its language
        return button

    async def callback(self, interaction: discord.Interaction):
        from services.moderation_actions import SANCTION_PERMISSION

        try:
            needed = SANCTION_PERMISSION[self.action]
            if not getattr(interaction.user.guild_permissions, needed, False):
                raise MissingPermissions([needed])
            await interaction.response.send_modal(
                EditSanctionModal(
                    self, _shown_reason(interaction), i18n.get_user_locale(interaction)))
        except Exception as exc:  # noqa: BLE001 - no live view to route it
            await report_component_error(interaction, exc, type(self).__name__)


def _shown_text(interaction: discord.Interaction) -> str:
    return sanction_cards.first_text(ui.LayoutView.from_message(interaction.message)).content


def _shown_reason(interaction: discord.Interaction) -> str:
    return sanction_cards.reason_of(_shown_text(interaction),
                                    sanction_cards.CONFIRM_LINES_AFTER_REASON)


class EditSanctionModal(BaseModal):
    """Reason, duration (ban, mute) and proofs. An empty field changes nothing."""

    def __init__(self, button: EditSanctionButton, reason: str, locale: str):
        from cogs.moderation_commands import NO_REASON

        super().__init__(title=_title(button.action, locale)[:45])
        self.button, self.locale, self.current = button, locale, reason
        self.reason = ui.Label(
            text=t("commands.moderation.modal.reason_label", locale=locale)[:45],
            component=ui.TextInput(
                style=discord.TextStyle.paragraph, required=False, max_length=1000,
                # Nothing to erase before typing the first real reason.
                default=None if reason == NO_REASON else reason[:1000],
                placeholder=t("commands.moderation.modal.reason_placeholder",
                              locale=locale)[:100]),
        )
        self.add_item(self.reason)
        self.duration = self.proofs = None
        if button.action in ("ban", "mute") and button.reference:
            self.duration = ui.Label(
                text=t("commands.moderation.edit.duration", locale=locale)[:45],
                description=t("commands.moderation.edit.duration_hint", locale=locale)[:100],
                component=ui.TextInput(
                    required=False, max_length=50,
                    placeholder=t("commands.moderation.edit.duration_placeholder",
                                  locale=locale)[:100]),
            )
            self.add_item(self.duration)
        if button.reference:
            self.proofs = ui.Label(
                text=t("commands.moderation.edit.proofs", locale=locale)[:45],
                description=t("commands.moderation.modal.evidence_description",
                              locale=locale)[:100],
                component=ui.FileUpload(min_values=0, max_values=10, required=False),
            )
            self.add_item(self.proofs)

    async def on_submit(self, interaction: discord.Interaction):
        from actions.adapters.slash import run_interaction
        from cogs.moderation_commands import _parse_duration
        from utils.guild_language import guild_locale
        from utils.text_moderation_views import error_card, refusal_card

        await interaction.response.defer()
        button = self.button
        reason = (self.reason.component.value or "").strip()
        reason = reason if reason != self.current else ""
        typed = (self.duration.component.value or "").strip() if self.duration else ""
        try:
            duration = _parse_duration(typed)
        except ValueError:
            await interaction.followup.send(
                view=error_card("invalid_duration", self.locale,
                                namespace="commands.moderation.edit"), ephemeral=True)
            return
        files = list(self.proofs.component.values) if self.proofs else []
        result = await run_interaction(
            interaction, "moderation.sanction_edit", extras={"attachments": files},
            action=button.action, user_id=button.user_id, reference=button.reference,
            dm_id=button.dm_id or None, reason=reason or None,
            duration_s=max(1, int(duration.total_seconds())) if duration else None,
            permanent=bool(typed) and duration is None)
        if result.status != "ok":
            await interaction.followup.send(
                view=refusal_card(result, "moderation.sanction_edit", self.locale),
                ephemeral=True)
            return
        expiry = sanction_cards.expires_text(
            result.native, await guild_locale(interaction.client, interaction.guild))
        card = sanction_cards.confirmation_card([sanction_cards.edited(
            _shown_text(interaction), sanction_cards.CONFIRM_LINES_AFTER_REASON,
            reason=reason or None, expiry=expiry if typed else None)])
        card.add_item(ui.ActionRow(button))
        await interaction.edit_original_response(
            view=card, allowed_mentions=discord.AllowedMentions.none())


class SanctionEditPersistence(BaseView):
    """Marker view: registers the button at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(EditSanctionButton)
