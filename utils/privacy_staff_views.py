"""``/manage privacy``: the ``/privacy`` screens, for someone who asked the team.

The person gets the files by private message, exactly as if they had used
``/privacy``. The staff only gets them, privately, when that message could not be
delivered. Every ``custom_id`` carries the person's id and every click checks the
``privacy_manage`` node again. See docs/features/PRIVACY.md.
"""

from __future__ import annotations

import io
import logging
from typing import List, Optional, Sequence

import discord
from discord import ui

from actions.spec import ActionResult
from cogs.error_handler import BaseView
from core.privacy import registry
from utils.emojis import DELETE, DONE, DOWNLOAD, PENDING
from utils.i18n import i18n, t
from utils.privacy_views import (
    FILE_NAME, SERVICE_NAMES, ReceiptView, _card, _quoted, _refusal, category_names,
)
from utils.tool_card import loading_card

logger = logging.getLogger("moddy.staff.manage.privacy")

STAFF_NODE = "privacy_manage"
_CID = "moddy:privacystaff:"


def _t(key: str, locale: str, **variables) -> str:
    return t(f"staff.manage.privacy.{key}", locale=locale, **variables)


def _who(user_id: int) -> str:
    return f"<@{user_id}> (`{user_id}`)"


def _mask(categories: Sequence[str]) -> int:
    return sum(1 << i for i, c in enumerate(registry.CATEGORIES) if c in categories)


async def _allowed(interaction: discord.Interaction) -> bool:
    from staff.framework import design
    from utils.staff_permissions import has_staff_node

    if await has_staff_node(interaction.client, interaction.user.id, STAFF_NODE):
        return True
    await interaction.response.send_message(
        view=design.permission_denied(i18n.get_user_locale(interaction)), ephemeral=True)
    return False


async def _log(interaction: discord.Interaction, action: str, user_id: int, **info) -> None:
    from utils.staff_logger import staff_logger

    if staff_logger:
        await staff_logger.log_action(action, interaction.user, "/manage privacy",
                                      target=f"`{user_id}`", additional_info=info)


async def _run(interaction: discord.Interaction, coroutine) -> ActionResult:
    """Never leaves the loading card on screen: an error becomes a failure card."""
    try:
        return await coroutine
    except Exception as exc:  # noqa: BLE001 - shown as a failure
        logger.error("Personal data request handled by the staff failed: %s", exc,
                     exc_info=True, extra={"staff_id": interaction.user.id})
        return ActionResult.failed("internal")


