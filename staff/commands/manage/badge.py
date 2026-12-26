"""`/manage badge` — the Moddy badges and verification of a user.

Without anything else, it opens a panel whose menu holds every badge: what is
selected is what the user has. Message form also keeps the shortcuts and the
bulk ``import`` (attach a `.json` file or pass inline JSON). Staff badges are
automatic and are not managed here. Verification dates and org lists live in
``users.data.verification`` (not in attributes).
"""

import json
import logging
import re
from datetime import datetime, timezone
from typing import Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView, report_component_error
from staff.framework import (
    CommandType, SlashOption, StaffCommand, badges, design, parse_user_id, staff_command,
)
from utils import emojis, staff_permissions as permissions
from utils.components_v2 import create_error_message
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.staff.manage.badge")

# Menu value -> (attribute, icon of the option), in menu order.
BADGES = {
    "verified": ("VERIFIED", emojis.VERIFIED_BADGE),
    "verified_org": ("VERIFIED_ORG", emojis.VERIFIED_ORG),
    "org_member": ("VERIFIED_ORG_MEMBER", emojis.VERIFIED_ORG_MEMBER),
    "user": ("USER", emojis.USER_BADGE),
    "partner": ("PARTNER", emojis.PARTNER_BADGE),
    "contributor": ("CONTRIBUTOR", emojis.CONTRIBUTOR_BADGE),
    "max": ("PREMIUM", emojis.MAX_BADGE),
    "bughunter": ("BUGHUNTER", emojis.BUGHUNTER_BADGE),
    "manage_legacy": ("MANAGE_LEGACY", emojis.MANAGE_LEGACY_BADGE),
}
# Older attributes that give the same badge: removed with it.
LEGACY_ATTRIBUTES = {"VERIFIED": ("CERTIF",)}
DATED = {"VERIFIED", "VERIFIED_ORG", "VERIFIED_ORG_MEMBER"}

BADGE_ALIASES = {
    "v": "VERIFIED", "org": "VERIFIED_ORG", "vo": "VERIFIED_ORG",
    "member": "VERIFIED_ORG_MEMBER", "m": "VERIFIED_ORG_MEMBER",
    "premium": "PREMIUM", "legacy": "MANAGE_LEGACY",
    **{value: attribute for value, (attribute, _) in BADGES.items()},
    **{attribute.lower(): attribute for attribute, _ in BADGES.values()},
}
REMOVE_WORDS = {"rm", "remove", "del", "delete"}
USAGE = "m.badge <@user> [badge] [orgs]  ·  m.badge <@user> rm <badge>"

_KEY = "staff.manage.badge"
_CID = r"(?P<target>\d{1,20}):(?P<modifier>\d{1,20})"


def _text(key: str, locale: str, **kwargs) -> str:
    return t(f"{_KEY}.{key}", locale=locale, **kwargs)


def held_badges(attributes: dict) -> list:
    """Menu values of the badges these attributes give."""
    return [value for value, (attribute, _) in BADGES.items()
            if any(attributes.get(name)
                   for name in (attribute, *LEGACY_ATTRIBUTES.get(attribute, ())))]


async def _apply_set(db, uid, attr_key, modifier, orgs):
    await db.set_attribute("user", uid, attr_key, True, modifier, f"Badge {attr_key} set via badge command")
    if attr_key in DATED:
        now_ts = int(datetime.now(timezone.utc).timestamp())
        await db.update_user_data(uid, f"verification.{attr_key}.date", now_ts)
    if attr_key == "VERIFIED_ORG_MEMBER" and orgs:
        merged = await _member_orgs(db, uid)
        merged += [org for org in orgs if org not in merged]
        await db.update_user_data(uid, "verification.VERIFIED_ORG_MEMBER.orgs", merged)
        return merged
    return None


async def _apply_remove(db, uid, attr_key, modifier):
    for name in (attr_key, *LEGACY_ATTRIBUTES.get(attr_key, ())):
        await db.set_attribute("user", uid, name, False, modifier, f"Badge {name} removed via badge command")
    if attr_key in DATED:
        await db.update_user_data(uid, f"verification.{attr_key}.date", None)
    if attr_key == "VERIFIED_ORG_MEMBER":
        await db.update_user_data(uid, "verification.VERIFIED_ORG_MEMBER.orgs", None)


async def _member_orgs(db, uid) -> list:
    _, verification = await _records(db, uid)
    orgs = (verification.get("VERIFIED_ORG_MEMBER") or {}).get("orgs")
    return list(orgs) if isinstance(orgs, list) else []


