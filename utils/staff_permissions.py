"""
Staff Permissions System for MODDY
Handles role hierarchy, permissions, and command access control
"""

import asyncio
import logging
from dataclasses import dataclass
from enum import Enum
from typing import FrozenSet, List, Optional

from utils.staff_role_permissions import (
    BADGE_ONLY_ROLES, DEVELOPER_COMMAND_PERMISSIONS, ROLE_PERMISSIONS_MAP,
)

from utils.staff_role_permissions import BADGE_ONLY_ROLES

logger = logging.getLogger('moddy.staff_permissions')


class StaffRole(Enum):
    """What somebody is in the Moddy team.

    Roles are given from ``/team members``, and what each may do is picked
    person by person (``utils/staff_role_permissions.py``), except Admin and
    Manager. ``ADMIN`` is a Manager who also manages the Managers, given by
    hand. The bot's Discord developer team (and the super admin) is always
    ``DEV`` and holds every right, whatever is stored.
    """
    ADMIN = "Admin"
    MANAGER = "Manager"

    # Department leads: Team Manager runs moderation and support, Community
    # Manager runs communication.
    TEAM_MANAGER = "Team_Manager"
    COMMUNITY_MANAGER = "Community_Manager"

    # The departments, all on the same level.
    DEV = "Dev"
    MODERATOR = "Moderator"
    SUPPORT = "Support"
    COMMUNICATION = "Communication"

    # Badge only (BADGE_ONLY_ROLES): shown, never grants anything
    PRODUCT_MANAGER = "Product_Manager"
    TESTER = "Tester"
    DOCS = "Docs"
    COMPLIANCE = "Compliance"
    RECRUIT = "Recruit"
    TEAM = "Team"


#: Role names stored by earlier versions -> what they mean today.
LEGACY_ROLES = {
    "Developer": "Dev",
    "Supervisor_Mod": "Team_Manager",
    "Supervisor_Sup": "Team_Manager",
    "Supervisor_Com": "Community_Manager",
}


def normalize_roles(raw) -> List[str]:
    """Stored role names, translated to today's roles, without duplicates.

    Applied when a row is read (``db/repositories/staff.py``).
    """
    known = {role.value for role in StaffRole}
    roles: List[str] = []
    for value in raw or []:
        value = LEGACY_ROLES.get(value, value)
        if value in known and value not in roles:
            roles.append(value)
    return roles


class CommandType(Enum):
    """Department a staff command belongs to.

    ``STAFF`` and ``DEV`` are what people type (``/team``, ``/dev``). The
    others are the actions behind the buttons of the ``/team`` cards: their
    value stays the identity used by the audit log and ``denied_commands``.
    """
    STAFF = "staff"  # The /team hub
    TEAM = "t"      # Common to all staff
    DEV = "d"       # Developer commands
    MANAGEMENT = "m"  # Management commands
    MODERATOR = "mod"  # Moderator commands
    SUPPORT = "sup"    # Support commands
    COMMUNICATION = "com"  # Communication commands


# Role hierarchy levels: one may only edit people strictly below oneself.
# Manager and Developer are level on purpose: a Manager must not be able to
# touch somebody holding developer commands.
ROLE_HIERARCHY = {
    StaffRole.ADMIN: 200,
    StaffRole.MANAGER: 100,
    StaffRole.TEAM_MANAGER: 50,
    StaffRole.COMMUNITY_MANAGER: 50,
    StaffRole.DEV: 10,
    StaffRole.MODERATOR: 10,
    StaffRole.COMMUNICATION: 10,
    StaffRole.SUPPORT: 10,
}

_EVERYONE = [role for role in StaffRole if role.value not in BADGE_ONLY_ROLES]

