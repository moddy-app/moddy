"""``/privacy``: the panel where a user exercises their personal data rights.

Always ephemeral and always about whoever clicks: nothing here carries a user
id, and every action reads ``interaction.user``. That is why static
``custom_id``\\ s are enough to survive a restart. The panel stays usable by a
globally suspended user (``utils/global_sanctions.py``).

See docs/features/PRIVACY.md.
"""

from __future__ import annotations

import io
import secrets
from typing import List, Optional

import discord
from discord import ui

import config
from actions.adapters.slash import reason_text, run_interaction
from cogs.error_handler import BaseModal, BaseView
from config import COLORS
from core.privacy import registry
from moddy.ui import Collapsible, CollapsibleItem
from services.privacy_actions import REQUEST_MAX
from utils.emojis import DELETE, DONE, DOWNLOAD, SUPPORT
from utils.errors import build_error_card
from utils.i18n import i18n, t

CNIL_URL = "https://www.cnil.fr/fr/plaintes"
FILE_NAME = "moddy-data.zip"

_CID = "moddy:privacy:panel:"


def _emoji(token: str) -> discord.PartialEmoji:
    return discord.PartialEmoji.from_str(token)


def history_state(bot, user_id: int) -> Optional[bool]:
    """True: the message history is kept; False: refused; None: this feature is off."""
    vault = getattr(bot, "message_vault", None)
    if vault is None or not vault.enabled:
        return None
    return not vault.refuses(user_id)


def _refusal(result, locale: str) -> ui.LayoutView:
    return build_error_card(t(f"privacy.errors.{result.status}_title", locale=locale),
                            reason_text(result, locale),
                            severity="warning" if result.status == "refused" else "error")


def _modal_id(name: str) -> str:
    # Forms are stored by custom_id: two people with the same one would swap theirs.
    return f"moddy:privacy:{name}:{secrets.token_hex(6)}"


# =========================================================================== #
# Panel
# =========================================================================== #