class StaffPrivacyButton(
        ui.DynamicItem[ui.Button],
        template=r"moddy:privacystaff:(?P<action>export|choose|all|back|erase)"
                 r":(?P<user_id>\d{1,20}):(?P<mask>[0-9a-f]{1,8})"):
    """Every button of the panel. ``mask``: the chosen categories (``erase`` only).
    Auth: the ``privacy_manage`` node, read again on each click."""

    LOOKS = {
        "export": (discord.ButtonStyle.primary, DOWNLOAD, "privacy.panel.export"),
        "choose": (discord.ButtonStyle.danger, DELETE, "privacy.panel.erase"),
        "all": (discord.ButtonStyle.danger, DELETE, "privacy.choice.all"),
        "back": (discord.ButtonStyle.secondary, None, "privacy.choice.back"),
        "erase": (discord.ButtonStyle.danger, DELETE, "privacy.confirm.erase"),
    }

    def __init__(self, action: str, user_id: int, mask: int = 0, locale: str = "en-US"):
        self.action, self.user_id, self.mask = action, user_id, mask
        style, emoji, label = self.LOOKS[action]
        super().__init__(ui.Button(
            label=t(label, locale=locale)[:80], style=style,
            emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            custom_id=f"{_CID}{action}:{user_id}:{mask:x}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], int(match["user_id"]), int(match["mask"], 16))

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _allowed(interaction):
            return
        locale = i18n.get_user_locale(interaction)
        if self.action == "export":
            await self._export(interaction, locale)
        elif self.action == "erase":
            await self._erase(interaction, locale)
        elif self.action == "choose":
            await interaction.response.edit_message(view=StaffChoiceView(self.user_id, locale))
        elif self.action == "all":
            await interaction.response.edit_message(
                view=StaffConfirmView(self.user_id, list(registry.CATEGORIES), locale))
        else:
            await interaction.response.edit_message(view=StaffPrivacyView(self.user_id, locale))

    async def _export(self, interaction: discord.Interaction, locale: str) -> None:
        from services import privacy_actions

        await interaction.response.edit_message(
            view=loading_card(locale, _t("exporting", locale)))
        bot, user_id = interaction.client, self.user_id
        language = privacy_actions.language_of(user_id)
        result = await _run(interaction, privacy_actions.export_for(bot, user_id, language))
        if not result.ok:
            await interaction.edit_original_response(view=_refusal(result, locale))
            return
        delivered, missing = result.done["delivered"], result.data["missing"]
        await _log(interaction, "Personal data export", user_id, delivered=delivered,
                   missing=missing or "-")
        if not delivered:
            await interaction.followup.send(
                view=_handover(locale, user_id, FILE_NAME), ephemeral=True,
                file=discord.File(io.BytesIO(result.native), filename=FILE_NAME))
        await interaction.edit_original_response(view=result_card(
            locale, user_id, "exported", delivered=delivered,
            note=t("privacy.export.missing", locale=locale,
                   services=_quoted([SERVICE_NAMES[s] for s in missing])) if missing else None))

    async def _erase(self, interaction: discord.Interaction, locale: str) -> None:
        from services import privacy_actions

        await interaction.response.edit_message(
            view=loading_card(locale, t("privacy.erased.loading", locale=locale)))
        bot, user_id = interaction.client, self.user_id
        chosen = [c for i, c in enumerate(registry.CATEGORIES) if self.mask >> i & 1]
        language = privacy_actions.language_of(user_id)
        result = await _run(interaction, privacy_actions.erase_for(
            bot, user_id, chosen, language, interaction.user.id))
        if not result.ok:
            await interaction.edit_original_response(view=_refusal(result, locale))
            return
        receipt = result.native
        await _log(interaction, "Personal data erasure", user_id, reference=receipt.reference,
                   erased=receipt.done or "-", pending=receipt.left or "-",
                   delivered=receipt.delivered)
        if not receipt.delivered and not receipt.waiting:
            await interaction.followup.send(
                view=ReceiptView(language, receipt, private=False),
                files=receipt.files(), ephemeral=True)
        await interaction.edit_original_response(view=result_card(
            locale, user_id, "erased", delivered=receipt.delivered, reference=receipt.reference,
            note=_t("pending", locale, categories=_quoted(category_names(receipt.left, locale)))
            if receipt.left else None))


class StaffPrivacySelect(ui.DynamicItem[ui.Select],
                         template=r"moddy:privacystaff:select:(?P<user_id>\d{1,20})"):
    """What to delete. Auth: same as :class:`StaffPrivacyButton`."""

    def __init__(self, user_id: int, locale: str = "en-US"):
        self.user_id = user_id
        super().__init__(ui.Select(
            custom_id=f"{_CID}select:{user_id}", min_values=1,
            max_values=len(registry.CATEGORIES),
            placeholder=t("privacy.choice.placeholder", locale=locale),
            options=[discord.SelectOption(
                value=c, label=t(f"privacy.categories.{c}.label", locale=locale))
                for c in registry.CATEGORIES]))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["user_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _allowed(interaction):
            return
        await interaction.response.edit_message(view=StaffConfirmView(
            self.user_id, interaction.data.get("values") or [],
            i18n.get_user_locale(interaction)))


class StaffPrivacyView(BaseView):
    """The panel of one person. Persistent through its dynamic items."""

    __persistent__ = True

    def __init__(self, user_id: int = 0, locale: str = "en-US"):
        super().__init__()  # timeout=None
        # No icon until a fitting one is uploaded (CLAUDE.md, rule 3).
        container = _card("primary", _t("title", locale), _who(user_id), _t("intro", locale))
        container.add_item(ui.ActionRow(
            StaffPrivacyButton("export", user_id, locale=locale),
            StaffPrivacyButton("choose", user_id, locale=locale)))
        self.add_item(container)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: the ``privacy_manage`` staff node, checked on every click."""
        bot.add_dynamic_items(StaffPrivacyButton, StaffPrivacySelect)


class StaffChoiceView(BaseView):
    """Which categories to delete for this person."""

    def __init__(self, user_id: int, locale: str = "en-US"):
        super().__init__()
        container = _card("primary", _t("choice_title", locale), _who(user_id))
        container.add_item(ui.ActionRow(StaffPrivacySelect(user_id, locale)))
        container.add_item(ui.ActionRow(
            StaffPrivacyButton("all", user_id, locale=locale),
            StaffPrivacyButton("back", user_id, locale=locale)))
        self.add_item(container)


class StaffConfirmView(BaseView):
    """Whose data goes, and which: the last screen before it is gone."""

    def __init__(self, user_id: int, categories: Sequence[str], locale: str = "en-US"):
        super().__init__()
        names: List[str] = category_names(
            [c for c in registry.CATEGORIES if c in categories], locale)
        container = _card(
            "error", t("privacy.confirm.title", locale=locale), _who(user_id),
            "\n".join(f"- {name}" for name in names),
            *([_t("altguard", locale)] if "altguard" in categories else []),
            _t("identity", locale),
            "-# " + t("privacy.confirm.kept", locale=locale))
        container.add_item(ui.ActionRow(
            StaffPrivacyButton("erase", user_id, _mask(categories), locale),
            StaffPrivacyButton("back", user_id, locale=locale)))
        self.add_item(container)


def _handover(locale: str, user_id: int, filename: str) -> BaseView:
    """The files the person could not receive, for the staff to pass on."""
    container = _card("warning", _t("handover_title", locale), _who(user_id),
                      _t("handover", locale))
    container.add_item(ui.File(f"attachment://{filename}"))
    view = BaseView()
    view.add_item(container)
    return view


def result_card(locale: str, user_id: int, kind: str, *, delivered: bool,
                reference: Optional[str] = None, note: Optional[str] = None) -> BaseView:
    """``kind``: ``exported`` or ``erased``. Yellow as soon as something is left to do."""
    clean = delivered and not note
    if kind == "erased" and note:
        title = f"{PENDING} {t('privacy.erased.pending_title', locale=locale)}"
    else:
        title = f"{DONE} {_t(kind, locale)}"
    texts = [_who(user_id), *([note] if note else [])]
    if not (kind == "erased" and note):  # not finished: nothing is sent yet
        texts.append(_t("sent" if delivered else "not_sent", locale))
    if reference:
        texts.append("-# " + t("privacy.receipt.reference", locale=locale,
                               reference=f"`{reference}`"))
    view = BaseView()
    view.add_item(_card("success" if clean else "warning", title, *texts))
    return view