# Command type -> roles, for the actions that declare no permission node. An
# action with a node is decided by the node alone (a payment is a
# "management" action that Support may run).
COMMAND_TYPE_ROLES = {
    CommandType.STAFF: _EVERYONE,
    CommandType.TEAM: _EVERYONE,
    CommandType.DEV: [StaffRole.DEV],
    CommandType.MANAGEMENT: [StaffRole.ADMIN, StaffRole.MANAGER],
    CommandType.MODERATOR: [StaffRole.ADMIN, StaffRole.MANAGER, StaffRole.TEAM_MANAGER,
                            StaffRole.MODERATOR],
    CommandType.SUPPORT: [StaffRole.ADMIN, StaffRole.MANAGER, StaffRole.TEAM_MANAGER,
                          StaffRole.SUPPORT],
    CommandType.COMMUNICATION: [StaffRole.ADMIN, StaffRole.MANAGER, StaffRole.COMMUNITY_MANAGER,
                                StaffRole.COMMUNICATION],
}


#: Identity the ``/team`` hub commands had before: a refusal recorded in
#: ``denied_commands`` under the old name still holds.
_FORMER_IDENTITY = {
    "staff.user": "t.user", "staff.server": "t.server", "staff.flex": "t.flex",
    "staff.help": "t.help", "staff.send": "com.send",
    "staff.automod": "mod.automod", "mod.automod_forget": "mod.automod", "staff.team": "m.list",
}


#: Roles that hold every permission but the developer ones.
_RUNS_THE_TEAM = frozenset({StaffRole.ADMIN.value, StaffRole.MANAGER.value})


@dataclass(frozen=True)
class StaffAccess:
    """Everything one person may do, read once.

    A card asks about twenty buttons: one snapshot answers them all without a
    query per button. Never kept: each click loads a fresh one, so a role
    taken away stops working on the next click.
    """
    #: Every right: the Discord developer team, not the Admin role.
    admin: bool = False
    team: bool = False
    roles: FrozenSet[str] = frozenset()
    #: What was picked for this person, among what their roles allow.
    granted: FrozenSet[str] = frozenset()
    denied: FrozenSet[str] = frozenset()

    def has_node(self, node: str) -> bool:
        """The developer team holds every permission, Admins and Managers every
        one but the developer ones, everybody else what was picked for them."""
        if self.admin:
            return True
        if self.roles & _RUNS_THE_TEAM and not node.startswith("dev_"):
            return True
        return node in self.granted

    def refusal(self, command_type: CommandType, command_name: str,
                node: Optional[str] = None) -> str:
        """Why a command is refused (``not_staff`` / ``role`` / ``denied``), "" if it is not."""
        if self.admin:
            return ""
        if not self.team:
            return "not_staff"
        if command_type is CommandType.DEV:
            node = dev_node(command_name)
        if node:
            allowed = self.has_node(node)
        else:
            allowed = any(role.value in self.roles for role in COMMAND_TYPE_ROLES[command_type])
        if not allowed:
            return "role"
        identity = f"{command_type.value}.{command_name}"
        if identity in self.denied or _FORMER_IDENTITY.get(identity) in self.denied:
            return "denied"
        return ""


