"""`t.page` — a staff member's page on moddy.app/team.

Every member of the team has a page. This card shows what it says and edits it
through a modal: address, displayed name, text and links (the banner is the one
of the Discord profile). Each member edits their own page and no one else's.
See docs/features/TEAM_PAGE.md.
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import asyncpg
import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView, report_component_error
from config import WEBSITE_URL
from core.teampage import profile as rules
from staff.framework import (
    CommandType, StaffCommand, design, staff_command,
)
from utils import emojis
from utils.components_v2 import create_error_message
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.staff.team.page")

_KEY = "staff.team.page"
_CID_TEMPLATE = r"moddy:staffpage:card:edit:(?P<target>\d{1,20}):(?P<modifier>\d{1,20})"


def _text(key: str, locale: str, **kwargs) -> str:
    return t(f"{_KEY}.{key}", locale=locale, **kwargs)


def page_url(slug: str) -> str:
    return f"{WEBSITE_URL}/team/{slug}"


async def can_edit(bot, modifier_id: int, target_id: int) -> bool:
    """Your own page only, while you are in the team. Nobody edits another's."""
    if modifier_id != target_id:
        return False
    perms = await bot.db.get_staff_permissions(target_id)
    return bool(perms["roles"]) or bot.is_developer(target_id)


async def _slug_taken(bot, slug: str, target_id: int) -> bool:
    """Another page's address, or another member's username (the site serves the
    username first, so such an address would never open)."""
    owner = await bot.db.get_staff_profile_slug_owner(slug)
    if owner is not None and owner != target_id:
        return True
    for member in await bot.db.get_all_staff_members():
        if member["user_id"] == target_id:
            continue
        user = bot.get_user(member["user_id"])
        if user is None:
            try:
                user = await bot.fetch_user(member["user_id"])
            except discord.HTTPException:
                continue
        if user.name.lower() == slug:
            return True
    return False


