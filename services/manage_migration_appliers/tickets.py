"""Tickets and ModMail: save the config, take the open tickets over, copy the
transcripts.

A ticket goes: Manage gives Moddy access -> row -> Moddy's action message in the
same channel -> Manage lets go. A ticket that fails stays on Manage; a second
run skips what is already taken. No channel is ever closed or recreated.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import discord

from core.managemigration.base import ConversionError
from core.managemigration.converters.tickets import available
from services.manage_client import ManageError
from utils.guild_language import guild_locale
from utils.i18n import t
from utils.members import get_or_fetch_member

from . import apply_config, with_state
from ._transcripts import import_transcripts

logger = logging.getLogger("moddy.managemigration")

_MAX_NOTES = 3500
#: Category made for tickets that had none on Manage.
_CATEGORY = "Tickets"


async def _ensure_destination(guild, conversion) -> None:
    """Manage opened tickets outside any Discord category, Moddy needs one.

    Without it the panel would show nothing while Manage stops. One private
    category is made (or found again); refused, the module stays on Manage."""
    if conversion.paused:
        return
    orphans = [c for p in conversion.config["panels"]
               if p["id"].startswith("p_manage") and p.get("enabled")
               for c in p["categories"] if c["enabled"] and not c.get("discord_category_id")]
    if not orphans:
        return
    found = next((c for c in getattr(guild, "categories", []) if c.name == _CATEGORY), None)
    if found is None:
        try:
            found = await guild.create_category(_CATEGORY, overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                                      manage_channels=True)},
                reason="Moddy tickets")
        except discord.HTTPException:
            raise ConversionError("ticket_category_not_created") from None
    for category in orphans:
        category["discord_category_id"] = found.id
    report = conversion.report
    report.missing[:] = [m for m in report.missing if m["code"] != "ticket_category_no_destination"]
    report.miss("ticket_category_created", name=_CATEGORY)


async def apply(bot, guild, conversion) -> None:
    # Counted again once really taken over: a cancel relies on it.
    conversion.report.moved.pop("tickets_open", None)
    await _ensure_destination(guild, conversion)
    await apply_config(bot, guild, "tickets", with_state(conversion))
    if not conversion.paused:
        await _post_panels(bot, guild, conversion)
    await _take_over(bot, guild, conversion, "tickets_open")
    await import_transcripts(bot, guild, "ticket", conversion.report)


async def apply_modmail(bot, guild, conversion) -> None:
    conversion.report.moved.pop("modmail_open", None)
    # An older tickets module would drop ``modmail`` and Manage would stop
    # answering: better to fail and stay there.
    if not available(bot.module_manager):
        raise ConversionError("modmail_unsupported")
    # The state belongs to the whole module: a ModMail that was off is switched
    # off in its own entry and must not pause the panels.
    stored = bot.module_manager.stored_modules(await bot.db.get_guild(guild.id), guild.id)
    state = (stored.get("tickets") or {}).get("state")
    config = dict(conversion.config)
    # A live ModMail must run even when the panels were off (they are not posted).
    config["state"] = (state or "paused") if conversion.paused else "active"
    if conversion.paused:
        config["modmail"] = {**config["modmail"], "enabled": False}
    await apply_config(bot, guild, "tickets", config)
    if not conversion.paused:
        module = await bot.module_manager.get_module_instance(guild.id, "tickets")
        if module is not None and config["modmail"].get("channel_id") \
                and not module.modmail.get("message_id"):
            if await module.refresh_panel(module.modmail) is None:
                conversion.report.miss("ticket_panel_failed")
    await _take_over(bot, guild, conversion, "modmail_open")
    await import_transcripts(bot, guild, "modmail", conversion.report)


async def _post_panels(bot, guild, conversion) -> None:
    """The panel is posted by the module itself, once."""
    module = await bot.module_manager.get_module_instance(guild.id, "tickets")
    if module is None:
        return
    ours = {p["id"] for p in conversion.config["panels"] if p["id"].startswith("p_manage")}
    for panel in module.panels:
        if panel["id"] not in ours or panel.get("message_id") or not panel.get("enabled"):
            continue
        if await module.refresh_panel(panel) is None:
            conversion.report.miss("ticket_panel_failed")


async def _take_over(bot, guild, conversion, counter: str) -> None:
    rows = conversion.rows.get("tickets") or []
    conversion.report.moved.pop(counter, None)
    if not rows:
        return
    client = bot.manage_migration.client
    existing, todo = [], []
    for row in rows:
        if await bot.db.get_ticket_by_channel(row["channel_id"]):
            existing.append(row["channel_id"])
        elif guild.get_channel(row["channel_id"]) is None:
            conversion.report.miss("channel_deleted", id=str(row["channel_id"]))
        else:
            todo.append(row)

    granted = set()
    if todo:
        try:
            answer = await client.grant_tickets(guild.id, guild.me.id,
                                                [r["channel_id"] for r in todo])
        except ManageError:
            raise ConversionError("manage_unreachable") from None
        granted = {int(c) for c in answer.get("granted") or []}

    taken = []
    for row in todo:
        channel_id = row["channel_id"]
        if channel_id not in granted:
            conversion.report.miss("ticket_left", id=str(channel_id))
            continue
        try:
            await _take(bot, guild, conversion, row)
        except Exception:  # noqa: BLE001 - this one stays on Manage
            logger.warning("Ticket %s of %s not taken over", channel_id, guild.id,
                           exc_info=True)
            conversion.report.miss("ticket_left", id=str(channel_id))
            continue
        taken.append(channel_id)

    # ``existing`` too: a previous run may have stopped before the release.
    release = existing + taken
    if release:
        try:
            answer = await client.release_tickets(guild.id, release)
            failed = answer.get("failed") or []
        except ManageError:
            failed = release
        for item in failed:
            ident = item.get("channelId") if isinstance(item, dict) else item
            conversion.report.miss("ticket_release_failed", id=str(ident))
    if release:
        conversion.report.count(counter, len(release))


async def _take(bot, guild, conversion, row) -> None:
    """One ticket. Raises with nothing left behind when it cannot be done."""
    from modules.tickets import default_open_message, locate_category, render_text
    from utils.ticket_views import TicketClosedView, build_ticket_message

    channel = guild.get_channel(row["channel_id"])
    extra = {"source": "modmail"} if row["source"] == "modmail" else {}
    ticket = await bot.db.create_ticket(
        guild_id=guild.id, channel_id=channel.id, panel_id=row["panel_id"],
        category_id=row["category_id"], owner_id=row["owner_id"], number=row["number"],
        **extra)
    if not ticket:
        raise RuntimeError("no ticket row")
    try:
        if row["opened_at"]:
            await bot.db.set_imported_ticket_date(channel.id, row["opened_at"])
        if row["claimed_by"]:
            await bot.db.set_ticket_claim(channel.id, row["claimed_by"])
        if row["escalated"]:
            await bot.db.set_escalated(channel.id, True)
        if row["status"] == "closed":
            await bot.db.set_ticket_status(channel.id, "closed", actor_id=row["closed_by"])
        ticket = await bot.db.get_ticket_by_channel(channel.id)

        config = conversion.config
        _, category = locate_category(config, row["panel_id"], row["category_id"])
        if category is None:
            raise RuntimeError(f"no category {row['category_id']} in {row['panel_id']}")
        # The stored form, with every key the views read.
        from modules.tickets import normalize_category
        category = normalize_category(category)
        locale = await guild_locale(bot, guild)
        owner = await get_or_fetch_member(guild, row["owner_id"]) or SimpleNamespace(
            mention=f"<@{row['owner_id']}>", name=str(row["owner_id"]),
            display_name=str(row["owner_id"]))
        if row["status"] == "closed":
            view = TicketClosedView(ticket, category, None, None,
                                    category.get("close_message"), locale)
        else:
            notice = t("manage_migration.tickets.taken_over", locale=locale)
            body = render_text(category.get("open_message") or default_open_message(locale),
                               member=owner, guild=guild, category=category,
                               number=ticket["number"], channel=channel)
            view = build_ticket_message(ticket, category, f"{notice}\n---\n{body}"[:3900],
                                        locale=locale)
        message = await channel.send(view=view,
                                     allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        await bot.db.delete_ticket(channel.id)
        raise

    if row["number"] and ticket["number"] != row["number"]:
        conversion.report.miss("ticket_number_changed", old=row["number"], new=ticket["number"])
    service = getattr(bot, "tickets", None)
    if service is not None and row["status"] == "open":
        service.remember_open_ticket(channel.id)
    # From here the ticket is Moddy's: the rest is best effort.
    try:
        await message.pin(reason="Moddy tickets: control message")
    except discord.HTTPException:
        logger.info("Could not pin in ticket %s", channel.id)
    await _post_notes(channel, row["notes"], locale, conversion)


async def _post_notes(channel, notes, locale: str, conversion) -> None:
    """ModMail's staff notes, in the staff channel (a bot message is never
    relayed to the member)."""
    lines = []
    for note in notes:
        content = " ".join(str(note.get("content") or "").split())
        if content:
            author = f"<@{note['author_id']}>" if note.get("author_id") else "-"
            lines.append(f"{author}: {content}")
    if not lines:
        return
    title = t("manage_migration.tickets.notes", locale=locale)
    view = discord.ui.LayoutView()
    view.add_item(discord.ui.Container(discord.ui.TextDisplay(
        f"**{title}**\n" + "\n".join(lines)[:_MAX_NOTES])))
    try:
        await channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        conversion.report.miss("modmail_notes_failed", id=str(channel.id))


APPLIERS = {"tickets": apply, "modmail": apply_modmail}
