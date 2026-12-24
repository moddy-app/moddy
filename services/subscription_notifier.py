"""Subscription lifecycle DMs: started, renewed, cancelled, payment issue…

The backend owns the subscription and publishes one event per change on
``moddy:subscription:updates``; ``bot.py::_handle_subscription_event`` calls
:func:`send_subscription_dm` for each of them. Invoices are a different message,
written by Stripe's rules: ``services/invoice_notifier.py``.

There is no interaction here, so the language is the one the person forced in
``/preferences``, English otherwise.

See docs/integration/SUBSCRIPTION_SCHEMA.md.
"""

from __future__ import annotations

import logging

import discord
from discord import ui

from cogs.error_handler import BaseView
from notifications.models import NotificationContent, NotificationSource
from utils.emojis import PREMIUM
from utils.i18n import t
from utils.user_preferences import get_language_override

logger = logging.getLogger("moddy.subscription_notifier")

EVENTS = ("subscription_started", "subscription_renewed", "subscription_cancelled",
          "subscription_updated", "subscription_upgraded", "subscription_downgraded",
          "payment_late")
#: The events after which there are servers to pick.
WITH_SERVER_SELECTION = ("subscription_started", "subscription_upgraded")

MANAGE_URL = "https://dashboard.moddy.app/billing"
SELECT_URL = "https://dashboard.moddy.app/select-premium-servers"
SUPPORT_URL = "https://moddy.app/support"
ACCENT_COLOR = 0x245F9F
STARTED_ICON = "<a:GemStone_animated:1509243505845731389>"
STARTED_GIF = "https://media.tenor.com/eaDPAe9OLSoAAAAM/cat-kissing.gif"


def build_content(event: str, *, locale: str = "en-US") -> NotificationContent:
    """The uniform payload of one lifecycle event."""
    key = "commands.subscription.lifecycle"
    links = [{"label": t(f"{key}.button_manage", locale=locale), "url": MANAGE_URL}]
    if event in WITH_SERVER_SELECTION:
        links.append({"label": t(f"{key}.button_select", locale=locale), "url": SELECT_URL})
    links.append({"label": t(f"{key}.button_support", locale=locale), "url": SUPPORT_URL})
    return NotificationContent(
        title=t(f"{key}.{event}.title", locale=locale),
        body=t(f"{key}.{event}.body", locale=locale),
        icon=STARTED_ICON if event == "subscription_started" else PREMIUM,
        accent_color=ACCENT_COLOR,
        links=links,
        footer=t(f"{key}.{event}.footer", locale=locale),
        template_id=f"subscription.{event}",
    )


def build_view(event: str, *, locale: str = "en-US") -> BaseView:
    """The card: link buttons only, so there is nothing to persist."""
    content = build_content(event, locale=locale)
    container = ui.Container(
        ui.TextDisplay(f"### {content.icon} {content.title}\n{content.body}"),
        accent_colour=discord.Colour(ACCENT_COLOR),
    )
    if event == "subscription_started":
        container.add_item(ui.MediaGallery(discord.MediaGalleryItem(media=STARTED_GIF)))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    container.add_item(ui.TextDisplay(f"-# {content.footer}"))

    row = ui.ActionRow()
    for link in content.links:
        row.add_item(ui.Button(label=link["label"], url=link["url"],
                               style=discord.ButtonStyle.link))
    view = BaseView()
    view.add_item(container)
    view.add_item(row)
    return view


async def send_subscription_dm(bot, user_id: int, event: str) -> bool:
    """DM one lifecycle event. Never raises; returns whether it was delivered."""
    if event not in EVENTS:
        logger.warning("Unknown subscription event %r", event)
        return False
    context = {"user_id": user_id, "event": event}
    try:
        user = bot.get_user(user_id) or await bot.fetch_user(user_id)
        locale = get_language_override(user_id) or "en-US"
        result = await bot.notifications.send_dm(
            user,
            content=build_content(event, locale=locale),
            source=NotificationSource.service("subscription"),
            view=build_view(event, locale=locale),
            locale=locale,
        )
    except discord.NotFound:
        logger.warning("Subscription DM: user %s not found", user_id, extra=context)
        return False
    except Exception as exc:  # noqa: BLE001 - never raises into the Pub/Sub loop
        logger.error("Subscription DM %s to %s failed: %s", event, user_id, exc,
                     exc_info=True, extra=context)
        return False

    if result.delivered:
        logger.info("Subscription DM %s sent to %s", event, user_id, extra=context)
    elif result.forbidden:
        logger.info("Subscription DM %s: %s has closed DMs", event, user_id, extra=context)
    else:
        logger.error("Subscription DM %s to %s failed: %s", event, user_id, result.error,
                     extra=context)
    return result.delivered