class StaffPageCard(BaseView):
    """What the page says, with the button to change it.

    Persistent: yes (the button is a DynamicItem). Auth: whoever opened the
    card, and their right to edit this page is checked again on every click.
    """

    __persistent__ = True

    def __init__(self, user: Optional[discord.abc.User] = None,
                 profile: Optional[Dict[str, Any]] = None, *,
                 modifier_id: int = 0, locale: str = "en-US"):
        super().__init__()
        if user is None:
            return
        profile = profile or {}
        url = page_url(profile.get("slug") or user.name)
        esc = discord.utils.escape_markdown
        nothing = _text("none", locale)

        container = design.make_container("primary")
        title = _text("title_self", locale)
        container.add_item(ui.TextDisplay(design.title_line(emojis.WEB, title)))
        container.add_item(ui.TextDisplay(f"<{url}>\n-# {_text('visible', locale)}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        name = profile.get("display_name") or user.display_name
        bio = profile.get("bio")
        links = "\n".join(
            f"- {esc(link['label'])} : <{link['url']}>" for link in profile.get("links") or []
        )
        container.add_item(ui.TextDisplay(f"**{_text('name', locale)}** `{name}`"))
        container.add_item(ui.TextDisplay(
            f"**{_text('bio', locale)}**\n"
            # Shown as markdown, as on the website.
            f"{discord.utils.escape_mentions(bio) if bio else nothing}"))
        container.add_item(ui.TextDisplay(f"**{_text('links', locale)}**\n{links or nothing}"))

        row = ui.ActionRow()
        row.add_item(StaffPageButton(user.id, modifier_id, locale=locale))
        # Discord only takes a real address on a button (not a local one).
        if url.startswith("https://"):
            row.add_item(ui.Button(label=_text("view", locale)[:80], url=url))
        container.add_item(row)
        self.add_item(container)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(StaffPageButton, StaffPageOpenButton)

    @classmethod
    async def build(cls, bot, target_id: int, modifier_id: int, locale: str) -> "StaffPageCard":
        user = bot.get_user(target_id) or await bot.fetch_user(target_id)
        profile = await bot.db.get_staff_profile(target_id)
        return cls(user, profile, modifier_id=modifier_id, locale=locale)


class StaffPageOpenButton(ui.DynamicItem[ui.Button],
                          template=r"moddy:staffpage:open:(?P<target>\d{1,20})"):
    """Show your own page card, from the welcome DM: the message stays."""

    def __init__(self, target_id: int, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=_text("configure", locale)[:80],
            style=discord.ButtonStyle.primary,
            emoji=discord.PartialEmoji.from_str(emojis.WEB),
            custom_id=f"moddy:staffpage:open:{target_id}",
        ))
        self.target_id = target_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: re.Match):
        return cls(int(match["target"]), locale=i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        try:
            bot = interaction.client
            locale = i18n.get_user_locale(interaction)
            if not await can_edit(bot, interaction.user.id, self.target_id):
                await interaction.response.send_message(
                    view=design.permission_denied(locale, _text("denied", locale)),
                    ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            await interaction.followup.send(
                view=await StaffPageCard.build(bot, self.target_id, self.target_id, locale),
                ephemeral=True)
        except Exception as error:  # noqa: BLE001 - funnelled to the error handler
            await report_component_error(interaction, error, type(self).__name__)


class StaffPageButton(ui.DynamicItem[ui.Button], template=_CID_TEMPLATE):
    """Open the form."""

    def __init__(self, target_id: int, modifier_id: int, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=_text("edit", locale)[:80],
            style=discord.ButtonStyle.primary,
            emoji=discord.PartialEmoji.from_str(emojis.EDIT),
            custom_id=f"moddy:staffpage:card:edit:{target_id}:{modifier_id}",
        ))
        self.target_id = target_id
        self.modifier_id = modifier_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: re.Match):
        return cls(int(match["target"]), int(match["modifier"]),
                   locale=i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        # A DynamicItem has no live view: its errors are reported by hand.
        try:
            await self._click(interaction)
        except Exception as error:  # noqa: BLE001 - funnelled to the error handler
            await report_component_error(interaction, error, type(self).__name__)

    async def _click(self, interaction: discord.Interaction):
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        if interaction.user.id != self.modifier_id:
            await interaction.response.send_message(view=create_error_message(
                t("errors.not_your_message.title", locale=locale),
                t("errors.not_your_message.description", locale=locale),
            ), ephemeral=True)
            return
        if not await can_edit(bot, self.modifier_id, self.target_id):
            await interaction.response.send_message(
                view=design.permission_denied(locale, _text("denied", locale)), ephemeral=True)
            return

        user = bot.get_user(self.target_id) or await bot.fetch_user(self.target_id)
        profile = await bot.db.get_staff_profile(self.target_id)
        await interaction.response.send_modal(
            StaffPageModal(user, profile, modifier_id=self.modifier_id, locale=locale))


class StaffPageModal(BaseModal):
    """Everything a member writes on their page."""

    def __init__(self, user: discord.abc.User, profile: Optional[Dict[str, Any]] = None, *,
                 modifier_id: int, locale: str):
        super().__init__(title=_text("modal_title", locale)[:45], timeout=None)
        profile = profile or {}
        self.target_id = user.id
        self.username = user.name.lower()
        self.modifier_id = modifier_id

        self.address = ui.TextInput(
            default=profile.get("slug") or self.username, max_length=32, required=False)
        self.name = ui.TextInput(
            default=profile.get("display_name"), placeholder=user.display_name[:100],
            max_length=rules.MAX_NAME_LENGTH, required=False)
        self.bio = ui.TextInput(
            style=discord.TextStyle.paragraph, default=profile.get("bio"),
            max_length=rules.MAX_BIO_LENGTH, required=False)
        self.links = ui.TextInput(
            style=discord.TextStyle.paragraph,
            default=rules.format_links(profile.get("links") or []) or None,
            placeholder="GitHub | https://github.com/...", max_length=1200, required=False)

        for field, component in (("address", self.address), ("name_field", self.name),
                                 ("bio_field", self.bio), ("links_field", self.links)):
            self.add_item(ui.Label(
                text=_text(f"{field}.label", locale)[:45],
                description=_text(f"{field}.description", locale)[:100],
                component=component,
            ))

    async def on_submit(self, interaction: discord.Interaction):
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        if not await can_edit(bot, self.modifier_id, self.target_id):
            await interaction.response.send_message(
                view=design.permission_denied(locale, _text("denied", locale)), ephemeral=True)
            return
        await interaction.response.defer()

        errors = await save_page(
            bot, self.target_id, self.modifier_id, username=self.username,
            address=self.address.value, name=self.name.value, bio=self.bio.value,
            links=self.links.value)

        await interaction.edit_original_response(
            view=await StaffPageCard.build(bot, self.target_id, self.modifier_id, locale))
        if errors:
            await interaction.followup.send(view=design.warning(
                _text("rejected_title", locale),
                "\n".join(f"- {_text(f'errors.{key}', locale, **params)}"
                          for key, params in errors),
            ), ephemeral=True)


async def save_page(bot, target_id: int, modifier_id: int, *, username: str, address: str,
                    name: str, bio: str, links: str) -> List[Tuple[str, Dict[str, Any]]]:
    """Save every valid field; return what was refused, as i18n keys."""
    current = await bot.db.get_staff_profile(target_id) or {}
    errors: List[Tuple[str, Dict[str, Any]]] = []

    slug = current.get("slug")
    address = address.strip().lower()
    if not address or address == username:
        slug = None
    elif rules.normalize_slug(address) is None:
        errors.append(("slug_invalid", {}))
    elif await _slug_taken(bot, address, target_id):
        errors.append(("slug_taken", {"address": f"`{address}`"}))
    else:
        slug = address

    parsed = rules.parse_links(links)
    kept = parsed.links
    if parsed.rejected:
        errors.append(("link_invalid", {
            "lines": ", ".join(f"`{line[:40].replace('`', '')}`" for line in parsed.rejected)}))
        if not kept:
            kept = current.get("links") or []
    if parsed.too_many:
        errors.append(("too_many_links", {"max": rules.MAX_LINKS}))

    fields = {"display_name": name.strip() or None, "bio": bio.strip() or None, "links": kept,
              "updated_by": modifier_id}
    try:
        await bot.db.save_staff_profile(target_id, slug=slug, **fields)
    except asyncpg.UniqueViolationError:
        # Taken between the check and the write.
        errors.append(("slug_taken", {"address": f"`{slug}`"}))
        await bot.db.save_staff_profile(target_id, slug=current.get("slug"), **fields)
    return errors


@staff_command
class PageCommand(StaffCommand):
    command_type = CommandType.TEAM
    name = "page"
    description = "Edit your page on moddy.app/team."
    defer = True

    async def execute(self, ctx):
        locale = ctx.locale
        uid = ctx.author.id

        if not await can_edit(ctx.bot, uid, uid):
            await ctx.send(view=design.permission_denied(locale, _text("denied", locale)))
            return
        await ctx.send(view=await StaffPageCard.build(ctx.bot, uid, uid, locale))