class PrivacyView(BaseView):
    """The panel. Persistent: yes. Auth: none needed, it acts on the clicker."""

    __persistent__ = True

    def __init__(self, locale: str = "en-US", *, history: Optional[bool] = True):
        super().__init__()  # timeout=None
        self.locale = locale
        self.history = history
        self._build()

    def _button(self, action: str, emoji: Optional[str], callback,
                style: discord.ButtonStyle = discord.ButtonStyle.secondary) -> ui.Button:
        button = ui.Button(label=t(f"privacy.panel.{action}.button", locale=self.locale)[:80],
                           emoji=_emoji(emoji) if emoji else None, style=style, custom_id=f"{_CID}{action}")
        button.callback = callback
        return button

    def _row(self, action: str, button: ui.Button) -> ui.Section:
        return ui.Section(
            ui.TextDisplay(f"**{t(f'privacy.panel.{action}.title', locale=self.locale)}**\n"
                           f"{t(f'privacy.panel.{action}.description', locale=self.locale)}"),
            accessory=button)

    def _build(self) -> None:
        locale = self.locale
        container = ui.Container(accent_colour=COLORS["primary"])
        # No icon until a fitting one is uploaded (CLAUDE.md, rule 3).
        container.add_item(ui.TextDisplay(f"### {t('privacy.panel.title', locale=locale)}"))
        container.add_item(ui.TextDisplay(t("privacy.panel.intro", locale=locale)))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        container.add_item(self._row("export", self._button(
            "export", DOWNLOAD, self.on_export, discord.ButtonStyle.primary)))
        container.add_item(self._row("erase", self._button(
            "erase", DELETE, self.on_erase, discord.ButtonStyle.danger)))
        if self.history is True:
            container.add_item(self._row("history_stop", self._button(
                "history_stop", None, self.on_history_stop)))
        elif self.history is False:
            container.add_item(self._row("history_resume", self._button(
                "history_resume", None, self.on_history_resume)))
        container.add_item(self._row("request", self._button(
            "request", SUPPORT, self.on_request)))

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(Collapsible(
            CollapsibleItem(ui.TextDisplay(t("privacy.panel.kept.body", locale=locale)),
                            label=t("privacy.panel.kept.title", locale=locale)[:100]),
            CollapsibleItem(ui.TextDisplay(t("privacy.panel.rights.body", locale=locale)),
                            label=t("privacy.panel.rights.title", locale=locale)[:100]),
        ))
        links = ui.ActionRow()
        links.add_item(ui.Button(label=t("privacy.panel.links.policy", locale=locale)[:80],
                                 url=config.PRIVACY_POLICY_URL))
        links.add_item(ui.Button(label=t("privacy.panel.links.complaint", locale=locale)[:80],
                                 url=CNIL_URL))
        container.add_item(links)
        self.add_item(container)

    # -- callbacks: only ``interaction`` is trusted, never ``self`` ---------- #

    async def on_export(self, interaction: discord.Interaction) -> None:
        from services.media_tools_service import upload_limit_of

        locale = i18n.get_user_locale(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await run_interaction(
            interaction, "privacy.export",
            extras={"locale": locale, "file_limit": upload_limit_of(interaction)})
        if not result.ok:
            await interaction.followup.send(view=_refusal(result, locale), ephemeral=True)
            return
        await interaction.followup.send(
            view=export_card(locale, incomplete=bool(result.data["incomplete"])),
            file=discord.File(io.BytesIO(result.native), filename=FILE_NAME), ephemeral=True)

    async def on_erase(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(EraseModal(i18n.get_user_locale(interaction)))

    async def on_history_stop(self, interaction: discord.Interaction) -> None:
        await self._set_history(interaction, keep=False)

    async def on_history_resume(self, interaction: discord.Interaction) -> None:
        await self._set_history(interaction, keep=True)

    @staticmethod
    async def _set_history(interaction: discord.Interaction, *, keep: bool) -> None:
        locale = i18n.get_user_locale(interaction)
        await interaction.response.defer()
        result = await run_interaction(interaction, "privacy.history", keep=keep)
        if not result.ok:
            await interaction.followup.send(view=_refusal(result, locale), ephemeral=True)
            return
        await interaction.edit_original_response(view=PrivacyView(
            locale, history=history_state(interaction.client, interaction.user.id)))

    async def on_request(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(RequestModal(i18n.get_user_locale(interaction)))

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: self-service, each click acts on ``interaction.user``.

        The two history buttons never show together, so both states register.
        """
        bot.add_view(cls(history=True))
        bot.add_view(cls(history=False))


# =========================================================================== #
# Forms
# =========================================================================== #

class EraseModal(BaseModal):
    """Pick what to erase and confirm it, in one form."""

    def __init__(self, locale: str = "en-US"):
        super().__init__(title=t("privacy.erase.title", locale=locale)[:45],
                         custom_id=_modal_id("erase"))
        self.locale = locale
        self.add_item(ui.TextDisplay(t("privacy.erase.intro", locale=locale)))
        self.categories = ui.Label(
            text=t("privacy.erase.categories_label", locale=locale)[:45],
            component=ui.CheckboxGroup(
                options=[discord.CheckboxGroupOption(
                    label=t(f"privacy.categories.{c}.label", locale=locale)[:100],
                    description=t(f"privacy.categories.{c}.description", locale=locale)[:100],
                    value=c) for c in registry.CATEGORIES],
                min_values=1, max_values=len(registry.CATEGORIES), required=True))
        self.add_item(self.categories)
        # A group of one: a bare Checkbox cannot be made mandatory (MODALS_V2.md).
        self.confirm = ui.Label(
            text=t("privacy.erase.confirm_label", locale=locale)[:45],
            component=ui.CheckboxGroup(
                options=[discord.CheckboxGroupOption(
                    label=t("privacy.erase.confirm_option", locale=locale)[:100], value="yes")],
                min_values=1, max_values=1, required=True))
        self.add_item(self.confirm)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        if "yes" not in (self.confirm.component.values or []):
            # Discord enforces it; an erasure still never relies on the client.
            await interaction.followup.send(view=build_error_card(
                t("privacy.errors.refused_title", locale=self.locale),
                t("privacy.errors.not_confirmed", locale=self.locale),
                severity="warning"), ephemeral=True)
            return
        result = await run_interaction(interaction, "privacy.erase",
                                       categories=list(self.categories.component.values or []))
        view = (erased_card(self.locale, result.data["erased"], result.data["failed"])
                if result.ok else _refusal(result, self.locale))
        await interaction.followup.send(view=view, ephemeral=True)


class RequestModal(BaseModal):
    """A right that needs a human: goes to the team as a support request."""

    def __init__(self, locale: str = "en-US"):
        super().__init__(title=t("privacy.request.title", locale=locale)[:45],
                         custom_id=_modal_id("request"))
        self.locale = locale
        self.add_item(ui.TextDisplay(t("privacy.request.intro", locale=locale)))
        self.right = ui.Label(
            text=t("privacy.request.right_label", locale=locale)[:45],
            component=ui.Select(
                placeholder=t("privacy.request.right_placeholder", locale=locale)[:150],
                options=[discord.SelectOption(
                    label=t(f"privacy.request.rights.{r}", locale=locale)[:100],
                    description=t(f"privacy.request.hints.{r}", locale=locale)[:100],
                    value=r) for r in registry.REQUEST_RIGHTS]))
        self.add_item(self.right)
        self.message = ui.Label(
            text=t("privacy.request.message_label", locale=locale)[:45],
            description=t("privacy.request.message_description", locale=locale)[:100],
            component=ui.TextInput(style=discord.TextStyle.paragraph, max_length=REQUEST_MAX,
                                   required=True))
        self.add_item(self.message)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        from db.repositories.support_requests import KIND_PRIVACY
        from utils.support_request_views import build_receipt

        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await run_interaction(
            interaction, "privacy.request", extras={"locale": self.locale},
            right=self.right.component.values[0],
            message=(self.message.component.value or "").strip())
        view = (build_receipt(kind=KIND_PRIVACY, request=result.native, locale=self.locale)
                if result.ok else _refusal(result, self.locale))
        await interaction.followup.send(view=view, ephemeral=True)


# =========================================================================== #
# Results
# =========================================================================== #

def export_card(locale: str, *, incomplete: bool = False) -> BaseView:
    view = BaseView()
    container = ui.Container(accent_colour=COLORS["success"])
    container.add_item(ui.TextDisplay(f"### {DONE} {t('privacy.export.title', locale=locale)}"))
    container.add_item(ui.TextDisplay(t("privacy.export.description", locale=locale)))
    container.add_item(ui.File(f"attachment://{FILE_NAME}"))
    if incomplete:
        container.add_item(ui.TextDisplay(t("privacy.export.incomplete", locale=locale)))
    container.add_item(ui.TextDisplay(f"-# {t('privacy.export.warning', locale=locale)}"))
    view.add_item(container)
    return view


def erased_card(locale: str, erased: List[str], failed: List[str]) -> BaseView:
    def names(categories: List[str]) -> str:
        return "\n".join(f"- {t(f'privacy.categories.{c}.label', locale=locale)}"
                         for c in categories)

    view = BaseView()
    container = ui.Container(accent_colour=COLORS["warning" if failed else "success"])
    container.add_item(ui.TextDisplay(f"### {DONE} {t('privacy.erase.done_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(names(erased)))
    if failed:
        container.add_item(ui.TextDisplay(
            f"**{t('privacy.erase.failed_title', locale=locale)}**\n{names(failed)}"))
    container.add_item(ui.TextDisplay(f"-# {t('privacy.erase.done_note', locale=locale)}"))
    view.add_item(container)
    return view