class StaffPermissionManager:
    """Manager for staff permissions and role hierarchy"""

    # Super admin user ID (bypasses all permission checks)
    SUPER_ADMIN_ID = 1164597199594852395

    def __init__(self, bot):
        self.bot = bot

    def is_developer_team(self, user_id: int) -> bool:
        """In the bot's Discord developer team, or the super admin."""
        return user_id == self.SUPER_ADMIN_ID or bool(self.bot.is_developer(user_id))

    async def get_user_roles(self, user_id: int) -> List[StaffRole]:
        """The roles that grant something (badge-only ones are left out). An
        Admin is also a Manager. The developer team is always a Developer, and
        a Manager for its rights, even when the database does not answer."""
        developer = self.is_developer_team(user_id)
        stored: list = []
        if self.bot.db:
            try:
                stored = (await self.bot.db.get_staff_permissions(user_id))['roles']
            except Exception:
                if not developer:
                    raise
                logger.warning("Stored roles of developer %s unreadable", user_id, exc_info=True)
        roles = [StaffRole(role) for role in normalize_roles(stored)
                 if role not in BADGE_ONLY_ROLES]
        if developer:
            roles += [role for role in (StaffRole.DEV, StaffRole.MANAGER) if role not in roles]
        if StaffRole.ADMIN in roles:
            rest = [r for r in roles if r not in (StaffRole.ADMIN, StaffRole.MANAGER)]
            roles = [StaffRole.ADMIN, StaffRole.MANAGER, *rest]
        return roles

    async def has_role(self, user_id: int, role: StaffRole) -> bool:
        """Check if user has a specific role"""
        user_roles = await self.get_user_roles(user_id)
        return role in user_roles

    async def can_use_command_type(self, user_id: int, command_type: CommandType) -> bool:
        """Check if user can use a command type based on their roles"""
        user_roles = await self.get_user_roles(user_id)
        required_roles = COMMAND_TYPE_ROLES.get(command_type, [])

        # Check if user has any of the required roles
        for role in user_roles:
            if role in required_roles:
                return True

        return False

    def get_role_level(self, role: StaffRole) -> int:
        """Get hierarchy level of a role"""
        return ROLE_HIERARCHY.get(role, 0)

    async def can_modify_user(self, modifier_id: int, target_id: int) -> bool:
        """Whether ``modifier_id`` may change the staff roles of ``target_id``."""
        if self.is_developer_team(modifier_id):
            return True
        if modifier_id == target_id or self.is_developer_team(target_id):
            return False
        modifier_roles = await self.get_user_roles(modifier_id)
        # Level alone is not enough: only these roles run the team.
        if not set(modifier_roles) & {StaffRole.MANAGER, StaffRole.TEAM_MANAGER,
                                      StaffRole.COMMUNITY_MANAGER}:
            return False
        target_roles = await self.get_user_roles(target_id)
        target_level = max([self.get_role_level(r) for r in target_roles], default=0)
        return max(self.get_role_level(r) for r in modifier_roles) > target_level

    async def can_assign_role(self, modifier_id: int, role: StaffRole) -> bool:
        """Whether ``modifier_id`` may give (or take) this role."""
        if self.is_developer_team(modifier_id):
            return True
        if role in (StaffRole.ADMIN, StaffRole.DEV):
            return False  # the developer team's to give
        roles = await self.get_user_roles(modifier_id)
        if StaffRole.MANAGER in roles:
            return True
        # A department lead gives the roles of their departments only.
        if role in (StaffRole.MODERATOR, StaffRole.SUPPORT):
            return StaffRole.TEAM_MANAGER in roles
        return role is StaffRole.COMMUNICATION and StaffRole.COMMUNITY_MANAGER in roles

    def parse_staff_command(self, content: str, bot_id: Optional[int] = None) -> Optional[tuple]:
        """
        Parse staff command syntax: ``@bot t.user 123`` (the /team hub and the
        team commands) or ``@bot d.sql …`` (developer commands).
        Returns: (command_type: CommandType, command_name: str, args: str) or None

        A staff command always has its prefix: without one, the mention belongs
        to the text version of the slash commands.

        Every bot answers its own mention, and only that one: Moddy ``@Moddy``,
        a test bot ``@TestBot``, a mini-bot ``@BumpReminder``. ``bot_id`` is the
        account that received the message, by default this manager's bot
        (the mini-bots share one manager between several accounts).
        """
        if bot_id is None:
            user = getattr(self.bot, "user", None)
            if user is None:
                return None
            bot_id = user.id
        prefixes = (f"<@{bot_id}>", f"<@!{bot_id}>")
        prefix = next((p for p in prefixes if content.startswith(p)), None)
        if prefix is None:
            return None

        # Remove prefix and strip
        content = content[len(prefix):].strip()

        # Split into parts
        parts = content.split(maxsplit=1)
        if not parts:
            logger.debug(f"❌ Parse failed: No command after prefix")
            return None

        # Parse type.command
        command_part = parts[0]
        # A bare word belongs to the text commands (@Moddy help, @Moddy user).
        if '.' not in command_part:
            return None

        type_str, command_name = command_part.split('.', 1)

        # Get args if present
        args = parts[1] if len(parts) > 1 else ""

        # Convert type string to CommandType
        try:
            command_type = CommandType(type_str.lower())
        except ValueError:
            logger.debug(f"❌ Parse failed: Invalid command type: {type_str}")
            return None

        logger.debug(f"✅ Parsed: {command_type.value}.{command_name} with args: {args[:50]}")
        return (command_type, command_name, args)

    async def load_access(self, user_id: int) -> StaffAccess:
        """Read what a user may do. Raises when the database does not answer."""
        if self.is_developer_team(user_id):
            roles = frozenset(role.value for role in await self.get_user_roles(user_id))
            return StaffAccess(admin=True, team=True, roles=roles)
        if not self.bot.db:
            return StaffAccess()
        user_data, perms = await asyncio.gather(
            self.bot.db.get_user(user_id), self.bot.db.get_staff_permissions(user_id))
        roles = normalize_roles(perms.get("roles"))
        return StaffAccess(
            team=bool(user_data["attributes"].get("TEAM")),
            roles=frozenset(roles),
            granted=granted_permissions(roles, perms.get("role_permissions")),
            denied=frozenset(perms.get("denied_commands") or []),
        )

    async def check_command_permission(self, user_id: int, command_type: CommandType,
                                       command_name: str, node: Optional[str] = None) -> tuple:
        """
        Whether a user may run a command (or an action behind a card button).
        Returns: (allowed: bool, reason: str), ``reason`` being a key under
        ``staff.common.permission_denied.reasons``.

        ``node`` is the permission the command declares. Developer commands
        always have one, derived from their name (:func:`dev_node`).
        """
        if not self.bot.db and not self.is_developer_team(user_id):
            logger.error("Staff permission check failed: database not available")
            return (False, "database")
        reason = (await self.load_access(user_id)).refusal(command_type, command_name, node)
        return (not reason, reason)


