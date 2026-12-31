"""The "Edit reason" button under a sanction typed without a reason."""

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


class EditReasonButton(ui.DynamicItem[ui.Button], template=(
        r"moddy:moderation:confirm:reason:(?P<action>ban|kick|mute|warn)"
        r":(?P<user>\d+):(?P<case>\w+):(?P<dm>\d+)")):
    """Carries the sanction (``0``: no case, no DM). Rights are read on each click."""

    def __init__(self, action: str, user_id: int, reference: Optional[str],
                 dm_id: Optional[int], *, locale: str = "en-US"):
        self.action, self.user_id = action, int(user_id)
        self.reference, self.dm_id = reference or None, int(dm_id or 0)
        super().__init__(ui.Button(
            label=t("commands.cases.browser.action_edit", locale=locale)[:80],
            style=discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(EDIT),
            custom_id=f"moddy:moderation:confirm:reason:{action}:{self.user_id}"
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
                EditReasonModal(self, i18n.get_user_locale(interaction)))
        except Exception as exc:  # noqa: BLE001 - no live view to route it
            await report_component_error(interaction, exc, type(self).__name__)


class EditReasonModal(BaseModal):
    def __init__(self, button: EditReasonButton, locale: str):
        super().__init__(title=t("commands.cases.browser.action_edit", locale=locale)[:45])
        self.button, self.locale = button, locale
        self.reason = ui.Label(
            text=t("commands.moderation.modal.reason_label", locale=locale)[:45],
            component=ui.TextInput(
                style=discord.TextStyle.paragraph, required=True, max_length=1000,
                placeholder=t("commands.moderation.modal.reason_placeholder",
                              locale=locale)[:100]),
        )
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction):
        from actions.adapters.slash import run_interaction
        from utils.text_moderation_views import refusal_card

        await interaction.response.defer()
        button, reason = self.button, self.reason.component.value.strip()
        result = await run_interaction(
            interaction, "moderation.sanction_reason", action=button.action,
            user_id=button.user_id, reference=button.reference,
            dm_id=button.dm_id or None, reason=reason)
        if result.status != "ok":
            await interaction.followup.send(
                view=refusal_card(result, "moderation.sanction_reason", self.locale),
                ephemeral=True)
            return
        shown = sanction_cards.first_text(ui.LayoutView.from_message(interaction.message))
        card = sanction_cards.confirmation_card([sanction_cards.with_reason(
            shown.content, reason, sanction_cards.CONFIRM_LINES_AFTER_REASON)])
        card.add_item(ui.ActionRow(button))
        await interaction.edit_original_response(
            view=card, allowed_mentions=discord.AllowedMentions.none())


class SanctionReasonPersistence(BaseView):
    """Marker view: registers the button at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(EditReasonButton)
