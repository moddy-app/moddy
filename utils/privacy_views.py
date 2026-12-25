"""``/privacy``: download or delete one's personal data, support for the rest.

One ephemeral message, edited in place. Nothing carries a user id and every
action reads ``interaction.user``: static ``custom_id``\\ s are enough to survive
a restart. Usable by a globally suspended user (``utils/global_sanctions.py``).

See docs/features/PRIVACY.md.
"""

from __future__ import annotations

import io
from typing import List, Optional, Sequence

import discord
from discord import ui

import config
from actions.adapters.slash import reason_text, run_interaction
from cogs.error_handler import BaseView
from config import COLORS
from core.privacy import registry
from utils.emojis import DELETE, DONE, DOWNLOAD, PENDING
from utils.errors import build_error_card
from utils.i18n import i18n, t
from utils.tool_card import loading_card

FILE_NAME = "moddy-data.zip"
COPY_NAME = "moddy-deleted-data.zip"
CERTIFICATE_NAME = "moddy-deletion-certificate.txt"
_CID = "moddy:privacy:"

#: Parts of an erasure -> the product name the user knows.
SERVICE_NAMES = {"moddy": "Moddy", "vault": "Moddy", "altguard": "AltGuard",
                 "dashboard": "Dashboard"}


def category_names(categories: Sequence[str], locale: str) -> List[str]:
    return [t(f"privacy.categories.{c}.label", locale=locale) for c in categories]


def _quoted(names: Sequence[str]) -> str:
    return ", ".join(f"`{name}`" for name in names)


def _button(label: str, action: str, callback, *, emoji: str = None,
            style: discord.ButtonStyle = discord.ButtonStyle.secondary) -> ui.Button:
    button = ui.Button(label=label[:80], style=style, custom_id=f"{_CID}{action}",
                       emoji=discord.PartialEmoji.from_str(emoji) if emoji else None)
    button.callback = callback
    return button


def _card(colour: str, title: str, *texts: str) -> ui.Container:
    container = ui.Container(accent_colour=COLORS[colour])
    container.add_item(ui.TextDisplay(f"### {title}"))
    for text in texts:
        container.add_item(ui.TextDisplay(text))
    return container


def _refusal(result, locale: str) -> ui.LayoutView:
    return build_error_card(t(f"privacy.errors.{result.status}_title", locale=locale),
                            reason_text(result, locale),
                            severity="warning" if result.status == "refused" else "error")


