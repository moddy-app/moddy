"""
Staff Permissions System for MODDY
Handles role hierarchy, permissions, and command access control
"""

import asyncio
import logging
from dataclasses import dataclass
from enum import Enum
from typing import FrozenSet, List, Optional

logger = logging.getLogger('moddy.staff_permissions')


class StaffRole(Enum):
    """What somebody is in the Moddy team.

    ``ADMIN`` is never stored nor assigned: it is whoever is in the bot's
    Discord developer team (and the super admin), and it holds everything.
    The others are given from ``/staff team``. Each one opens a **fixed** set
    of permissions (``utils/staff_role_permissions.py``), except ``DEVELOPER``
    whose permissions are picked person by person.
    """
    ADMIN = "Admin"
    MANAGER = "Manager"
    DEVELOPER = "Developer"
    MODERATOR = "Moderator"
    SUPPORT = "Support"
    COMMUNICATION = "Communication"


#: Roles stored before the reorganisation -> the role they mean today. ``None``
#: = the role is gone: "Dev" was only a copy of the Discord developer team,
#: which is read live, and must never be mistaken for the new "Developer".
LEGACY_ROLES = {
    "Dev": None,
    "Supervisor_Mod": "Moderator",
    "Supervisor_Com": "Communication",
    "Supervisor_Sup": "Support",
}


def normalize_roles(raw) -> List[str]:
    """Stored role names, translated to today's roles, without duplicates.

    Applied when a row is read (``db/repositories/staff.py``) rather than by a
    migration: nothing is rewritten behind anybody's back, and a row takes its
    new shape the next time somebody edits it.
    """
    known = {role.value for role in StaffRole if role is not StaffRole.ADMIN}
    roles: List[str] = []
    for value in raw or []:
        value = LEGACY_ROLES.get(value, value)
        if value in known and value not in roles:
            roles.append(value)
    return roles


class CommandType(Enum):
    """Department a staff command belongs to.

    ``STAFF`` and ``DEV`` are what people type (``/staff``, ``/dev``). The
    others are the actions behind the buttons of the ``/staff`` cards: their
    value stays the identity used by the audit log and ``denied_commands``.
    """
    STAFF = "staff"  # The /staff hub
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
    StaffRole.ADMIN: 1000,
    StaffRole.MANAGER: 100,
    StaffRole.DEVELOPER: 100,
    StaffRole.MODERATOR: 10,
    StaffRole.COMMUNICATION: 10,
    StaffRole.SUPPORT: 10,
}

_EVERYONE = list(StaffRole)

# Command type -> roles, for the actions that declare no permission node. An
# action with a node is decided by the node alone (a payment is a
# "management" action that Support may run).
COMMAND_TYPE_ROLES = {
    CommandType.STAFF: _EVERYONE,
    CommandType.TEAM: _EVERYONE,
    CommandType.DEV: [StaffRole.ADMIN, StaffRole.DEVELOPER],
    CommandType.MANAGEMENT: [StaffRole.ADMIN, StaffRole.MANAGER],
    CommandType.MODERATOR: [StaffRole.ADMIN, StaffRole.MANAGER, StaffRole.MODERATOR],
    CommandType.SUPPORT: [StaffRole.ADMIN, StaffRole.MANAGER, StaffRole.SUPPORT],
    CommandType.COMMUNICATION: [StaffRole.ADMIN, StaffRole.MANAGER, StaffRole.COMMUNICATION],
}


#: Identity the ``/staff`` hub commands had before: a refusal recorded in
#: ``denied_commands`` under the old name still holds.
_FORMER_IDENTITY = {
    "staff.user": "t.user", "staff.server": "t.server", "staff.flex": "t.flex",
    "staff.help": "t.help", "staff.send": "com.send",
    "staff.automod": "mod.automod", "mod.automod_forget": "mod.automod", "staff.team": "m.list",
}


