"""
What each staff role can be allowed to do.

Permissions are picked person by person, per role, from ``/team members``:
each one names something the person may do, never a command. A staff action
declares the permission it needs (``StaffCommand.permission``) and so does every
persistent staff button (``has_staff_node``). Picks are stored in
``staff_permissions.role_permissions[role]``.

- **Admin**, **Manager**: everything except the developer permissions.
- **Developer**, **Team Manager**, **Community Manager**, **Moderator**,
  **Support**, **Communication**: what was picked, out of the lists below.

The bot's Discord developer team holds everything, whatever its roles.

See docs/guides/STAFF_SYSTEM.md.
"""

from typing import Dict, FrozenSet, List

MODERATOR_PERMISSIONS = [
    "case_create",            # Create moderation cases
    "case_view",              # View moderation cases
    "case_list",              # List moderation cases
    "case_edit",              # Edit a case (reason)
    "case_close",             # Close / reopen moderation cases
    "case_note",              # Add comments / internal notes to cases
    "case_sanction",          # Add / revoke sanctions on a case
    "global_sanction",        # Apply / lift Moddy-team global sanctions
    "global_enforcement",     # Stop a global sanction enforcement countdown
    "altguard_manage",        # Manually (un)verify members + read AltGuard refusals
    "interserver_info",       # View inter-server message info
    "interserver_delete",     # Delete inter-server messages
    "notif_review",           # Review abuse reports filed against a notification
    "notif_lookup",           # Look a notification up by its uuid
    "automod_label",          # Label automod decisions in the team queue
]

SUPPORT_PERMISSIONS = [
    "user_lookup",         # Personal data of an account (email, billing)
    "subscription_view",   # See a subscription
    "subscription_manage", # Refresh a subscription
    "stripe_manage",       # Payments: customer, trial, cancel, resume, refund
    "support_request",     # Handle bug reports / configuration-help requests
]

COMMUNICATION_PERMISSIONS = [
    "broadcast",        # Send notifications
    "notif_lookup",     # Look a notification up by its uuid (what did we send?)
    "banner_manage",    # Site / dashboard banners
    "redirect_manage",  # Redirect links (moddy.app/...)
    "bump_prospect",    # Handle bump prospect cards (invite, claim, close)
]

#: Permissions no other role than Manager (and Admin) holds.
MANAGER_ONLY_PERMISSIONS = [
    "badge_manage",              # Verification badges
    "bot_customization_manage",  # Staff access to Bot Customization
    "privacy_manage",            # A person's data, at their request
]

#: What a Developer can be allowed to do. The sensitive ones give full control
#: of the bot or its data; the panel says so and none of them is ever preticked.
DEVELOPER_PERMISSIONS = [
    "dev_code",        # Run code inside the bot
    "dev_database",    # Read and write the database
    "dev_vault",       # Erase or block stored message history
    "dev_deploy",      # Reload code, switch features off, sync commands
    "dev_power",       # Shut the bot down
    "dev_monitoring",  # Errors and technical statistics
    "dev_servers",     # The servers the bot is on
    "dev_minibots",    # The mini-bots
    "dev_appearance",  # Status, emojis, announcement relay
]

SENSITIVE_DEVELOPER_PERMISSIONS: FrozenSet[str] = frozenset({
    "dev_code", "dev_database", "dev_vault", "dev_deploy", "dev_power",
})

#: ``/dev`` command -> the permission that opens it.
DEVELOPER_COMMAND_PERMISSIONS: Dict[str, str] = {
    "eval": "dev_code",
    "sql": "dev_database",
    "vault": "dev_vault",
    "reload": "dev_deploy", "cogs": "dev_deploy", "sync": "dev_deploy",
    "shutdown": "dev_power",
    "error": "dev_monitoring", "stats": "dev_monitoring",
    "servers": "dev_servers", "official": "dev_servers", "join": "dev_servers",
    "leave": "dev_servers", "bumpscan": "dev_servers",
    "minibots": "dev_minibots",
    "presence": "dev_appearance", "emoji": "dev_appearance",
    "announcements": "dev_appearance",
}

# Roles that say who someone is (badge, team page) and open nothing: no staff
# command, no dashboard access, no TEAM attribute. The backend keeps the same
# list (app/database/models.py).
BADGE_ONLY_ROLES = frozenset({"Product_Manager", "Tester", "Docs", "Compliance", "Recruit", "Team"})


def _merged(*lists: List[str]) -> List[str]:
    return list(dict.fromkeys(node for source in lists for node in source))


#: Role -> the permissions that can be picked for it. Manager and Admin are not
#: listed: they hold everything of theirs without a pick.
ROLE_PERMISSIONS_MAP: Dict[str, List[str]] = {
    "Dev": DEVELOPER_PERMISSIONS,
    "Team_Manager": _merged(MODERATOR_PERMISSIONS, SUPPORT_PERMISSIONS),
    "Community_Manager": COMMUNICATION_PERMISSIONS,
    "Moderator": MODERATOR_PERMISSIONS,
    "Support": SUPPORT_PERMISSIONS,
    "Communication": COMMUNICATION_PERMISSIONS,
}


def default_permissions(role: str) -> List[str]:
    """What a role starts with when it is given: all of its own, so it works at
    once, except for a Developer, where everything is an explicit choice."""
    return [] if role == "Dev" else list(ROLE_PERMISSIONS_MAP.get(role, []))


def get_permission_label(permission: str, locale: str = "en-US") -> str:
    """Readable label of a permission, in the reader's language."""
    from utils.i18n import t
    return t(f"staff.permissions.{permission}", locale=locale)


def get_role_display_name(role: str, locale: str = "en-US") -> str:
    """Readable name of a role, in the reader's language."""
    from utils.i18n import t
    return t(f"staff.roles.{role.lower()}.name", locale=locale)


def get_role_summary(role: str, locale: str = "en-US") -> str:
    """One line saying what the role is for."""
    from utils.i18n import t
    return t(f"staff.roles.{role.lower()}.summary", locale=locale)