class PrivacyView(BaseView):
    """The panel. Persistent: yes. Auth: none needed, it acts on the clicker."""

    __persistent__ = True

    def __init__(self, locale: str = "en-US"):
        super().__init__()  # timeout=None
        # No icon until a fitting one is uploaded (CLAUDE.md, rule 3).
        container = _card("primary", t("privacy.panel.title", locale=locale),
                          t("privacy.panel.intro", locale=locale))
        row = ui.ActionRow()
        row.add_item(_button(t("privacy.panel.export", locale=locale), "panel:export",
                             self.on_export, emoji=DOWNLOAD, style=discord.ButtonStyle.primary))
        row.add_item(_button(t("privacy.panel.erase", locale=locale), "panel:erase",
                             self.on_erase, emoji=DELETE, style=discord.ButtonStyle.danger))
        row.add_item(ui.Button(label=t("privacy.panel.support", locale=locale)[:80],
                               url=config.SUPPORT_URL))
        container.add_item(row)
        self.add_item(container)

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
            view=export_card(locale, missing=result.data["missing"]),
            file=discord.File(io.BytesIO(result.native), filename=FILE_NAME), ephemeral=True)

    async def on_erase(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            view=EraseChoiceView(i18n.get_user_locale(interaction)))

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: self-service, each click acts on ``interaction.user``."""
        bot.add_view(cls())


class EraseChoiceView(BaseView):
    """What to delete: some categories, or everything. Persistent, like the panel."""

    __persistent__ = True

    def __init__(self, locale: str = "en-US"):
        super().__init__()
        container = _card("primary", t("privacy.choice.title", locale=locale),
                          t("privacy.choice.body", locale=locale))
        select = ui.Select(
            custom_id=f"{_CID}choice:select", min_values=1, max_values=len(registry.CATEGORIES),
            placeholder=t("privacy.choice.placeholder", locale=locale),
            options=[discord.SelectOption(
                value=c, label=t(f"privacy.categories.{c}.label", locale=locale),
                description=t(f"privacy.categories.{c}.description", locale=locale))
                for c in registry.CATEGORIES])
        select.callback = self.on_select
        self.select = select
        container.add_item(ui.ActionRow(select))
        row = ui.ActionRow()
        row.add_item(_button(t("privacy.choice.all", locale=locale), "choice:all",
                             self.on_all, emoji=DELETE, style=discord.ButtonStyle.danger))
        row.add_item(_button(t("privacy.choice.back", locale=locale), "choice:back",
                             self.on_back))
        container.add_item(row)
        self.add_item(container)

    async def on_select(self, interaction: discord.Interaction) -> None:
        await self._confirm(interaction, interaction.data.get("values") or [])

    async def on_all(self, interaction: discord.Interaction) -> None:
        await self._confirm(interaction, list(registry.CATEGORIES))

    @staticmethod
    async def _confirm(interaction: discord.Interaction, categories: List[str]) -> None:
        await interaction.response.edit_message(
            view=EraseConfirmView(i18n.get_user_locale(interaction), categories))

    async def on_back(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            view=PrivacyView(i18n.get_user_locale(interaction)))

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())


class EraseButton(ui.DynamicItem[ui.Button],
                  template=r"moddy:privacy:erase:(?P<mask>[0-9a-f]{1,8})"):
    """The last word. Its ``custom_id`` holds the choice, so a click means the
    same thing after a restart: one bit per category, since the names would not
    fit in 100 characters. New categories go at the end of ``CATEGORIES``.
    Auth: it erases the clicker's own data."""

    def __init__(self, categories: Sequence[str], locale: str = "en-US"):
        self.categories = [c for c in registry.CATEGORIES if c in categories]
        mask = sum(1 << i for i, c in enumerate(registry.CATEGORIES) if c in categories)
        super().__init__(ui.Button(
            label=t("privacy.confirm.erase", locale=locale)[:80],
            style=discord.ButtonStyle.danger, emoji=discord.PartialEmoji.from_str(DELETE),
            custom_id=f"{_CID}erase:{mask:x}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        mask = int(match["mask"], 16)
        return cls([c for i, c in enumerate(registry.CATEGORIES) if mask >> i & 1])

    async def callback(self, interaction: discord.Interaction) -> None:
        locale = i18n.get_user_locale(interaction)
        await interaction.response.edit_message(
            view=loading_card(locale, t("privacy.erased.loading", locale=locale)))
        result = await run_interaction(interaction, "privacy.erase", extras={"locale": locale},
                                       categories=self.categories)
        if not result.ok:
            await interaction.edit_original_response(view=_refusal(result, locale))
            return
        receipt = result.native
        if not receipt.delivered and not receipt.waiting:  # closed DMs: this is the only copy, give it here
            await interaction.followup.send(view=ReceiptView(locale, receipt, private=False),
                                            files=receipt.files(), ephemeral=True)
        await interaction.edit_original_response(
            view=erased_card(locale, pending=receipt.left, delivered=receipt.delivered))


class EraseConfirmView(BaseView):
    """What goes and what stays, before :class:`EraseButton`. Persistent."""

    __persistent__ = True

    def __init__(self, locale: str = "en-US", categories: Optional[Sequence[str]] = None):
        super().__init__()
        chosen = [c for c in registry.CATEGORIES if categories is None or c in categories]
        container = _card(
            "error", t("privacy.confirm.title", locale=locale),
            "\n".join(f"- {name}" for name in category_names(chosen, locale)),
            *([t("privacy.confirm.altguard", locale=locale)] if "altguard" in chosen else []),
            t("privacy.confirm.body", locale=locale),
            "-# " + t("privacy.confirm.kept", locale=locale))
        row = ui.ActionRow()
        row.add_item(EraseButton(chosen, locale))
        row.add_item(_button(t("privacy.confirm.cancel", locale=locale), "confirm:cancel",
                             self.on_cancel))
        container.add_item(row)
        self.add_item(container)

    async def on_cancel(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            view=PrivacyView(i18n.get_user_locale(interaction)))

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(EraseButton)
        bot.add_view(cls())


async def _delete_message(interaction: discord.Interaction) -> None:
    await interaction.response.defer()
    await interaction.delete_original_response()


def _add_delete_button(container: ui.Container, locale: str) -> None:
    """Nobody can delete a bot's private message themselves: without this button, the
    files would stay there forever. After a restart, :class:`ReceiptView` answers it."""
    container.add_item(ui.TextDisplay("-# " + t("privacy.receipt.save", locale=locale)))
    container.add_item(ui.ActionRow(_button(
        t("privacy.receipt.delete", locale=locale), "receipt:delete", _delete_message,
        emoji=DELETE)))


def export_card(locale: str, *, missing: List[str] = (), private: bool = False) -> BaseView:
    """``private``: sent as a private message, when the team did it for the person."""
    container = _card("warning" if missing else "success",
                      f"{DONE} {t('privacy.export.title', locale=locale)}")
    if private:
        container.add_item(ui.TextDisplay(t("privacy.export.on_request", locale=locale)))
    container.add_item(ui.File(f"attachment://{FILE_NAME}"))
    if missing:
        container.add_item(ui.TextDisplay(
            t("privacy.export.missing", locale=locale, services=_quoted([SERVICE_NAMES[s] for s in missing]))))
    if private:
        _add_delete_button(container, locale)
    else:
        container.add_item(ui.TextDisplay(f"-# {t('privacy.export.warning', locale=locale)}"))
    view = BaseView()
    view.add_item(container)
    return view


def erased_card(locale: str, *, pending: List[str] = (), delivered: bool = True) -> BaseView:
    """The short answer in place of the panel. ``pending``: the receipt comes later,
    in one message, once everything is gone."""
    view = BaseView()
    if pending:
        view.add_item(_card("warning", f"{PENDING} {t('privacy.erased.pending_title', locale=locale)}",
                            t("privacy.erased.pending", locale=locale,
                              categories=_quoted(category_names(pending, locale)))))
    else:
        view.add_item(_card("success", f"{DONE} {t('privacy.erased.title', locale=locale)}",
                            t(f"privacy.erased.{'sent' if delivered else 'not_sent'}",
                              locale=locale)))
    return view


class ReceiptView(BaseView):
    """The private message: certificate, copy, and a button to delete it all.

    Persistent: yes, static id. Auth: only the recipient sees the message.
    """

    __persistent__ = True

    def __init__(self, locale: str = "en-US", receipt=None, *, private: bool = True):
        super().__init__()
        pending = list(receipt.left) if receipt else []
        state = "pending" if pending else "done"
        title = t(f"privacy.receipt.{state}_title", locale=locale)
        container = _card("warning" if pending else "success",
                          f"{PENDING if pending else DONE} {title}")
        if receipt:
            container.add_item(ui.TextDisplay(t(
                f"privacy.receipt.{state}", locale=locale, date=f"`{receipt.requested}`",
                categories=_quoted(category_names(pending, locale)))))
            container.add_item(ui.File(f"attachment://{CERTIFICATE_NAME}"))
            if receipt.copy:
                container.add_item(ui.File(f"attachment://{COPY_NAME}"))
            container.add_item(ui.TextDisplay("-# " + t(
                "privacy.receipt.reference", locale=locale, reference=f"`{receipt.reference}`")))
        if private:
            _add_delete_button(container, locale)
        self.add_item(container)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())
