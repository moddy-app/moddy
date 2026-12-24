"""
What each staff role may do.

A role is a fixed list of permission nodes: nobody ticks boxes person by
person any more, giving the role is enough. A staff action declares the node
it needs (``StaffCommand.permission``) and so does every persistent staff
button (``has_staff_node``).

- **Admin** (the bot's Discord developer team): everything.
- **Manager**: everything except the developer commands.
- **Developer**: the ``dev_*`` nodes picked for that person, and nothing else.
- **Moderator**, **Support**, **Communication**: the lists below.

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

#: Nodes no other role than Manager (and Admin) holds.
MANAGER_ONLY_PERMISSIONS = [
    "badge_manage",              # Verification badges
    "bot_customization_manage",  # Staff access to Bot Customization
]

#: One node per ``/dev`` command, picked person by person. The sensitive ones
#: give full control of the bot or its data; the panel says so.
#: ``tests/test_staff_hub.py`` keeps this list equal to the real commands.
DEVELOPER_PERMISSIONS = [
    "dev_announcements",
    "dev_bumpscan",
    "dev_cogs",
    "dev_emoji",
    "dev_error",
    "dev_eval",
    "dev_minibots",
    "dev_official",
    "dev_presence",
    "dev_reload",
    "dev_servers",
    "dev_shutdown",
    "dev_sql",
    "dev_stats",
    "dev_sync",
    "dev_vault",
]

SENSITIVE_DEVELOPER_PERMISSIONS: FrozenSet[str] = frozenset({
    "dev_eval", "dev_sql", "dev_shutdown", "dev_vault", "dev_reload", "dev_cogs",
})

#: Role -> what it opens. Manager and Admin are not listed: ``has_staff_node``
#: answers for them, so a node added tomorrow is theirs without touching this.
ROLE_NODES: Dict[str, FrozenSet[str]] = {
    "Moderator": frozenset(MODERATOR_PERMISSIONS),
    "Support": frozenset(SUPPORT_PERMISSIONS),
    "Communication": frozenset(COMMUNICATION_PERMISSIONS),
}


def nodes_of(roles: List[str]) -> List[str]:
    """The nodes a set of department roles opens, in declaration order."""
    seen: List[str] = []
    for source, role in ((MODERATOR_PERMISSIONS, "Moderator"),
                         (SUPPORT_PERMISSIONS, "Support"),
                         (COMMUNICATION_PERMISSIONS, "Communication")):
        if role in roles:
            seen.extend(node for node in source if node not in seen)
    return seen


def get_permission_label(permission: str, locale: str = "en-US") -> str:
    """Readable label of a node, in the reader's language."""
    from utils.i18n import t
    return t(f"staff.permissions.{permission}", locale=locale)


def get_role_display_name(role: str, locale: str = "en-US") -> str:
    """Readable name of a role, in the reader's language."""
    from utils.i18n import t
    return t(f"staff.roles.{role.lower()}.name", locale=locale)


def get_role_summary(role: str, locale: str = "en-US") -> str:
    """One line saying what the role opens."""
    from utils.i18n import t
    return t(f"staff.roles.{role.lower()}.summary", locale=locale)