def dev_node(command_name: str) -> str:
    """The permission that opens a ``/dev`` command. A command nobody mapped
    gets a name nobody can be given: only the developer team runs it."""
    return DEVELOPER_COMMAND_PERMISSIONS.get(command_name, f"dev_unmapped_{command_name}")


def granted_permissions(roles: List[str], picks: Optional[dict]) -> FrozenSet[str]:
    """What was picked, keeping only what each held role may be given."""
    picks = picks or {}
    return frozenset(
        node for role in roles for node in picks.get(role) or []
        if node in ROLE_PERMISSIONS_MAP.get(role, ()))


# Global instance (will be initialized in bot.py)
staff_permissions: Optional[StaffPermissionManager] = None


async def has_staff_node(bot, user_id: int, node: str) -> bool:
    """Whether a staff member holds a fine-grained permission node.

    Shared by the staff dispatcher (``StaffCommand.permission``) and by any
    persistent component that must re-derive authorization on every click —
    a button outlives the panel that carried it, so it can never trust
    anything but the interaction it just received.

    See :meth:`StaffAccess.has_node` for who holds what.
    """
    if staff_permissions is None:
        return False
    if not bot.db and not bot.is_developer(user_id):
        return user_id == staff_permissions.SUPER_ADMIN_ID
    return (await staff_permissions.load_access(user_id)).has_node(node)


def setup_staff_permissions(bot):
    """Initialize staff permissions system"""
    global staff_permissions
    staff_permissions = StaffPermissionManager(bot)
    logger.info("✅ Staff permissions system initialized")
    return staff_permissions
