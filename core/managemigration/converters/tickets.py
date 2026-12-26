"""Manage's tickets and ModMail -> the ``tickets`` module (MDY-158).

ModMail is a later addition to the module (``modules.tickets.modmail``): the
converter waits until the registered module declares it (:func:`available`).
Open tickets become rows of ``tickets``; their channels are never recreated.
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Mapping, Optional

from core.managemigration.base import (Conversion, Converter, GuildView, ModuleReport, integer,
                                       moment, snowflake, snowflakes, text, usable_channel)

MODULE_ID = "tickets"

PANEL_ID = "p_manage"
FREE_PANELS, PREMIUM_PANELS = 3, 10
FREE_CATEGORIES, PREMIUM_CATEGORIES = 5, 15
NAME, DESCRIPTION, TITLE, PANEL_TEXT, MESSAGE, CHANNEL_NAME = 60, 100, 100, 2000, 2000, 90
MAX_OPEN = 10
_TEXT = ("text", "news")
_MEMBER_PERMS = ["view"]
_ADMIN_PERMS = ["admin"]


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _roles(value: Any, view: GuildView, report: ModuleReport) -> List[int]:
    kept = []
    for role in snowflakes(value):
        if role not in view.roles:
            report.miss("role_deleted", id=str(role))
        elif role not in kept:
            kept.append(role)
    return kept


def _color(value: Any) -> Optional[int]:
    if isinstance(value, int) and 0 <= value <= 0xFFFFFF:
        return value
    try:
        number = int(str(value).lstrip("#"), 16)
    except (TypeError, ValueError):
        return None
    return number if 0 <= number <= 0xFFFFFF else None


def _name_format(value: Any) -> str:
    return str(value or "ticket-{user}").replace("{user}", "{username}")[:CHANNEL_NAME]


def category_id(index: Any) -> str:
    return f"c_mg{index}"[:32]


def _category(raw: Mapping[str, Any], index: int, view: GuildView, report: ModuleReport,
              max_open: int) -> Dict[str, Any]:
    name = text(raw.get("buttonLabel") or raw.get("name"), NAME) or f"Ticket {index + 1}"
    destination = usable_channel(view, raw.get("discordCategoryId"), report, "category")
    if destination is None:
        report.miss("ticket_category_no_destination", category=name)
    permissions = {str(r): list(_MEMBER_PERMS)
                   for r in _roles(raw.get("accessRoles"), view, report)}
    permissions.update({str(r): list(_ADMIN_PERMS)
                        for r in _roles(raw.get("adminRoles"), view, report)})
    welcome = _map(raw.get("welcomeEmbed"))
    title = str(welcome.get("title") or "").strip()
    body = str(welcome.get("description") or "").strip()
    message = "\n\n".join(p for p in (f"### {title}" if title else "", body) if p)
    if any(welcome.get(k) for k in ("thumbnail", "image", "color")):
        report.miss("ticket_message_style")
    if raw.get("extraFields"):
        report.miss("ticket_form_fields", category=name)
    if raw.get("enableDraftMode"):
        report.miss("ticket_draft_mode", category=name)
    emoji = str(raw.get("emoji") or "").strip()
    return {
        "id": category_id(raw.get("index", index)),
        "name": name,
        "emoji": emoji[:64] or None,
        "description": text(raw.get("description"), DESCRIPTION) or None,
        "discord_category_id": destination,
        "ping_role_ids": _roles(raw.get("pingRoles"), view, report),
        "ping_staff_roles": False,
        "permissions": permissions,
        "open_message": message[:MESSAGE] or None,
        # Manage lets the opener close; here the opener asks for it.
        "buttons": ["close", "claim", "escalate", "participants", "close_request"],
        "claim_enabled": True,
        "name_format": _name_format(raw.get("channelNameFormat")),
        "max_open_per_user": max_open,
        "enabled": True,
    }


def _settings(existing: Mapping[str, Any], log_channel: Optional[int]) -> Dict[str, Any]:
    stored = existing.get("settings")
    if isinstance(stored, Mapping):
        out = dict(stored)
        out.setdefault("log_channel_id", None)
        out["log_channel_id"] = out["log_channel_id"] or log_channel
        return out
    # Manage keeps a closed channel (reopen / delete) and asks for no rating.
    return {"log_channel_id": log_channel, "transcripts_enabled": True,
            "transcript_retention_days": 0, "closure_detection_enabled": False,
            "rating_enabled": False, "keep_channel_on_close": True}


def convert_tickets(data: Mapping[str, Any], view: GuildView,
                    report: ModuleReport) -> Conversion:
    data = _map(data)
    cfg = _map(data.get("config"))
    existing = _map(view.modules.get(MODULE_ID))
    panels_data = _map(data.get("panels"))

    wanted_open = integer(cfg.get("maxOpenTicketsPerUser"), 0, 0, 10 ** 6)
    max_open = min(wanted_open, MAX_OPEN) if wanted_open else MAX_OPEN
    if max_open != wanted_open:
        report.miss("ticket_max_open", count=max_open)
    for key, code in (("autoCloseHours", "ticket_auto_close"),
                      ("escalateAfterMinutes", "ticket_auto_escalation"),
                      ("openCooldownSeconds", "ticket_cooldown"),
                      ("blacklist", "ticket_blacklist")):
        if cfg.get(key):
            report.miss(code)

    categories = []
    seen: Dict[str, int] = {}
    for position, raw in enumerate(_list(cfg.get("categories"))):
        category = _category(_map(raw), position, view, report, max_open)
        if category["id"] in seen:
            category["id"] = category_id(f"x{position}")
        seen[category["id"]] = position
        categories.append(category)

    previous = {p.get("id"): p for p in _list(existing.get("panels")) if isinstance(p, Mapping)}
    others = [p for pid, p in previous.items() if not str(pid).startswith(PANEL_ID)]
    max_panels = PREMIUM_PANELS if view.premium else FREE_PANELS
    per_panel = PREMIUM_CATEGORIES if view.premium else FREE_CATEGORIES
    room = max(max_panels - len(others), 0)
    chunks = [categories[i:i + per_panel] for i in range(0, len(categories), per_panel)]
    if len(chunks) > room:
        report.miss("ticket_categories_limited",
                    count=sum(len(c) for c in chunks[room:]))
        chunks = chunks[:room]

    setup = _map(cfg.get("setupEmbed"))
    if any(setup.get(k) for k in ("thumbnail", "image")):
        report.miss("ticket_message_style")
    channel = usable_channel(view, panels_data.get("channelId"), report, *_TEXT)
    if channel is None and chunks:
        report.miss("ticket_panel_missing")
    elif panels_data.get("messageId"):
        report.miss("ticket_old_panel")
    select = cfg.get("openingType") == "select" and cfg.get("panelType") != "simple"
    panels = []
    for number, chunk in enumerate(chunks, start=1):
        panel_id = PANEL_ID if number == 1 else f"{PANEL_ID}{number}"
        panels.append({
            "id": panel_id,
            "name": "Tickets" if number == 1 else f"Tickets {number}",
            "channel_id": channel,
            # A second run must replace the message it posted, not add one.
            "message_id": _map(previous.get(panel_id)).get("message_id"),
            "title": text(setup.get("title"), TITLE) or None,
            "description": text(setup.get("description"), PANEL_TEXT) or None,
            "accent_color": _color(setup.get("color")),
            "style": "select" if select else "buttons",
            "enabled": channel is not None,
            "categories": chunk,
        })

    config = dict(existing)
    config["panels"] = others + panels
    config["settings"] = _settings(existing, usable_channel(
        view, cfg.get("logsChannelId"), report, *_TEXT))

    where = {c["id"]: (p["id"], c["id"]) for p in panels for c in p["categories"]}
    by_name = {c["name"]: (p["id"], c["id"]) for p in panels for c in p["categories"]}
    raw_names = {str(_map(raw).get("name")): category_id(_map(raw).get("index", i))
                 for i, raw in enumerate(_list(cfg.get("categories")))}
    rows = []
    for ticket in _list(data.get("open")):
        ticket = _map(ticket)
        channel_id = snowflake(ticket.get("channelId"))
        owner = snowflake(ticket.get("authorId"))
        if channel_id is None or owner is None:
            continue
        if channel_id not in view.channels:
            report.miss("channel_deleted", id=str(channel_id))
            continue
        if ticket.get("isDraft"):
            # Only its author sees a draft: taking it over would show it to the staff.
            report.miss("ticket_draft_left", id=str(channel_id))
            continue
        name = str(ticket.get("categoryName"))
        found = where.get(category_id(ticket.get("categoryIndex"))) \
            or where.get(raw_names.get(name, "")) or by_name.get(name)
        if found is None:
            report.miss("ticket_category_gone", id=str(channel_id))
            continue
        closed = ticket.get("status") == "closed"
        rows.append({
            "channel_id": channel_id, "owner_id": owner, "number": None,
            "panel_id": found[0], "category_id": found[1], "source": "panel",
            "status": "closed" if closed else "open",
            "claimed_by": snowflake(ticket.get("claimedBy")),
            "escalated": bool(ticket.get("escalated")),
            "opened_at": moment(ticket.get("createdAt")),
            "closed_by": snowflake(ticket.get("closedBy")) if closed else None,
            "notes": [],
        })
    report.count("ticket_categories", sum(len(p["categories"]) for p in panels))
    report.count("tickets_open", len(rows))
    return Conversion(report, config=config, rows={"tickets": rows},
                      # No panel left standing (its channel is gone): kept, paused.
                      paused=not any(p.get("enabled") for p in others + panels))


def modmail_category_id(value: Any) -> str:
    return "c_mm" + hashlib.sha1(str(value).encode()).hexdigest()[:8]


def convert_modmail(data: Mapping[str, Any], view: GuildView,
                    report: ModuleReport) -> Conversion:
    data = _map(data)
    cfg = _map(data.get("config"))
    existing = _map(view.modules.get(MODULE_ID))
    permissions = _map(cfg.get("permissions"))

    def listed(value: Any) -> List[int]:
        kept = []
        for ident in snowflakes(value):
            if ident in view.roles:
                kept.append(ident)
            else:
                report.miss("modmail_member_rights", id=str(ident))
        return kept

    grants: Dict[int, List[str]] = {}

    def grant(roles: List[int], *names: str) -> None:
        for role in roles:
            held = grants.setdefault(role, [])
            held.extend(n for n in names if n not in held)

    staff = _roles(cfg.get("staffRoles"), view, report)
    reply = listed(permissions.get("reply"))
    grant(staff, "view")
    grant(reply, "view")
    grant(listed(permissions.get("manage")), "view", "close", "claim", "staff_thread", "rename",
          "move", "participants")
    grant(listed(permissions.get("admin")), "admin")
    if set(staff) - set(grants_of(grants, "admin")) - set(reply):
        report.miss("modmail_reply_rights")

    destination = usable_channel(view, cfg.get("categoryId"), report, "category")
    pings = _roles(cfg.get("pingRoles"), view, report)
    name_format = _name_format(cfg.get("ticketNameFormat"))
    multi = cfg.get("panelType") == "multi" and _list(cfg.get("categories"))
    sources = _list(cfg.get("categories")) if multi else [{"id": "simple", "label": "Support"}]
    limit = PREMIUM_CATEGORIES if view.premium else FREE_CATEGORIES
    if len(sources) > limit:
        report.miss("ticket_categories_limited", count=len(sources) - limit)

    categories = []
    for raw in sources[:limit]:
        raw = _map(raw)
        opening = str(raw.get("openingMessage") or cfg.get("openingPrompt") or "").strip()
        opening = opening.replace("{guild}", "{server}").replace("{user}", "{username}")
        categories.append({
            "id": modmail_category_id(raw.get("id")),
            "name": text(raw.get("label"), NAME) or "Support",
            "emoji": str(raw.get("emoji") or "").strip()[:64] or None,
            "description": text(raw.get("description"), DESCRIPTION) or None,
            "discord_category_id": destination,
            "ping_role_ids": pings,
            "ping_staff_roles": False,
            "permissions": {str(r): p for r, p in grants.items()},
            "open_message": opening[:MESSAGE] or None,
            "buttons": ["close", "claim", "participants"],
            "claim_enabled": True,
            "name_format": name_format,
            "enabled": True,
        })

    announce = _map(cfg.get("announce"))
    welcome = _map(cfg.get("welcome"))
    channel = usable_channel(view, announce.get("channelId"), report, *_TEXT)
    if welcome:
        report.miss("modmail_dm_panel")
    if integer(cfg.get("maxOpenTicketsPerUser"), 1, 0, 100) > 1:
        report.miss("modmail_one_conversation")
    old = _map(existing.get("modmail"))
    ready = cfg.get("enabled") is True and cfg.get("setupComplete") is not False
    if destination is None:
        report.miss("ticket_category_no_destination", category="ModMail")
    modmail = {
        "id": "modmail", "enabled": ready and destination is not None,
        "staff_guild_id": None, "channel_id": channel,
        "message_id": old.get("message_id"),
        "title": text(announce.get("title"), TITLE) or None,
        "description": text(announce.get("description"), PANEL_TEXT) or None,
        "accent_color": _color(welcome.get("color")),
        "categories": categories,
    }
    config = dict(existing)
    config["modmail"] = modmail
    logs = usable_channel(view, cfg.get("logsChannelId"), report, *_TEXT)
    config["settings"] = _settings(existing, logs)
    if logs and config["settings"]["log_channel_id"] != logs:
        report.miss("modmail_logs_channel")

    known = {c["id"]: c["id"] for c in categories}
    rows = []
    for ticket in _list(data.get("open")):
        ticket = _map(ticket)
        channel_id = snowflake(ticket.get("channelId"))
        owner = snowflake(ticket.get("userId"))
        status = ticket.get("status")
        if channel_id is None or owner is None or status == "deleted":
            continue
        if channel_id not in view.channels:
            report.miss("channel_deleted", id=str(channel_id))
            continue
        if ticket.get("priority"):
            report.miss("modmail_priority")
        closed = status in ("closed", "archived")
        rows.append({
            "channel_id": channel_id, "owner_id": owner,
            "number": integer(ticket.get("number"), 0, 0, 10 ** 9) or None,
            "panel_id": "modmail",
            "category_id": known.get(modmail_category_id(ticket.get("categoryId")),
                                     categories[0]["id"]),
            "source": "modmail", "status": "closed" if closed else "open",
            "claimed_by": snowflake(ticket.get("claimedBy")), "escalated": False,
            "opened_at": moment(ticket.get("openedAt")), "closed_by": None,
            "notes": [{"author_id": snowflake(_map(n).get("authorId") or _map(n).get("by")),
                       "content": str(_map(n).get("content") or _map(n).get("text") or "")}
                      for n in _list(ticket.get("notes"))],
        })
    report.count("modmail_categories", len(categories))
    report.count("modmail_open", len(rows))
    return Conversion(report, config=config, rows={"tickets": rows},
                      paused=not modmail["enabled"])


def grants_of(grants: Mapping[int, List[str]], name: str) -> List[int]:
    return [role for role, names in grants.items() if name in names]


def available(manager: Any) -> bool:
    """Whether the registered tickets module knows about ModMail."""
    module = getattr(manager, "registered_modules", {}).get(MODULE_ID)
    schema = getattr(module, "CONFIG_SCHEMA", None)
    return "modmail" in getattr(schema, "model_fields", {})


CONVERTERS = (
    Converter("tickets", MODULE_ID, convert_tickets),
    Converter("modmail", MODULE_ID, convert_modmail, merges=("tickets",), available=available),
)
