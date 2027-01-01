"""What Moddy stores about a person, table by table (single source of truth).

Every table created in ``db/base.py`` is classified here, either as

- a :class:`Source`: it holds data about a user, so it goes in their export,
  and its ``fate`` says what a self-service erasure does with it;
- or an entry of :data:`NOT_ABOUT_A_USER`, with the reason.

``tests/test_privacy.py`` fails when a table is in neither: a new table cannot
silently escape the right of access. The SQL here only holds constants; the
user's id is always the bound parameter ``$1`` (a ``bigint``).

See docs/features/PRIVACY.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple

ERASE = "erase"   # deleted (or made anonymous) by a self-service erasure
KEEP = "keep"     # stays: a sanction, a server's data, billing (support for the rest)
AUTO = "auto"     # deleted by itself after a short time

#: Rows read per table for one export.
EXPORT_ROW_LIMIT = 20_000

ME = "$1::bigint"
ME_TEXT = "$1::bigint::text"

#: Services whose private messages stay: proof of a sanction, of a payment or of
#: an erasure (its reference and date).
KEPT_NOTIFICATION_SERVICES = ("global_sanctions", "moderation", "automod_ai", "appeals",
                              "subscription", "stripe", "privacy")


@dataclass(frozen=True)
class Source:
    """One table (or one angle on it) holding data about a user."""

    key: str                         # name of the list in the exported file
    table: str
    where: str
    #: Explicit list, never ``*``: a column added later is not exported (nor
    #: leaked) without a decision. Other people's ids are left out on purpose.
    columns: Tuple[str, ...]
    fate: str = KEEP


_CASES_OF_ME = ("SELECT id FROM cases WHERE subject_type::text IN ('discord_user', 'moddy_user') "
                f"AND subject_id = {ME_TEXT}")

SOURCES: Tuple[Source, ...] = (
    # Account
    Source("account", "users", f"user_id = {ME}",
           ("user_id", "attributes", "data", "email", "stripe_customer_id", "subscription_tier",
            "subscription_interval", "subscription_expires_at", "created_at", "updated_at"),
           ERASE),
    Source("account_changes", "attribute_changes", f"entity_type = 'user' AND entity_id = {ME}",
           ("attribute_name", "old_value", "new_value", "reason", "changed_at")),
    Source("subscription_servers", "subscription_servers", f"user_id = {ME_TEXT}",
           ("server_id", "added_at")),
    Source("staff_permissions", "staff_permissions", f"user_id = {ME}",
           ("roles", "denied_commands", "role_permissions", "created_at", "updated_at")),
    # A team member's public page, written by them (/team page).
    Source("team_page", "staff_profiles", f"user_id = {ME}",
           ("slug", "display_name", "bio", "links", "updated_at"), ERASE),
    # What the user saved
    Source("reminders", "reminders", f"user_id = {ME}",
           ("id", "message", "remind_at", "guild_id", "channel_id", "send_in_channel", "sent",
            "sent_at", "created_at"), ERASE),
    Source("saved_messages", "saved_messages", f"user_id = {ME}",
           ("message_id", "channel_id", "guild_id", "author_id", "author_username", "content",
            "attachments", "embeds", "note", "message_url", "created_at", "saved_at"),
           ERASE),
    # Activity on the servers
    Source("levels", "member_levels", f"member_id = {ME}",
           ("guild_id", "xp", "present", "last_activity_at", "updated_at"), ERASE),
    Source("balances", "economy_wallets", f"member_id = {ME}",
           ("scope_id", "balance", "earned_day", "earned_today", "daily_day", "daily_streak",
            "updated_at"), ERASE),
    Source("economy_servers", "economy_members", f"member_id = {ME}",
           ("guild_id", "present"), ERASE),
    Source("purchases", "economy_purchases", f"member_id = {ME}",
           ("id", "guild_id", "item_name", "kind", "price", "note", "role_id", "status",
            "expires_at", "created_at"), ERASE),
    Source("arrivals_by_invitation", "activity_invites", f"member_id = {ME}",
           ("guild_id", "joined_at", "left_at"), ERASE),
    Source("invitations_sent", "activity_invites", f"inviter_id = {ME}",
           ("guild_id", "joined_at", "left_at"), ERASE),
    # Kept: deleting it would let a member collect the same one-time gain twice.
    Source("one_time_rewards", "activity_claims",
           f"source IN ('invite', 'boost') AND ref = {ME_TEXT}",
           ("guild_id", "module_id", "source", "claimed_at")),
    Source("bumps", "bump_reminders", f"bumper_id = {ME}",
           ("guild_id", "bot_key", "opt_in", "bumped_at"), AUTO),
    # Messages
    Source("interserver_messages", "interserver_messages", f"author_id = {ME}",
           ("moddy_id", "original_guild_id", "original_channel_id", "original_message_id",
            "author_username", "content", "status", "created_at"), ERASE),
    Source("notifications", "notifications",
           f"recipient_type = 'discord_user' AND recipient_id = {ME}",
           ("id", "kind", "source_service", "source_guild_id", "content_hash", "variables",
            "platforms", "locale", "created_at"), ERASE),
    # Deleted with the notification it belongs to (ON DELETE CASCADE).
    Source("notification_deliveries", "notification_deliveries",
           "notification_id IN (SELECT id FROM notifications "
           f"WHERE recipient_type = 'discord_user' AND recipient_id = {ME})",
           ("notification_id", "platform", "status", "updated_at"),
           ERASE),
    Source("notification_reports", "notification_reports", f"reporter_id = {ME}",
           ("id", "notification_id", "reason", "status", "decision_note", "decided_at",
            "created_at")),
    # Exchanges with the team
    Source("support_requests", "support_requests", f"user_id = {ME}",
           ("id", "kind", "guild_id", "guild_name", "subject", "body", "details", "status",
            "created_at", "resolved_at"), ERASE),
    Source("support_messages", "support_request_messages",
           f"request_id IN (SELECT id FROM support_requests WHERE user_id = {ME})",
           ("request_id", "author", "body", "created_at"), ERASE),
    Source("form_submissions", "submissions", f"discord_id = {ME}",
           ("submission_id", "form_id", "status", "created_at"), ERASE),
    Source("form_answers", "answers",
           f"submission_id IN (SELECT submission_id FROM submissions WHERE discord_id = {ME})",
           ("submission_id", "label", "type", "value"), ERASE),
    # Tickets
    Source("tickets", "tickets", f"owner_id = {ME}",
           ("guild_id", "number", "status", "opened_at", "closed_at", "close_reason")),
    # Ids only. Deleted with the ticket; the channel is the staff's, so it is left out.
    Source("modmail_messages", "modmail_messages", f"user_id = {ME}",
           ("dm_message_id", "from_member")),
    # The team's copy of a conversation with Brocoli, deleted with the links above.
    Source("brocoli_threads", "brocoli_threads", f"user_id = {ME}",
           ("guild_id", "team", "created_at"), ERASE),
    Source("manage_transcripts", "legacy_transcripts", f"user_id = {ME}",
           ("guild_id", "kind", "number", "channel_name", "opened_at", "closed_at")),
    Source("ticket_ratings_given", "ticket_ratings", f"rated_by = {ME}",
           ("guild_id", "ticket_number", "score", "comment", "created_at"), ERASE),
    Source("ticket_ratings_received", "ticket_ratings", f"rated_staff_id = {ME}",
           ("guild_id", "ticket_number", "score", "created_at")),
    # Moderation and safety. Moderators' ids and internal notes are left out.
    Source("cases", "cases", f"id IN ({_CASES_OF_ME})",
           ("id", "reference", "type", "issuer_type", "scope_type", "scope_id", "reason",
            "status", "created_at", "updated_at")),
    Source("case_sanctions", "case_sanctions", f"case_id IN ({_CASES_OF_ME})",
           ("case_id", "action", "status", "expires_at", "created_at", "revoked_at")),
    Source("case_comments", "case_events",
           f"type::text = 'comment' AND case_id IN ({_CASES_OF_ME})",
           ("case_id", "author_type", "content", "created_at")),
    Source("case_appeals", "case_appeals", f"subject_id = {ME_TEXT}",
           ("case_id", "guild_id", "action", "route", "status", "reason", "decision_note",
            "new_action", "created_at", "decided_at")),
    # Appeals sent from the website, kept with the case like the sanction itself.
    # Only the answers of ``form``: the rest of it names the moderator.
    Source("sanction_appeals", "sanction_appeals", f"user_id = {ME}",
           ("case_id", "guild_id", "status", "form->'sections' AS sections", "decision_reason",
            "submitted_at", "decided_at", "next_appeal_at", "created_at")),
    # Staff team of a server: its own history, kept like the server's other records.
    Source("staff_history", "staff_events", f"user_id = {ME}",
           ("guild_id", "kind", "pole_name", "from_name", "to_name", "reason", "source",
            "created_at")),
    Source("staff_absences", "staff_absences", f"user_id = {ME}",
           ("guild_id", "starts_at", "ends_at", "reason", "status", "decision_reason",
            "decided_at", "created_at")),
    Source("global_sanction_deadlines", "case_enforcements",
           f"subject_type::text IN ('discord_user', 'moddy_user') AND subject_id = {ME_TEXT}",
           ("level", "deadline", "status", "created_at", "executed_at")),
    Source("automod_pending_decisions", "automod_pending_approvals", f"user_id = {ME}",
           ("guild_id", "status", "created_at", "expires_at", "resolved_at")),
    Source("automod_profile_checks", "automod_profile_holds", f"user_id = {ME}",
           ("guild_id", "kind", "categorie", "created_at", "timeout_until"), AUTO),
    Source("automod_reviewed_content", "automod_label_items", f"author_id = {ME}",
           ("guild_id", "channel_id", "message_id", "kind", "contenu", "verdict", "created_at")),
    Source("automod_quality_corpus", "automod_eval_candidates", f"author_id = {ME}",
           ("guild_id", "channel_id", "message_id", "contenu", "verdict_humain", "created_at")),
    # The score and the reasons are withheld (docs/features/ALTGUARD.md): the
    # README of the export says so.
    Source("altguard_verifications", "altguard_verifications", f"user_id = {ME}",
           ("id", "guild_id", "verdict", "created_at")),
    Source("altguard_status", "altguard_members", f"user_id = {ME}",
           ("guild_id", "status", "source", "created_at", "updated_at")),
    Source("altguard_invitations", "altguard_members", f"inviter_id = {ME}",
           ("guild_id", "created_at")),
    Source("leaked_token_alerts", "token_alerts", f"author_id = {ME}",
           ("ck", "guild_id", "guild_name", "channel_id", "channel_name", "author_name",
            "created_at")),
    # Servers
    # Live state of a temporary voice channel, gone with the channel; the activity
    # log is pruned after 30 days. ``details`` can name other people: left out.
    Source("temp_voice_channels", "temp_voice_channels", f"owner_id = {ME}",
           ("guild_id", "channel_id", "name", "created_at"), AUTO),
    Source("temp_voice_access", "temp_voice_access", f"user_id = {ME}",
           ("channel_id", "kind", "created_at"), AUTO),
    Source("temp_voice_actions", "temp_voice_logs", f"actor_id = {ME}",
           ("guild_id", "channel_id", "action", "created_at"), AUTO),
    Source("temp_voice_actions_about_you", "temp_voice_logs", f"target_id = {ME}",
           ("guild_id", "channel_id", "action", "created_at"), AUTO),
    # Watched by a server's moderators. Deleted by itself after the retention
    # the server chose (docs/features/SURVEILLANCE.md). The opener is left out.
    Source("surveillances_of_you", "surveillances",
           f"target_id = {ME} AND status <> 'draft'",
           ("guild_id", "reason", "status", "mode", "actions", "started_at", "ends_at",
            "ended_at"), AUTO),
    Source("surveillances_opened", "surveillances",
           f"opened_by = {ME} AND status <> 'draft'",
           ("guild_id", "status", "started_at", "ended_at"), AUTO),
    Source("saved_roles", "saved_roles", f"user_id = {ME}",
           ("guild_id", "roles", "username", "saved_at")),
    Source("member_applications", "member_applications", f"user_id = {ME}",
           ("guild_id", "status", "request", "rejection_reason", "submitted_at", "reviewed_at"),
           AUTO),
    # Staff applications: the answers of the form; who decided is left out. The
    # forum post stays in Discord.
    Source("staff_applications", "recruitment_applications", f"user_id = {ME}",
           ("guild_id", "position_id", "status", "form->'sections' AS sections",
            "form->'requirements' AS requirements", "decision_reason", "submitted_at",
            "decided_at"), ERASE),
    Source("server_installations", "guild_installs", f"installer_id = {ME}",
           ("guild_id", "source", "utm", "first_seen_at", "confirmed_at")),
    Source("server_backups", "guild_backups", f"author_id = {ME}",
           ("code", "guild_id", "guild_name", "name", "kind", "created_at")),
    Source("custom_messages", "custom_messages", f"author_id = {ME}",
           ("guild_id", "channel_id", "message_id", "payload", "created_at")),
    # What followed a move from Manage
    Source("manage_arrival_message", "manage_onboarding_arrivals", f"user_id = {ME}",
           ("guild_id", "variant", "status", "queued_at", "sent_at"), ERASE),
    Source("manage_founder_badge", "manage_onboarding_founders", f"user_id = {ME}",
           ("guild_id", "granted_at"), ERASE),
    # Technical
    Source("errors", "errors", f"user_id = {ME}",
           ("error_code", "error_type", "message", "guild_id", "command", "timestamp"),
           ERASE),
    Source("external_api_calls", "api_calls", f"user_id = {ME}",
           ("call_type", "provider", "operation", "model", "guild_id", "tokens_total", "success",
            "created_at"), ERASE),
    Source("usage_events", "stats_events", f"user_id = {ME}",
           ("event", "guild_id", "payload", "created_at"), ERASE),
    Source("actions", "action_runs", f"actor_id = {ME}",
           ("action_id", "guild_id", "channel_id", "surface", "params", "status", "created_at")),
)

#: Tables read by dedicated code (``db/repositories/privacy.py``).
SPECIAL: Dict[str, str] = {
    "ticket_transcripts": "compressed conversation: only the user's own messages are exported",
    "ticket_transcript_authors": "says in which transcripts the user wrote",
    "notification_contents": "wording of the notifications, joined to each of them",
}

_SERVER = "belongs to a server: at most the id of the admin who set it up"
_TEAM = "Moddy team content: at most the id of the staffer who wrote it"
_VAULT = ("encryption keys under a pseudonym: nothing readable, erased by the message vault "
          "itself")

NOT_ABOUT_A_USER: Dict[str, str] = {
    "ai_spending": "money spent on AI per month, nobody in it",
    "guilds": _SERVER, "social_subscriptions": _SERVER, "welcome_images": _SERVER,
    "level_card_images": _SERVER, "economy_item_images": _SERVER, "economy_secrets": _SERVER,
    "guild_backup_assets": _SERVER, "guild_backup_jobs": _SERVER, "log_forum_posts": _SERVER,
    "channel_locks": _SERVER, "channel_slowmode_holds": _SERVER, "app_guilds": _SERVER,
    "guild_events": _SERVER, "custom_message_templates": _SERVER,
    "recruitment_panels": _SERVER,
    "guild_events": _SERVER,
    "manage_migrations": _SERVER,
    "manage_onboarding_servers": _SERVER,
    "mass_actions": "deleted as soon as the action ends",
    "privacy_erasures": "deleted as soon as the erasure is complete",
    "automod_precedents": "message text without its author",
    "bump_prospects": _TEAM, "announcement_translations": _TEAM,
    "announcement_verifications": _TEAM, "announcement_crossposts": _TEAM,
    "automod_image_hashes": _TEAM, "automod_learned_references": _TEAM,
    "automod_learned_terms": _TEAM, "redirect_links": _TEAM, "banners": _TEAM, "forms": _TEAM,
    "token_secrets": "encrypted, tied to a keyed hash, purged after 24 hours",
    "subscription_plans": "catalogue", "quota_limits": "settings",
    "quota_overrides": "settings",
    "stats_counters": "anonymous totals", "stats_counters_default": "anonymous totals",
    "stats_snapshots": "anonymous totals", "stats_events_default": "partition of stats_events",
    "message_vault_day_keys": _VAULT, "message_vault_guild_keys": _VAULT,
    "message_vault_user_keys": _VAULT, "message_vault_pair_keys": _VAULT,
    "message_vault_blocks": _VAULT, "message_vault_channels": _VAULT,
    "message_vault_erasures": _VAULT,
}

_KEPT_SERVICES_SQL = ", ".join(f"'{s}'" for s in KEPT_NOTIFICATION_SERVICES)

#: What a person can choose to erase, in the order of the screen, and who holds it:
#: "moddy" (this database, :data:`ERASURES`), "vault", "altguard", "dashboard"
#: (the backend), "gates" (verifications passed, services/altguard_reset.py). Labels: ``privacy.categories.*``.
#: Append only: the position is stored in the buttons already sent.
CATEGORIES: Dict[str, Tuple[str, ...]] = {
    "reminders": ("moddy",),
    "saved_messages": ("moddy",),
    "activity": ("moddy",),
    "messages": ("moddy", "vault"),
    "brocoli": ("moddy", "dashboard"),
    "lineup": ("dashboard",),
    "altguard": ("moddy", "gates", "altguard"),
    "notifications": ("moddy",),
    "support": ("moddy",),
    "preferences": ("moddy",),
    "dashboard": ("dashboard",),
    "technical": ("moddy",),
}

#: Category -> the names the backend gives to its parts (its docs/PRIVACY.md).
BACKEND_PARTS: Dict[str, Tuple[str, ...]] = {
    "brocoli": ("ai",),
    "lineup": ("lineup",),
    "dashboard": ("sessions", "linked_roles"),
}

#: Category -> statements, ``$1`` = the user's id. One transaction for all.
ERASURES: Dict[str, Tuple[str, ...]] = {
    "brocoli": (
        # The team's copy in a thread is deleted with it (services/brocoli_threads.py).
        "UPDATE users SET data = COALESCE(data, '{}'::jsonb) "
        f"- ARRAY['brocoli_dm'], updated_at = now() WHERE user_id = {ME}",
        f"DELETE FROM brocoli_threads WHERE user_id = {ME}",
    ),
    "preferences": (
        # Badges, subscription and billing stay on the account row, and the
        # email with them when there are invoices.
        "UPDATE users SET data = COALESCE(data, '{}'::jsonb) "
        "- ARRAY['preferences', 'reminder_timezone'], "
        "attributes = COALESCE(attributes, '{}'::jsonb) - 'DEFAULT_INCOGNITO', "
        "email = CASE WHEN stripe_customer_id IS NULL THEN NULL ELSE email END, "
        f"updated_at = now() WHERE user_id = {ME}",
        f"DELETE FROM staff_profiles WHERE user_id = {ME}",
    ),
    "reminders": (
        f"DELETE FROM reminders WHERE user_id = {ME}",
    ),
    "saved_messages": (
        f"DELETE FROM saved_messages WHERE user_id = {ME}",
    ),
    "activity": (
        f"DELETE FROM member_levels WHERE member_id = {ME}",
        f"DELETE FROM economy_wallets WHERE member_id = {ME}",
        f"DELETE FROM economy_members WHERE member_id = {ME}",
        # Anonymous rather than deleted: the shop counts its sales to manage its
        # stock. An order not delivered yet and a temporary role still running keep
        # their owner, or they would never be settled.
        f"UPDATE economy_purchases SET member_id = 0, note = NULL WHERE member_id = {ME} "
        "AND (status IN ('refunded', 'expired') OR (status = 'done' AND expires_at IS NULL))",
        f"DELETE FROM activity_invites WHERE member_id = {ME} OR inviter_id = {ME}",
        f"DELETE FROM recruitment_applications WHERE user_id = {ME}",
        f"DELETE FROM manage_onboarding_founders WHERE user_id = {ME}",
    ),
    "messages": (
        "UPDATE interserver_messages SET content = NULL, author_username = NULL "
        f"WHERE author_id = {ME}",
    ),
    "notifications": (
        f"DELETE FROM notifications n WHERE recipient_type = 'discord_user' "
        f"AND recipient_id = {ME} "
        f"AND COALESCE(source_service, '') NOT IN ({_KEPT_SERVICES_SQL}) "
        "AND NOT EXISTS (SELECT 1 FROM notification_reports r WHERE r.notification_id = n.id)",
        f"DELETE FROM manage_onboarding_arrivals WHERE user_id = {ME}",
    ),
    "support": (
        # Exchanges with the team. An open request stays until it is answered.
        f"DELETE FROM support_requests WHERE user_id = {ME} AND status = 'resolved'",
        f"DELETE FROM submissions WHERE discord_id = {ME}",
        f"UPDATE ticket_ratings SET rated_by = 0, comment = NULL WHERE rated_by = {ME}",
    ),
    "altguard": (
        # Not altguard_members: "gates" sends the person back to verification,
        # and a refusal stays.
        f"UPDATE altguard_verifications SET score = NULL, reasons = '[]'::jsonb WHERE user_id = {ME}",
    ),
    "technical": (
        f"DELETE FROM errors WHERE user_id = {ME}",
        f"UPDATE api_calls SET user_id = NULL, quota_targets = NULL WHERE user_id = {ME}",
        f"DELETE FROM stats_events WHERE user_id = {ME}",
    ),
}
