"""One member of the team: their roles, and what each one lets them do.

Opened from ``/team members`` or from a user's card:

- the roles;
- under each role that has permissions, a menu of what this person may do with
  it (``utils/staff_role_permissions.py``). A department role starts with all of
  its permissions ticked, a Developer with none. A Manager has nothing to pick.

A change applies at once. HIGH-PRIVILEGE VIEW: every click reads again, from
the database, that the person clicking may edit this member and give (or take)
what changes.
"""

import logging
import re
from typing import List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from utils.background import spawn
from utils.staff_welcome import welcome_staff_member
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
from utils.staff_badges import team_badge
from utils.staff_role_permissions import (
    ROLE_PERMISSIONS_MAP, SENSITIVE_DEVELOPER_PERMISSIONS, default_permissions,
    get_permission_label, get_role_display_name, get_role_summary,
)

logger = logging.getLogger("moddy.staff.manage.staff")

#: Roles given from the panel. Admin is not one: it is read from Discord.
ASSIGNABLE_ROLES = [role for role in StaffRole if role is not StaffRole.ADMIN]

# Both ids are encoded: whose record is edited, and who opened the panel.
# One template per class, never overlapping (docs/guides/PERSISTENT_VIEWS.md).
_CID_ROLES_TEMPLATE = r"moddy:staffpanel:roles:(?P<target>\d{1,20}):(?P<modifier>\d{1,20})"
_CID_SCOPE_TEMPLATE = r"moddy:staffpanel:scope:(?P<target>\d{1,20}):(?P<modifier>\d{1,20})"
_CID_PERMS_TEMPLATE = (r"moddy:staffpanel:perms:(?P<target>\d{1,20}):(?P<modifier>\d{1,20})"
                       r":(?P<role>[A-Za-z_]{1,30})")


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


def configurable(roles: List[StaffRole]) -> List[StaffRole]:
    """The roles held that have permissions to pick."""
    return [role for role in ASSIGNABLE_ROLES
            if role in roles and role.value in ROLE_PERMISSIONS_MAP]