@dataclass(frozen=True)
class StaffAccess:
    """Everything one person may do, read once.

    A card asks about twenty buttons: one snapshot answers them all without a
    query per button. Never kept: each click loads a fresh one, so a role
    taken away stops working on the next click.
    """
    admin: bool = False
    team: bool = False
    roles: FrozenSet[str] = frozenset()
    developer_nodes: FrozenSet[str] = frozenset()
    denied: FrozenSet[str] = frozenset()

    def has_node(self, node: str) -> bool:
        """Admins hold every node, Managers every node but the developer ones.

        ``dev_*`` nodes come from the picks made for that person, any other
        node from their roles.
        """
        from utils.staff_role_permissions import ROLE_NODES
        if self.admin:
            return True
        if node.startswith("dev_"):
            return StaffRole.DEVELOPER.value in self.roles and node in self.developer_nodes
        if StaffRole.MANAGER.value in self.roles:
            return True
        return any(node in ROLE_NODES.get(role, ()) for role in self.roles)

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

    def is_admin(self, user_id: int) -> bool:
        """In the bot's Discord developer team, or the super admin."""
        return user_id == self.SUPER_ADMIN_ID or bool(self.bot.is_developer(user_id))

    async def get_user_roles(self, user_id: int) -> List[StaffRole]:
        """Every role of a user. An Admin is only that: it already holds everything."""
        if self.is_admin(user_id):
            return [StaffRole.ADMIN]
        if not self.bot.db:
            return []
        perms = await self.bot.db.get_staff_permissions(user_id)
        return [StaffRole(role) for role in normalize_roles(perms['roles'])]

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
        if self.is_admin(modifier_id):
            return True
        if modifier_id == target_id or self.is_admin(target_id):
            return False
        modifier_roles = await self.get_user_roles(modifier_id)
        # Level alone is not enough: a Developer is as high as a Manager but
        # does not run the team.
        if StaffRole.MANAGER not in modifier_roles:
            return False
        target_roles = await self.get_user_roles(target_id)
        target_level = max([self.get_role_level(r) for r in target_roles], default=0)
        return self.get_role_level(StaffRole.MANAGER) > target_level

    async def can_assign_role(self, modifier_id: int, role: StaffRole) -> bool:
        """Whether ``modifier_id`` may give (or take) this role."""
        if role is StaffRole.ADMIN:
            return False  # read from Discord, never given
        if self.is_admin(modifier_id):
            return True
        if role is StaffRole.DEVELOPER:
            return False  # opens sensitive commands: Admins only
        return StaffRole.MANAGER in await self.get_user_roles(modifier_id)

    def parse_staff_command(self, content: str, bot_id: Optional[int] = None) -> Optional[tuple]:
        """
        Parse staff command syntax: ``@bot user 123`` (the /staff hub) or
        ``@bot d.sql …`` (developer commands).
        Returns: (command_type: CommandType, command_name: str, args: str) or None

        An undotted word is only a *candidate* hub command: it may just as well
        be somebody saying "@Moddy hello". The router checks it is one of the
        nine, and that the author is in the team, before answering anything.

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
        if '.' not in command_part:
            args = parts[1] if len(parts) > 1 else ""
            return (CommandType.STAFF, command_part.lower(), args)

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
        if self.is_admin(user_id):
            return StaffAccess(admin=True, team=True, roles=frozenset({StaffRole.ADMIN.value}))
        if not self.bot.db:
            return StaffAccess()
        user_data, perms = await asyncio.gather(
            self.bot.db.get_user(user_id), self.bot.db.get_staff_permissions(user_id))
        picked = (perms.get("role_permissions") or {}).get(StaffRole.DEVELOPER.value) or []
        return StaffAccess(
            team=bool(user_data["attributes"].get("TEAM")),
            roles=frozenset(normalize_roles(perms.get("roles"))),
            developer_nodes=frozenset(picked),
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
        if not self.bot.db and not self.is_admin(user_id):
            logger.error("Staff permission check failed: database not available")
            return (False, "database")
        reason = (await self.load_access(user_id)).refusal(command_type, command_name, node)
        return (not reason, reason)


def dev_node(command_name: str) -> str:
    """Permission node opening one ``/dev`` command to a Developer."""
    return f"dev_{command_name}"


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
