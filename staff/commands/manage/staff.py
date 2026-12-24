"""One member of the team: their roles, and what a Developer may run.

Opened from ``/staff team`` or from a user's card. Two controls at most:

- the roles. Each one opens a fixed set of things
  (``utils/staff_role_permissions.py``), so choosing it is all there is to do;
- for a Developer, the ``/dev`` commands picked for that person.

A change applies at once. HIGH-PRIVILEGE VIEW: every click reads again, from
the database, that the person clicking may edit this member and give (or take)
the roles that change.
"""

import logging
import re
from typing import List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from services.staff_events import (
    notify_staff_change, EVENT_RANKED, EVENT_UNRANKED, EVENT_UPDATED,
)
from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType
from staff.framework import badges, cards
from utils import emojis
from utils import staff_permissions as _perms_module
from utils.errors import NotYours
from utils.i18n import i18n, t
from utils.staff_permissions import StaffRole
from utils.staff_role_permissions import (
    DEVELOPER_PERMISSIONS, SENSITIVE_DEVELOPER_PERMISSIONS,
    get_permission_label, get_role_display_name, get_role_summary,
)

logger = logging.getLogger("moddy.staff.manage.staff")

#: Roles given from the panel. Admin is not one: it is read from Discord.
ASSIGNABLE_ROLES = [role for role in StaffRole if role is not StaffRole.ADMIN]

# Both ids are encoded: whose record is edited, and who opened the panel.
# One template per class, never overlapping (docs/guides/PERSISTENT_VIEWS.md).
_CID_ROLES_TEMPLATE = r"moddy:staffpanel:roles:(?P<target>\d{1,20}):(?P<modifier>\d{1,20})"
_CID_DEV_TEMPLATE = r"moddy:staffpanel:dev:(?P<target>\d{1,20}):(?P<modifier>\d{1,20})"


def _permissions():
    return _perms_module.staff_permissions


def _guarded(callback):
    """Dynamic items have no live view, so no ``BaseView.on_error``."""
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001 — funnel everything to the handler
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


async def grantable_roles(modifier_id: int) -> List[StaffRole]:
    """The roles this person may give or take."""
    return [role for role in ASSIGNABLE_ROLES
            if await _permissions().can_assign_role(modifier_id, role)]


async def build_panel(bot, target: discord.abc.User, modifier_id: int, locale: str) -> BaseView:
    """The panel, from what is stored now."""
    record = await bot.db.get_staff_permissions(target.id)
    return StaffManagerPanel(
        target=target, modifier_id=modifier_id, locale=locale,
        roles=[StaffRole(role) for role in record["roles"]],
        developer_nodes=(record.get("role_permissions") or {}).get(StaffRole.DEVELOPER.value) or [],
        grantable=await grantable_roles(modifier_id),
        editable=await _permissions().can_modify_user(modifier_id, target.id),
        is_admin=_permissions().is_admin(target.id),
        since=record.get("created_at") if record["roles"] else None,
    )


