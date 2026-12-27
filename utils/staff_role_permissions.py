"""
Staff Role Permissions Configuration
Defines available permissions for each role
"""

from enum import Enum
from typing import List, Dict

# Common permissions available to all staff members
COMMON_PERMISSIONS = [
    "flex",          # Use t.flex command
    "invite",        # Create server invites
    "serverinfo",    # View server information
]

# Permissions specific to Moderator role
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
    "automod_label",          # Label automod decisions in the team queue (+ /mod automod)
]

# Permissions specific to Support role
SUPPORT_PERMISSIONS = [
    "ticket_view",         # View support tickets
    "ticket_close",        # Close support tickets
    "ticket_create",       # Create support tickets
    "subscription_view",   # View user subscription information
    "subscription_manage", # Manage user subscriptions (refunds, modifications)
    "support_request",     # Handle bug reports / configuration-help requests
    "user_lookup",         # Look up a user's Moddy account (email, billing, cases)
]

# Permissions specific to Communication role
COMMUNICATION_PERMISSIONS = [
    "announce",      # Send announcements
    "broadcast",     # Broadcast messages
    "notif_lookup",  # Look a notification up by its uuid (what did we send?)
    "bump_prospect", # Handle bump prospect cards (invite, claim, close)
]

# Team_Manager runs both moderation and support
TEAM_MANAGER_PERMISSIONS = MODERATOR_PERMISSIONS + SUPPORT_PERMISSIONS + [
    "manage_mod",    # Manage moderators
    "manage_sup",    # Manage support agents
]

# Community_Manager runs communication
COMMUNITY_MANAGER_PERMISSIONS = COMMUNICATION_PERMISSIONS + [
    "manage_com",    # Manage communication team
]

# Permissions specific to Manager role
MANAGER_PERMISSIONS = [
    "rank",          # Add staff members
    "unrank",        # Remove staff members
    "setstaff",      # Manage staff permissions
    "stafflist",     # View staff list
    "staffinfo",     # View staff information
    "badge_manage",  # Manage user verification badges
    # Operations / platform permissions. These let non-dev staff run commands
    # that historically lived under the dev prefix only "out of laziness".
    # A staff command declares the node it needs via StaffCommand.permission.
    "redirect_manage",      # Manage redirect links (moddy.app/...)
    "banner_manage",        # Manage site/dashboard banners
    "stripe_manage",        # Manage Stripe / billing operations
    "official_manage",      # Mark/unmark OFFICIAL Moddy servers
    "user_lookup",          # Look up a user's Moddy account (email, billing, cases)
    "bot_customization_manage",  # Grant/revoke staff Bot Customization access + list grants
    "privacy_manage",       # Download / delete a user's personal data at their request
]

# Roles that say who someone is (badge, team page) and open nothing: no staff
# command, no dashboard access, no TEAM attribute. The backend keeps the same
# list (app/database/models.py).
BADGE_ONLY_ROLES = frozenset({"Product_Manager", "Tester", "Docs", "Compliance", "Recruit", "Team"})

# Map role names to their available permissions
ROLE_PERMISSIONS_MAP: Dict[str, List[str]] = {
    "Moderator": MODERATOR_PERMISSIONS,
    "Support": SUPPORT_PERMISSIONS,
    "Communication": COMMUNICATION_PERMISSIONS,
    "Team_Manager": TEAM_MANAGER_PERMISSIONS,
    "Community_Manager": COMMUNITY_MANAGER_PERMISSIONS,
    "Manager": MANAGER_PERMISSIONS,
    "Admin": MANAGER_PERMISSIONS,
}

def get_permission_label(permission: str) -> str:
    """Get human-readable label for a permission"""
    labels = {
        # Common
        "flex": "Flex (Team Verification)",
        "invite": "Server Invites",
        "serverinfo": "Server Information",

        # Moderator (Case Management)
        "case_create": "Create Moderation Cases",
        "case_view": "View Moderation Cases",
        "case_list": "List Moderation Cases",
        "case_edit": "Edit Case Reason",
        "case_close": "Close / Reopen Cases",
        "case_note": "Comment / Note on Cases",
        "case_sanction": "Add / Revoke Sanctions",
        "global_sanction": "Apply / Lift Global Sanctions",
        "global_enforcement": "Halt Global Enforcement Countdown",
        "altguard_manage": "Manage AltGuard Verifications",
        "interserver_info": "Inter-Server Message Info",
        "interserver_delete": "Delete Inter-Server Messages",
        "automod_label": "Label Automod Decisions (Team Queue)",

        # Support
        "ticket_view": "View Tickets",
        "ticket_close": "Close Tickets",
        "ticket_create": "Create Tickets",
        "subscription_view": "View User Subscriptions",
        "subscription_manage": "Manage Subscriptions (Refunds)",
        "support_request": "Handle Bug Reports & Config Help",
        "user_lookup": "Look Up a User Account (Email, Billing)",

        # Communication
        "announce": "Send Announcements",
        "broadcast": "Broadcast Messages",
        "bump_prospect": "Handle Bump Prospects",

        # Notifications
        "notif_review": "Review Notification Abuse Reports",
        "notif_lookup": "Look Up a Notification by UUID",

        # Department leads
        "manage_mod": "Manage Moderators",
        "manage_sup": "Manage Support Agents",
        "manage_com": "Manage Communication Team",

        # Manager
        "rank": "Add Staff Members",
        "unrank": "Remove Staff Members",
        "setstaff": "Manage Staff Permissions",
        "stafflist": "View Staff List",
        "staffinfo": "View Staff Information",
        "badge_manage": "Manage User Verification Badges",

        # Operations / platform
        "redirect_manage": "Manage Redirect Links",
        "banner_manage": "Manage Site Banners",
        "stripe_manage": "Manage Stripe / Billing",
        "official_manage": "Manage Official Servers",
        "bot_customization_manage": "Manage Bot Customization Access",
        "privacy_manage": "Handle Personal Data Requests",
    }
    return labels.get(permission, permission.replace("_", " ").title())

def get_role_display_name(role: str) -> str:
    """Get human-readable display name for a role"""
    names = {
        "Moderator": "Moderator",
        "Support": "Support Agent",
        "Communication": "Communication",
        "Team_Manager": "Team Manager",
        "Community_Manager": "Community Manager",
        "Product_Manager": "Product Manager",
        "Admin": "Admin",
        "Manager": "Manager",
        "Dev": "Developer",
        "Tester": "Tester",
        "Docs": "Documentation",
        "Compliance": "Compliance",
        "Recruit": "Recruit",
        "Team": "Team",
    }
    return names.get(role, role)
