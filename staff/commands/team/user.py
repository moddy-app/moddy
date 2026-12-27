"""`/team user` — everything Moddy knows about a user.

One card for the whole staff surface: the Discord account, the Moddy row
behind it (email, Stripe customer, first seen), the subscription, the staff
roles, the attributes, the global sanction level, the cases opened against
them and the notifications Moddy sent them.

The email, the Stripe customer and the stored preferences are personal data,
so that one section is only rendered for staffers holding the ``user_lookup``
node (see ``utils/staff_role_permissions.py``). Everything else stays
available to every staff member, as it has always been, and the invocation
goes through the usual staff audit log either way.

The buttons under the card (subscription, moderation, badges…) are declared in
``staff/framework/layout.py``.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from moddy.ui import Collapsible, CollapsibleItem
from staff.framework import (
    StaffCommand, SlashOption, staff_command, design, CommandType, parse_user_id,
)
from staff.framework import badges, cards
from utils import emojis, global_sanctions
from utils.i18n import t
from utils.staff_permissions import StaffRole, has_staff_node
from utils.staff_role_permissions import (
    ROLE_PERMISSIONS_MAP, get_permission_label, get_role_display_name,
)

logger = logging.getLogger("moddy.staff.team.user")

#: How many recent notifications the panel summarizes.
_NOTIFICATION_SAMPLE = 25

#: Node unlocking the personal-data section (email, billing, preferences).
SENSITIVE_NODE = "user_lookup"


def _stamp(moment: Optional[datetime], style: str = "R") -> str:
    """``<t:…>`` for a datetime, ``—`` when there is none."""
    if not moment:
        return "`—`"
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return f"<t:{int(moment.timestamp())}:{style}>"


def _code(value: Any) -> str:
    """Backtick a dynamic value (docs/guides/DESIGN.md rule), ``—`` when empty."""
    text = str(value) if value not in (None, "") else "—"
    return f"`{text}`"


async def _safe(coro, default):
    """Await a DB call, degrading to ``default`` instead of failing the panel.

    One unavailable table must not cost the staffer the eight other sections.
    """
    try:
        return await coro
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("user lookup: %s", exc, exc_info=True)
        return default


@staff_command
class UserCommand(StaffCommand):
    command_type = CommandType.STAFF
    name = "user"
    aliases = ("whois",)
    description = "A person: account, subscription, cases, sanctions, badges, staff role."
    options = [
        SlashOption("user", "user", "Who.", required=True),
    ]

    def parse_message(self, raw: str) -> dict:
        return {"user_id": (raw or "").strip()}

    async def execute(self, ctx):
        bot = ctx.bot
        locale = ctx.locale

        target = ctx.opt("user")
        user_id = target.id if target else parse_user_id(ctx.opt("user_id") or "")
        if not user_id:
            await ctx.send(view=design.invalid_usage(locale, "@Moddy t.user <@user|id>"))
            return

        await ctx.defer()

        try:
            user = await bot.fetch_user(user_id)
        except discord.NotFound:
            await ctx.send(view=design.error(
                t("staff.team.user_notfound_title", locale=locale),
                t("staff.team.user_notfound", locale=locale, id=f"`{user_id}`"),
            ))
            return

        if not bot.db:
            await ctx.send(view=design.error(
                t("staff.common.error.title", locale=locale),
                t("staff.team.user.no_db", locale=locale),
            ))
            return

        from utils.subscription import get_subscription

        (record, staff_perms, subscription, sub_servers, cases_total, cases_open,
         scopes, global_actions, notifications, may_see_personal) = await asyncio.gather(
            _safe(bot.db.find_user(user_id), {}),
            _safe(bot.db.get_staff_permissions(user_id), {}),
            _safe(get_subscription(bot, user_id), None),
            _safe(bot.db.get_subscription_servers(user_id), []),
            _safe(bot.db.count_subject_cases("discord_user", user_id), 0),
            _safe(bot.db.count_subject_cases("discord_user", user_id, "open"), 0),
            _safe(bot.db.list_subject_scopes("discord_user", user_id), []),
            _safe(bot.db.list_active_global_actions("discord_user", user_id), []),
            _safe(bot.db.list_notifications(recipient_id=user_id, limit=_NOTIFICATION_SAMPLE), []),
            _safe(has_staff_node(bot, ctx.author.id, SENSITIVE_NODE), False),
        )

        attributes = (record or {}).get("attributes") or {}
        verification = ((record or {}).get("data") or {}).get("verification") or {}
        rendered, orgs, tier = badges.render_name(user, attributes, verification)

        header = rendered
        if tier == "org_member" and orgs:
            header += f"\n-# {t('staff.common.affiliation', locale=locale, orgs=', '.join(orgs))}"
        header += f"\n`{user.id}` · {_stamp(user.created_at, 'D')}"

        level = global_sanctions.level_from_actions(
            action["action"] for action in (global_actions or []))
        level_name = _level_name(level, locale)

        sections = [
            _identity_section(bot, user, locale),
            _account_section(record, attributes, may_see_personal, locale),
            _subscription_section(subscription, sub_servers, locale),
            _moderation_section(level, level_name, global_actions, cases_total,
                                cases_open, scopes, locale),
            _staff_section(staff_perms, locale),
            _notifications_section(notifications, locale),
        ]

        view = BaseView()
        container = design.make_container("primary")
        container.add_item(ui.TextDisplay(design.title_line(
            emojis.MANAGE_USER, t("staff.team.user.title", locale=locale))))
        container.add_item(ui.TextDisplay(header))
        # A sanction in force is never folded away.
        if level_name:
            container.add_item(ui.TextDisplay(
                f"{global_sanctions.level_emoji(level)} "
                f"**{t('staff.team.user.global_level', locale=locale)}:** `{level_name}`"))
        # No Separator around a Collapsible: Discord draws its own line.
        container.add_item(Collapsible(*[s for s in sections if s]))
        if may_see_personal:
            container.add_item(ui.TextDisplay(
                f"-# {t('staff.team.user.privacy', locale=locale)}"))
        view.add_item(container)
        await ctx.send(view=cards.attach(ctx, view, "user", user_id))


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #

def _item(label: str, summary: str, *texts: str) -> CollapsibleItem:
    """One fold: its title, the answer readable while closed, then the detail.

    Discord draws both lines as plain text: no markdown, no custom emoji.
    """
    if len(summary) > 100:
        summary = summary[:99] + "…"
    return CollapsibleItem(*[ui.TextDisplay(text) for text in texts],
                           label=label[:100], description=summary)


def _level_name(level, locale: str) -> Optional[str]:
    """The global sanction level in words, ``None`` when nothing is in force."""
    if level is global_sanctions.GlobalLevel.NONE:
        return None
    return t(f"global_sanctions.level.{level.value}", locale=locale)


def _identity_section(bot, user: discord.abc.User, locale: str) -> CollapsibleItem:
    shared = sum(1 for guild in bot.guilds if guild.get_member(user.id))
    shared_label = t('staff.team.user.shared', locale=locale)
    return _item(
        t('staff.team.user.basic', locale=locale),
        f"@{user.name} · {shared_label}: {shared}",
        f"**ID:** `{user.id}`\n"
        f"**{t('staff.team.user.username', locale=locale)}:** `@{user.name}`\n"
        f"**{t('staff.team.user.bot', locale=locale)}:** `{t('staff.common.yes' if user.bot else 'staff.common.no', locale=locale)}`\n"
        f"**{t('staff.team.user.created', locale=locale)}:** {_stamp(user.created_at)}\n"
        f"**{shared_label}:** `{shared}`",
    )


def _account_section(record: Dict[str, Any], attributes: Dict[str, Any],
                     may_see_personal: bool, locale: str) -> CollapsibleItem:
    """The Moddy row. Email / billing / preferences need the node."""
    lines = [
        f"**{t('staff.team.user.first_seen', locale=locale)}:** {_stamp((record or {}).get('created_at'))}",
        f"**{t('staff.team.user.updated', locale=locale)}:** {_stamp((record or {}).get('updated_at'))}",
    ]
    if not may_see_personal:
        lines.append(f"-# {t('staff.team.user.restricted', locale=locale)}")
    else:
        data = (record or {}).get("data") or {}
        email = (record or {}).get("email")
        lines.insert(0, f"**{t('staff.team.user.email', locale=locale)}:** {_code(email)}")
        lines.insert(1, f"**Stripe:** {_code((record or {}).get('stripe_customer_id'))}")
        if data.get("reminder_timezone"):
            lines.append(f"**{t('staff.team.user.timezone', locale=locale)}:** "
                         f"{_code(data['reminder_timezone'])}")
        if not email:
            lines.append(f"-# {t('staff.team.user.no_email', locale=locale)}")

    label = t('staff.team.attributes', locale=locale)
    none = t('staff.team.none', locale=locale)
    values = " • ".join(f"`{key}`" + (f": `{val}`" if val is not True else "")
                        for key, val in attributes.items())
    return _item(
        t('staff.team.user.moddy_account', locale=locale),
        f"{label}: {', '.join(attributes) or none}",
        "\n".join(lines),
        f"**{label}**\n{values or f'-# {none}'}",
    )


def _subscription_section(subscription: Optional[Dict[str, Any]],
                          servers: List[Dict[str, Any]], locale: str) -> CollapsibleItem:
    active = bool(subscription and subscription.get("is_active"))
    dot = emojis.GREEN_STATUS if active else emojis.RED_STATUS
    status = t("staff.team.subscription.active" if active else "staff.team.subscription.inactive",
               locale=locale)
    summary = status
    lines = [f"{dot} {status}"]
    if active:
        tier = subscription.get('tier') or 'Moddy Max'
        summary += f" · {tier}"
        lines[0] += f" — `{tier}`"
    if subscription and subscription.get("expires_at"):
        lines.append(f"**{t('staff.team.subscription.expires', locale=locale)}:** "
                     f"{_stamp(subscription['expires_at'], 'f')} ({_stamp(subscription['expires_at'])})")
    servers_label = t('staff.team.subscription.servers', locale=locale)
    lines.append(f"**{servers_label}:** `{len(servers)}/5`"
                 + ("\n" + "\n".join(f"-# `{s['server_id']}` — {_stamp(s.get('added_at'), 'D')}"
                                     for s in servers[:5]) if servers else ""))
    return _item(
        t('staff.team.subscription.title', locale=locale),
        f"{summary} · {servers_label}: {len(servers)}/5",
        "\n".join(lines),
    )


def _moderation_section(level, level_name: Optional[str], global_actions: List[Dict[str, Any]],
                        total: int, open_count: int, scopes: List[Dict[str, Any]],
                        locale: str) -> CollapsibleItem:
    cases = t('staff.team.user.cases', locale=locale)
    cases_open = t('staff.team.user.cases_open', locale=locale)
    lines = [
        f"{global_sanctions.level_emoji(level)} "
        f"**{t('staff.team.user.global_level', locale=locale)}:** "
        f"`{level_name or t('staff.team.none', locale=locale)}`"
    ]
    expiries = [action.get("expires_at") for action in (global_actions or [])
                if action.get("expires_at")]
    if expiries:
        lines.append(f"-# {t('staff.team.user.global_expires', locale=locale)} "
                     f"{_stamp(min(expiries), 'f')}")
    lines.append(
        f"**{cases}:** `{total}` ({cases_open} `{open_count}`) — "
        f"`{len(scopes or [])}` {t('staff.team.user.cases_scopes', locale=locale)}"
    )
    return _item(
        t('staff.team.user.moderation', locale=locale),
        f"{cases}: {total} ({cases_open} {open_count})",
        "\n".join(lines),
    )


def _staff_section(staff_perms: Dict[str, Any], locale: str) -> Optional[CollapsibleItem]:
    """The roles, then what each one was given, one block per role."""
    roles = (staff_perms or {}).get("roles") or []
    if not roles:
        return None
    none = t('staff.team.none', locale=locale)
    blocks = []
    for role in roles:
        lines = [f"{badges.role_badge(role)} **{get_role_display_name(role, locale)}**".strip()]
        allowed = ROLE_PERMISSIONS_MAP.get(role)
        if allowed:
            picked = ((staff_perms or {}).get("role_permissions") or {}).get(role) or []
            held = [get_permission_label(node, locale) for node in allowed if node in picked]
            if len(held) == len(allowed):
                lines.append(f"-# {t('staff.team.user.all_permissions', locale=locale, count=len(held))}")
            else:
                lines[0] += f" · `{len(held)}/{len(allowed)}`"
                lines.append("\n".join(f"- {label}" for label in held) or f"-# {none}")
        blocks.append("\n".join(lines))
    denied = (staff_perms or {}).get("denied_commands") or []
    if denied:
        blocks.append(f"**{t('staff.team.user.denied', locale=locale)}:** "
                      + " • ".join(f"`{cmd}`" for cmd in denied))
    blocks.append(f"-# {t('staff.team.user.staff_since', locale=locale)} "
                  f"{_stamp((staff_perms or {}).get('created_at'))}")
    return _item(
        t('staff.team.user.staff', locale=locale),
        ", ".join(get_role_display_name(role, locale) for role in roles),
        *blocks,
    )


def _notifications_section(notifications: List[Dict[str, Any]], locale: str) -> CollapsibleItem:
    label = t('staff.team.user.notifications', locale=locale)
    recent = t('staff.team.user.notifications_recent', locale=locale)
    if not notifications:
        none = t('staff.team.none', locale=locale)
        return _item(label, f"{recent}: 0", f"-# {none}")
    shown = len(notifications)
    count = f"{shown}{'+' if shown >= _NOTIFICATION_SAMPLE else ''}"
    latest = notifications[0]
    return _item(label, f"{recent}: {count}", "\n".join([
        f"**{recent}:** `{count}`",
        f"-# {t('staff.team.user.notifications_last', locale=locale)} "
        f"`{latest.get('kind') or '—'}` — {_stamp(latest.get('created_at'))}",
        f"-# `{latest.get('id')}`",
    ]))