async def build_panel(bot, target: discord.abc.User, modifier_id: int, locale: str,
                      scope: Optional[StaffRole] = None) -> BaseView:
    """The panel, from what is stored now."""
    record = await bot.db.get_staff_permissions(target.id)
    return StaffManagerPanel(
        target=target, modifier_id=modifier_id, locale=locale, scope=scope,
        roles=[StaffRole(role) for role in record["roles"]],
        picks=record.get("role_permissions") or {},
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
                 picks: Optional[dict] = None,
                 grantable: Optional[List[StaffRole]] = None, editable: bool = True,
                 scope: Optional[StaffRole] = None,
                 is_admin: bool = False, since=None):
        super().__init__()  # timeout=None
        roles, grantable, picks = roles or [], grantable or [], picks or {}
        container = design.make_container("primary")
        self.add_item(container)
        if target is None:  # registration shell, never sent
            container.add_item(ui.TextDisplay("—"))
            return

        lines = [design.title_line(team_badge(), t("staff.manage.staff.title", locale=locale)),
                 f"{target.mention} (`{target.id}`)",
                 f"-# {t('staff.manage.staff.subtitle', locale=locale)}"]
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

        if not roles:
            container.add_item(ui.TextDisplay(f"-# {t('staff.manage.staff.no_role', locale=locale)}"))
        if not editable:
            if roles:
                container.add_item(ui.TextDisplay("\n".join(_role_line(r, locale) for r in roles)))
            container.add_item(ui.TextDisplay(f"-# {t('staff.manage.hierarchy', locale=locale)}"))
            return

        container.add_item(ui.TextDisplay(
            f"**{t('staff.manage.staff.roles', locale=locale)}**\n"
            f"-# {t('staff.manage.staff.roles_hint', locale=locale)}"))
        container.add_item(ui.ActionRow(StaffPanelRolesSelect(
            target.id, modifier_id, locale=locale, roles=roles, grantable=grantable)))

        # One role at a time: pick it, then what it may do.
        scopes = configurable(roles)
        if not scopes:
            for role in roles:
                if role is StaffRole.MANAGER:
                    container.add_item(ui.TextDisplay(_role_line(role, locale)))
            return
        scope = scope if scope in scopes else scopes[0]

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(
            f"**{t('staff.manage.staff.perms', locale=locale)}**\n"
            f"-# {t('staff.manage.staff.perms_hint', locale=locale)}"))
        container.add_item(ui.ActionRow(StaffPanelScopeSelect(
            target.id, modifier_id, locale=locale, scopes=scopes, scope=scope)))

        if scope not in grantable:
            held = [get_permission_label(node, locale)
                    for node in ROLE_PERMISSIONS_MAP[scope.value] if node in picks.get(scope.value, [])]
            container.add_item(ui.TextDisplay(
                ", ".join(held) or t("staff.manage.staff.no_permission", locale=locale)))
            return
        if scope is StaffRole.DEV:
            container.add_item(ui.TextDisplay(
                f"{emojis.WARNING} {t('staff.manage.staff.dev_warning', locale=locale)}"))
        container.add_item(ui.ActionRow(StaffPanelPermsSelect(
            target.id, modifier_id, scope.value, locale=locale,
            granted=picks.get(scope.value))))

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: the person who opened the panel (encoded), whose right
        to edit this member is read again on every click."""
        bot.add_dynamic_items(StaffPanelRolesSelect, StaffPanelScopeSelect,
                              StaffPanelPermsSelect)


def _role_line(role: StaffRole, locale: str) -> str:
    return (f"{badges.role_badge(role.value)} **{get_role_display_name(role.value, locale)}**\n"
            f"-# {get_role_summary(role.value, locale)}")


def _emoji(value: str) -> Optional[discord.PartialEmoji]:
    """``None`` while the badges are not uploaded yet."""
    return discord.PartialEmoji.from_str(value) if value else None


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


async def _redraw(interaction: discord.Interaction, target_id: int, locale: str,
                  scope: Optional[StaffRole] = None) -> None:
    """Show what is stored now, keeping the buttons under the panel."""
    bot = interaction.client
    target = bot.get_user(target_id) or await bot.fetch_user(target_id)
    view = await build_panel(bot, target, interaction.user.id, locale, scope)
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
                emoji=_emoji(badges.role_badge(role.value)),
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
            # A role given back one day starts over.
            for role in before - wanted:
                if role.value in ROLE_PERMISSIONS_MAP:
                    await db.set_role_permissions(self.target_id, role.value, [], self.modifier_id)
            await db.set_staff_roles(self.target_id, values, self.modifier_id)
            for role in wanted - before:
                if role.value in ROLE_PERMISSIONS_MAP:
                    await db.set_role_permissions(
                        self.target_id, role.value, default_permissions(role.value), self.modifier_id)
            await notify_staff_change(
                bot, self.target_id, event=EVENT_UPDATED if before else EVENT_RANKED, roles=values)
            if not before:
                spawn(welcome_staff_member(bot, self.target_id, values, self.modifier_id),
                      name="staff-welcome")
        logger.info("Staff %s set the roles of %s to %s", self.modifier_id, self.target_id,
                    sorted(role.value for role in wanted))
        # A role just given opens on its permissions.
        added = configurable(list(wanted - before))
        await _redraw(interaction, self.target_id, locale, added[0] if added else None)


class StaffPanelScopeSelect(ui.DynamicItem[ui.Select], template=_CID_SCOPE_TEMPLATE):
    """Which role's permissions the select below edits."""

    def __init__(self, target_id: int, modifier_id: int, *, locale: str = "en-US",
                 scopes: Optional[List[StaffRole]] = None, scope: Optional[StaffRole] = None):
        super().__init__(ui.Select(
            placeholder=t("staff.manage.staff.scope_placeholder", locale=locale),
            options=[discord.SelectOption(
                label=get_role_display_name(role.value, locale), value=role.value,
                emoji=_emoji(badges.role_badge(role.value)), default=role is scope,
            ) for role in scopes or []] or [discord.SelectOption(label="—", value="none")],
            custom_id=f"moddy:staffpanel:scope:{target_id}:{modifier_id}",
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
        values = (interaction.data or {}).get("values") or []
        scope = next((r for r in ASSIGNABLE_ROLES if r.value in values), None)
        await _redraw(interaction, self.target_id, locale, scope)


class StaffPanelPermsSelect(ui.DynamicItem[ui.Select], template=_CID_PERMS_TEMPLATE):
    """What the member may do with one of their roles."""

    def __init__(self, target_id: int, modifier_id: int, role: str, *, locale: str = "en-US",
                 granted: Optional[List[str]] = None):
        nodes = ROLE_PERMISSIONS_MAP.get(role, [])
        super().__init__(ui.Select(
            placeholder=t("staff.manage.staff.perms_placeholder", locale=locale,
                          role=get_role_display_name(role, locale))[:150],
            min_values=0, max_values=max(len(nodes), 1),
            options=[discord.SelectOption(
                label=get_permission_label(node, locale)[:100], value=node,
                emoji=_emoji(emojis.WARNING) if node in SENSITIVE_DEVELOPER_PERMISSIONS else None,
                default=node in (granted or []),
            ) for node in nodes] or [discord.SelectOption(label="—", value="none")],
            custom_id=f"moddy:staffpanel:perms:{target_id}:{modifier_id}:{role}",
        ))
        self.target_id, self.modifier_id, self.role = target_id, modifier_id, role

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select, match: re.Match):
        return cls(int(match["target"]), int(match["modifier"]), match["role"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        if not await _allowed_to_edit(interaction, self.modifier_id, self.target_id, locale):
            return
        if self.role not in ROLE_PERMISSIONS_MAP \
                or not await _permissions().can_assign_role(self.modifier_id, StaffRole(self.role)):
            await _refuse(interaction, locale, t(
                "staff.manage.staff.cannot_assign", locale=locale,
                roles=get_role_display_name(self.role, locale)))
            return
        db = interaction.client.db
        if self.role in (await db.get_staff_permissions(self.target_id))["roles"]:
            picked = set((interaction.data or {}).get("values") or [])
            nodes = [node for node in ROLE_PERMISSIONS_MAP[self.role] if node in picked]
            await db.set_role_permissions(self.target_id, self.role, nodes, self.modifier_id)
            await notify_staff_change(interaction.client, self.target_id, event=EVENT_UPDATED)
            logger.info("Staff %s set the %s permissions of %s to %s",
                        self.modifier_id, self.role, self.target_id, nodes)
        await _redraw(interaction, self.target_id, locale, StaffRole(self.role))


@staff_command
class StaffMemberCommand(StaffCommand):
    command_type = CommandType.MANAGEMENT
    name = "staff"
    description = "Roles and permissions of one member of the team."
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