async def _records(db, uid):
    data = await db.get_user(uid) or {}
    return data.get("attributes") or {}, (data.get("data") or {}).get("verification") or {}


async def apply_selection(db, uid: int, selected: list, modifier: int) -> None:
    """Give the selected badges and take the others back, touching only what changes."""
    attributes, _ = await _records(db, uid)
    held = set(held_badges(attributes))
    for value, (attribute, _icon) in BADGES.items():
        if value in selected and value not in held:
            await _apply_set(db, uid, attribute, modifier, [])
        elif value not in selected and value in held:
            await _apply_remove(db, uid, attribute, modifier)


async def can_manage(bot, user_id: int) -> bool:
    """The command's own rights, checked again on every click."""
    allowed, _ = await permissions.staff_permissions.check_command_permission(
        user_id, CommandType.MANAGEMENT, "badge")
    return allowed and await permissions.has_staff_node(bot, user_id, "badge_manage")


class BadgePanel(BaseView):
    """The badges of one user, picked in a menu.

    Persistent: yes (DynamicItems). Auth: whoever opened the panel, and their
    right to manage badges is checked again on every click.
    """

    __persistent__ = True

    def __init__(self, user: Optional[discord.abc.User] = None,
                 attributes: Optional[dict] = None, verification: Optional[dict] = None, *,
                 modifier_id: int = 0, locale: str = "en-US"):
        super().__init__()
        if user is None:
            return
        attributes, verification = attributes or {}, verification or {}
        held = held_badges(attributes)
        name, _orgs, _tier = badges.render_name(user, attributes, verification)

        container = design.make_container("primary")
        container.add_item(ui.TextDisplay(
            design.title_line(emojis.MANAGE_USER, _text("panel_title", locale))))
        container.add_item(ui.TextDisplay(f"{name} `{user.id}`\n-# {_text('panel_hint', locale)}"))
        row = ui.ActionRow()
        row.add_item(BadgeSelect(user.id, modifier_id, held=held, locale=locale))
        container.add_item(row)

        if "org_member" in held:
            orgs = (verification.get("VERIFIED_ORG_MEMBER") or {}).get("orgs") or []
            listed = ", ".join(f"`{org}`" for org in orgs) or _text("no_org", locale)
            container.add_item(ui.Section(
                ui.TextDisplay(f"**{_text('orgs_label', locale)}**\n{listed}"),
                accessory=BadgeOrgsButton(user.id, modifier_id, locale=locale)))
        self.add_item(container)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(BadgeSelect, BadgeOrgsButton)

    @classmethod
    async def build(cls, bot, target_id: int, modifier_id: int, locale: str) -> "BadgePanel":
        user = bot.get_user(target_id) or await bot.fetch_user(target_id)
        attributes, verification = await _records(bot.db, target_id)
        return cls(user, attributes, verification, modifier_id=modifier_id, locale=locale)


async def _refuse(interaction: discord.Interaction, modifier_id: int) -> bool:
    """Answer and return True when this click is not allowed."""
    locale = i18n.get_user_locale(interaction)
    if interaction.user.id != modifier_id:
        view = create_error_message(
            t("errors.not_your_message.title", locale=locale),
            t("errors.not_your_message.description", locale=locale))
    elif not await can_manage(interaction.client, modifier_id):
        view = design.permission_denied(locale)
    else:
        return False
    await interaction.response.send_message(view=view, ephemeral=True)
    return True