class StaffManagerPanel(BaseView):
    """Roles of one member. Persistent: yes. Auth: whoever opened it, still
    allowed to edit this member (checked on every click)."""

    __persistent__ = True

    def __init__(self, *, target: Optional[discord.abc.User] = None, modifier_id: int = 0,
                 locale: str = "en-US", roles: Optional[List[StaffRole]] = None,
                 developer_nodes: Optional[List[str]] = None,
                 grantable: Optional[List[StaffRole]] = None, editable: bool = True,
                 is_admin: bool = False, since=None):
        super().__init__()  # timeout=None
        roles, grantable = roles or [], grantable or []
        container = design.make_container("primary")
        self.add_item(container)
        if target is None:  # registration shell, never sent
            container.add_item(ui.TextDisplay("—"))
            return

        lines = [design.title_line(emojis.MODDYTEAM_BADGE, t("staff.manage.staff.title", locale=locale)),
                 f"{target.mention} (`{target.id}`)"]
        if since:
            lines.append(f"-# {t('staff.team.user.staff_since', locale=locale)} "
                         f"<t:{int(since.timestamp())}:D>")
        container.add_item(ui.TextDisplay("\n".join(lines)))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        if is_admin:
            admin = StaffRole.ADMIN.value
            container.add_item(ui.TextDisplay(
                f"{badges.role_badge(admin)} **{get_role_display_name(admin, locale)}**\n"
                f"-# {t('staff.manage.staff.admin_hint', locale=locale)}"))
            return

        held = [f"{badges.role_badge(r.value)} **{get_role_display_name(r.value, locale)}**\n"
                f"-# {get_role_summary(r.value, locale)}" for r in roles]
        container.add_item(ui.TextDisplay(
            "\n".join(held) or f"-# {t('staff.manage.staff.no_role', locale=locale)}"))
        if not editable:
            container.add_item(ui.TextDisplay(f"-# {t('staff.manage.hierarchy', locale=locale)}"))
            return

        container.add_item(ui.ActionRow(StaffPanelRolesSelect(
            target.id, modifier_id, locale=locale, roles=roles, grantable=grantable)))
        container.add_item(ui.TextDisplay(f"-# {t('staff.manage.staff.applies', locale=locale)}"))

        if StaffRole.DEVELOPER in roles and StaffRole.DEVELOPER in grantable:
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(ui.TextDisplay(
                f"**{t('staff.manage.staff.dev', locale=locale)}**\n"
                f"-# {t('staff.manage.staff.dev_hint', locale=locale)}\n"
                f"{emojis.WARNING} {t('staff.manage.staff.dev_warning', locale=locale)}"))
            container.add_item(ui.ActionRow(StaffPanelDeveloperSelect(
                target.id, modifier_id, locale=locale, granted=developer_nodes)))

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: the person who opened the panel (encoded), whose right
        to edit this member is read again on every click."""
        bot.add_dynamic_items(StaffPanelRolesSelect, StaffPanelDeveloperSelect)


async def _refuse(interaction: discord.Interaction, locale: str, text: str) -> None:
    await interaction.response.send_message(
        view=design.permission_denied(locale, text), ephemeral=True)


async def _allowed_to_edit(interaction: discord.Interaction, modifier_id: int, target_id: int,
                           locale: str) -> bool:
    if interaction.user.id != modifier_id:
        raise NotYours()
    if await _permissions().can_modify_user(modifier_id, target_id):
        return True
    await _refuse(interaction, locale, t("staff.manage.hierarchy", locale=locale))
    return False


async def _redraw(interaction: discord.Interaction, target_id: int, locale: str) -> None:
    """Show what is stored now, keeping the buttons under the panel."""
    bot = interaction.client
    target = bot.get_user(target_id) or await bot.fetch_user(target_id)
    view = await build_panel(bot, target, interaction.user.id, locale)
    router = getattr(bot, "staff_router", None)
    if router is not None:
        access = await router.load_access(interaction.user.id)
        for row in cards.card_rows(router, access, "member", str(target_id), interaction.user.id,
                                   locale, interaction.guild_id,
                                   await removable(bot, interaction.user.id, target_id)):
            view.add_item(row)
    await interaction.response.edit_message(view=view)


async def removable(bot, modifier_id: int, target_id: int) -> tuple:
    """What to hide under the panel: "Remove", unless there is somebody to remove."""
    record = await bot.db.get_staff_permissions(target_id)
    if record["roles"] and not _permissions().is_admin(target_id) \
            and await _permissions().can_modify_user(modifier_id, target_id):
        return ()
    return ("member_remove",)


class StaffPanelRolesSelect(ui.DynamicItem[ui.Select], template=_CID_ROLES_TEMPLATE):
    """The roles of the member. No role left = out of the team."""

    def __init__(self, target_id: int, modifier_id: int, *, locale: str = "en-US",
                 roles: Optional[List[StaffRole]] = None,
                 grantable: Optional[List[StaffRole]] = None):
        shown = grantable or ASSIGNABLE_ROLES
        super().__init__(ui.Select(
            placeholder=t("staff.manage.staff.roles_placeholder", locale=locale),
            min_values=0, max_values=len(shown),
            options=[discord.SelectOption(
                label=get_role_display_name(role.value, locale), value=role.value,
                description=get_role_summary(role.value, locale)[:100],
                emoji=discord.PartialEmoji.from_str(badges.role_badge(role.value)),
                default=role in (roles or []),
            ) for role in shown],
            custom_id=f"moddy:staffpanel:roles:{target_id}:{modifier_id}",
        ))
        self.target_id, self.modifier_id = target_id, modifier_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select, match: re.Match):
        return cls(int(match["target"]), int(match["modifier"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        if not await _allowed_to_edit(interaction, self.modifier_id, self.target_id, locale):
            return
        bot, db = interaction.client, interaction.client.db
        wanted = {StaffRole(value) for value in (interaction.data or {}).get("values") or []
                  if value in {r.value for r in ASSIGNABLE_ROLES}}
        stored = await db.get_staff_permissions(self.target_id)
        before = {StaffRole(role) for role in stored["roles"]}

        # Giving and taking ask for the same right, or a Manager could strip a
        # role they are not allowed to hand out.
        refused = [role for role in wanted ^ before
                   if not await _permissions().can_assign_role(self.modifier_id, role)]
        if refused:
            await _refuse(interaction, locale, t(
                "staff.manage.staff.cannot_assign", locale=locale,
                roles=", ".join(get_role_display_name(r.value, locale) for r in refused)))
            return

        if not wanted:
            await db.remove_staff_permissions(self.target_id)
            await db.set_attribute("user", self.target_id, "TEAM", False, self.modifier_id,
                                   "All roles removed from the staff panel")
            await notify_staff_change(bot, self.target_id, event=EVENT_UNRANKED)
        elif wanted != before:
            values = [role.value for role in ASSIGNABLE_ROLES if role in wanted]
            if StaffRole.DEVELOPER in before - wanted:
                # Given back one day, the role starts from nothing.
                await db.set_role_permissions(
                    self.target_id, StaffRole.DEVELOPER.value, [], self.modifier_id)
            await db.set_staff_roles(self.target_id, values, self.modifier_id)
            await notify_staff_change(
                bot, self.target_id, event=EVENT_UPDATED if before else EVENT_RANKED, roles=values)
        logger.info("Staff %s set the roles of %s to %s", self.modifier_id, self.target_id,
                    sorted(role.value for role in wanted))
        await _redraw(interaction, self.target_id, locale)


class StaffPanelDeveloperSelect(ui.DynamicItem[ui.Select], template=_CID_DEV_TEMPLATE):
    """The ``/dev`` commands of a Developer. Admins only."""

    def __init__(self, target_id: int, modifier_id: int, *, locale: str = "en-US",
                 granted: Optional[List[str]] = None):
        super().__init__(ui.Select(
            placeholder=t("staff.manage.staff.dev_placeholder", locale=locale),
            min_values=0, max_values=len(DEVELOPER_PERMISSIONS),
            options=[discord.SelectOption(
                label=f"/dev {node.removeprefix('dev_')}", value=node,
                description=get_permission_label(node, locale)[:100],
                emoji=discord.PartialEmoji.from_str(emojis.WARNING)
                if node in SENSITIVE_DEVELOPER_PERMISSIONS else None,
                default=node in (granted or []),
            ) for node in DEVELOPER_PERMISSIONS],
            custom_id=f"moddy:staffpanel:dev:{target_id}:{modifier_id}",
        ))
        self.target_id, self.modifier_id = target_id, modifier_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select, match: re.Match):
        return cls(int(match["target"]), int(match["modifier"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        if not await _allowed_to_edit(interaction, self.modifier_id, self.target_id, locale):
            return
        developer = StaffRole.DEVELOPER
        if not await _permissions().can_assign_role(self.modifier_id, developer):
            await _refuse(interaction, locale, t(
                "staff.manage.staff.cannot_assign", locale=locale,
                roles=get_role_display_name(developer.value, locale)))
            return
        db = interaction.client.db
        if developer.value in (await db.get_staff_permissions(self.target_id))["roles"]:
            picked = set((interaction.data or {}).get("values") or [])
            nodes = [node for node in DEVELOPER_PERMISSIONS if node in picked]
            await db.set_role_permissions(self.target_id, developer.value, nodes, self.modifier_id)
            logger.info("Staff %s set the developer commands of %s to %s",
                        self.modifier_id, self.target_id, nodes)
        await _redraw(interaction, self.target_id, locale)


@staff_command
class StaffMemberCommand(StaffCommand):
    command_type = CommandType.MANAGEMENT
    name = "staff"
    description = "Roles of one member of the team."
    defer = True
    options = [SlashOption("user", "user", "Who.", required=True)]

    async def execute(self, ctx):
        user, locale = ctx.opt("user"), ctx.locale
        if user.bot:
            await ctx.send(view=design.error(
                t("staff.manage.staff.bot_title", locale=locale),
                t("staff.manage.staff.bot", locale=locale)))
            return
        view = await build_panel(ctx.bot, user, ctx.author.id, locale)
        await ctx.send(view=cards.attach(
            ctx, view, "member", user.id, hidden=await removable(ctx.bot, ctx.author.id, user.id)))