class BadgeSelect(ui.DynamicItem[ui.Select], template=rf"moddy:staffbadge:panel:select:{_CID}"):
    """Every badge; the selection is what the user has."""

    def __init__(self, target_id: int, modifier_id: int, *, held: Optional[list] = None,
                 locale: str = "en-US"):
        super().__init__(ui.Select(
            custom_id=f"moddy:staffbadge:panel:select:{target_id}:{modifier_id}",
            placeholder=_text("placeholder", locale)[:150],
            min_values=0,
            max_values=len(BADGES),
            options=[discord.SelectOption(
                label=_text(f"names.{value}", locale)[:100], value=value,
                emoji=discord.PartialEmoji.from_str(icon), default=value in (held or []),
            ) for value, (_attribute, icon) in BADGES.items()],
        ))
        self.target_id = target_id
        self.modifier_id = modifier_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select,
                             match: re.Match):
        return cls(int(match["target"]), int(match["modifier"]),
                   locale=i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        # A DynamicItem has no live view: its errors are reported by hand.
        try:
            if await _refuse(interaction, self.modifier_id):
                return
            await interaction.response.defer()
            bot = interaction.client
            await apply_selection(bot.db, self.target_id, self.item.values, self.modifier_id)
            await interaction.edit_original_response(view=await BadgePanel.build(
                bot, self.target_id, self.modifier_id, i18n.get_user_locale(interaction)))
        except Exception as error:  # noqa: BLE001 - funnelled to the error handler
            await report_component_error(interaction, error, type(self).__name__)


class BadgeOrgsButton(ui.DynamicItem[ui.Button], template=rf"moddy:staffbadge:panel:orgs:{_CID}"):
    """Edit the organisations of a verified member."""

    def __init__(self, target_id: int, modifier_id: int, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=_text("orgs_button", locale)[:80],
            style=discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(emojis.EDIT),
            custom_id=f"moddy:staffbadge:panel:orgs:{target_id}:{modifier_id}",
        ))
        self.target_id = target_id
        self.modifier_id = modifier_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: re.Match):
        return cls(int(match["target"]), int(match["modifier"]),
                   locale=i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        try:
            if await _refuse(interaction, self.modifier_id):
                return
            orgs = await _member_orgs(interaction.client.db, self.target_id)
            await interaction.response.send_modal(BadgeOrgsModal(
                self.target_id, self.modifier_id, orgs,
                locale=i18n.get_user_locale(interaction)))
        except Exception as error:  # noqa: BLE001 - funnelled to the error handler
            await report_component_error(interaction, error, type(self).__name__)


class BadgeOrgsModal(BaseModal):
    def __init__(self, target_id: int, modifier_id: int, orgs: list, *, locale: str):
        super().__init__(title=_text("orgs_label", locale)[:45], timeout=None)
        self.target_id = target_id
        self.modifier_id = modifier_id
        self.orgs = ui.TextInput(default=", ".join(orgs) or None, max_length=400, required=False)
        self.add_item(ui.Label(
            text=_text("orgs_label", locale)[:45],
            description=_text("orgs_description", locale)[:100],
            component=self.orgs))

    async def on_submit(self, interaction: discord.Interaction):
        if await _refuse(interaction, self.modifier_id):
            return
        await interaction.response.defer()
        bot = interaction.client
        orgs = list(dict.fromkeys(o.strip() for o in self.orgs.value.split(",") if o.strip()))
        await bot.db.update_user_data(
            self.target_id, "verification.VERIFIED_ORG_MEMBER.orgs", orgs or None)
        await interaction.edit_original_response(view=await BadgePanel.build(
            bot, self.target_id, self.modifier_id, i18n.get_user_locale(interaction)))


@staff_command
class BadgeCommand(StaffCommand):
    command_type = CommandType.MANAGEMENT
    name = "badge"
    permission = "badge_manage"
    description = "Manage a user's badges."
    options = [SlashOption("user", "user", "Target user.", required=True)]

    async def execute(self, ctx):
        # Message bulk import: `m.badge import [json]` (or attach a .json file).
        if not ctx.is_slash:
            tokens = (ctx.raw_args or "").split()
            if tokens and tokens[0].lower() == "import":
                await self._import(ctx, tokens[1:])
                return
            await self._message_single(ctx, tokens)
            return

        await self._panel(ctx, ctx.opt("user").id)

    async def _panel(self, ctx, target_id: int):
        await ctx.send(view=await BadgePanel.build(ctx.bot, target_id, ctx.author.id, ctx.locale))

    # --- message single user ----------------------------------------------

    async def _message_single(self, ctx, tokens):
        db = ctx.bot.db
        locale = ctx.locale

        target_id = None
        for mention in ctx.message.mentions:
            if mention.id != ctx.bot.user.id:
                target_id = mention.id
                break
        if target_id is None and tokens:
            target_id = parse_user_id(tokens[0])
        if tokens and re.match(r"<@!?\d+>", tokens[0]) or (tokens and parse_user_id(tokens[0]) is not None):
            tokens = tokens[1:]

        if not target_id:
            await ctx.send(view=design.invalid_usage(locale, USAGE))
            return
        if not tokens:
            await self._panel(ctx, target_id)
            return

        action = tokens[0].lower()
        try:
            user = await ctx.bot.fetch_user(target_id)
            mention = user.mention
        except Exception:
            mention = f"<@{target_id}>"

        if action in REMOVE_WORDS:
            if len(tokens) < 2 or tokens[1].lower() not in BADGE_ALIASES:
                await ctx.send(view=design.invalid_usage(locale, USAGE))
                return
            attr_key = BADGE_ALIASES[tokens[1].lower()]
            await _apply_remove(db, target_id, attr_key, ctx.author.id)
            await ctx.send(view=design.success(
                t("staff.manage.badge.removed_title", locale=locale),
                t("staff.manage.badge.removed", locale=locale, badge_key=f"`{attr_key}`", user=mention),
            ))
            return

        if action not in BADGE_ALIASES:
            await ctx.send(view=design.invalid_usage(locale, USAGE))
            return

        attr_key = BADGE_ALIASES[action]
        orgs = [o.strip() for o in " ".join(tokens[1:]).split(",") if o.strip()]
        merged = await _apply_set(db, target_id, attr_key, ctx.author.id, orgs)
        desc = t("staff.manage.badge.assigned", locale=locale, badge_key=f"`{attr_key}`", user=mention)
        if merged:
            desc += "\n" + t("staff.manage.badge.orgs", locale=locale, orgs=", ".join(f"**{o}**" for o in merged))
        await ctx.send(view=design.success(t("staff.manage.badge.assigned_title", locale=locale), desc))

    # --- bulk import (message only) ---------------------------------------

    async def _import(self, ctx, extra_tokens):
        db = ctx.bot.db
        locale = ctx.locale

        raw_json = None
        for attachment in ctx.message.attachments:
            if attachment.filename.endswith(".json") or (attachment.content_type and "json" in attachment.content_type):
                try:
                    raw_json = (await attachment.read()).decode("utf-8")
                    break
                except Exception as exc:
                    await ctx.send(view=design.error(t("staff.manage.badge.import_fail_title", locale=locale), f"`{exc}`"))
                    return
        if raw_json is None and extra_tokens:
            raw_json = " ".join(extra_tokens)
        if not raw_json:
            await ctx.send(view=design.invalid_usage(locale, "m.badge import [json]  (or attach a .json file)"))
            return

        try:
            entries = json.loads(raw_json)
            assert isinstance(entries, list)
        except Exception:
            await ctx.send(view=design.error(
                t("staff.manage.badge.import_fail_title", locale=locale),
                t("staff.manage.badge.import_bad_json", locale=locale),
            ))
            return

        ok, errs = [], []
        for i, entry in enumerate(entries):
            if not isinstance(entry, dict):
                errs.append(f"#{i + 1}: not an object")
                continue
            try:
                uid = int(str(entry.get("user_id", "")).strip())
            except ValueError:
                errs.append(f"#{i + 1}: invalid user_id")
                continue
            attr_key = BADGE_ALIASES.get(str(entry.get("badge", "")).lower())
            if not attr_key:
                errs.append(f"`{uid}`: unknown badge")
                continue
            try:
                if str(entry.get("action", "set")).lower() == "remove":
                    await _apply_remove(db, uid, attr_key, ctx.author.id)
                    ok.append(f"`{uid}` — removed `{attr_key}`")
                else:
                    orgs = entry.get("orgs", [])
                    orgs = orgs if isinstance(orgs, list) else ([str(orgs)] if orgs else [])
                    if entry.get("replace_orgs") and attr_key == "VERIFIED_ORG_MEMBER":
                        await db.set_attribute("user", uid, attr_key, True, ctx.author.id, "Badge import")
                        await db.update_user_data(uid, "verification.VERIFIED_ORG_MEMBER.orgs", orgs)
                        await db.update_user_data(uid, f"verification.{attr_key}.date", int(datetime.now(timezone.utc).timestamp()))
                    else:
                        await _apply_set(db, uid, attr_key, ctx.author.id, orgs)
                    ok.append(f"`{uid}` — set `{attr_key}`")
            except Exception as exc:
                errs.append(f"`{uid}`: {exc}")

        lines = [f"**{t('staff.manage.badge.import_summary', locale=locale, ok=len(ok), err=len(errs))}**"]
        if ok:
            lines.append("\n".join(f"{emojis.DONE} {r}" for r in ok[:25]))
        if errs:
            lines.append("\n".join(f"{emojis.ERROR} {r}" for r in errs[:15]))
        view = (design.warning if errs else design.success)(
            t("staff.manage.badge.import_title", locale=locale), "\n".join(lines))
        await ctx.send(view=view)
