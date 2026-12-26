"""Manage ``economy`` -> Moddy ``economy``, with the server's own currency."""

from __future__ import annotations

import hashlib
import re

from core.activity import sources as activity
from core.economy.money import MAX_BALANCE
from modules.economy import (MAX_CURRENCY_NAME, MAX_DESCRIPTION, MAX_ITEMS, MAX_NAME, MAX_PRICE,
                             SERVER)

from ..base import Conversion, Converter, integer, moment, snowflake, text, usable_role
from ._common import items, mapping, part

#: Manage's default symbol is one of its own application emojis.
MANAGE_EMOJI_ID = "1524204321149812786"
_ITEM_ID = re.compile(r"[\w-]{1,16}", re.ASCII)


def _sources(config) -> dict:
    result = {key: {name: 0 for name in source.amounts}
              for key, source in activity.SOURCES.items()}
    message = mapping(config.get("msgEarn"))
    if message.get("enabled"):
        low = integer(message.get("min"), 2, 0, activity.MAX_AMOUNT)
        result["message"] = {
            "min": low, "max": integer(message.get("max"), 10, low, activity.MAX_AMOUNT),
            "cooldown": integer(message.get("cooldownSeconds"), 30, 0, 3600)}
    voice = mapping(config.get("vocalEarn"))
    if voice.get("enabled"):
        amount = integer(voice.get("perMinute"), 20, 0, activity.MAX_AMOUNT)
        result["voice"] = {"min": amount, "max": amount}
    return result


def _item_id(value, name: str) -> str:
    raw = str(value or "")
    if _ITEM_ID.fullmatch(raw):
        return raw
    return "m" + hashlib.sha256(f"{raw}:{name}".encode()).hexdigest()[:12]


def convert(source, view, report) -> Conversion:
    data, paused = part(source)
    result = Conversion(report=report, paused=paused)
    config = mapping(data.get("config"))

    symbol = text(config.get("symbol"), 64) or None
    if symbol and MANAGE_EMOJI_ID in symbol:
        symbol = None
        report.miss("economy_symbol_default")

    shop, over, seen = [], [], set()
    for entry in items(data.get("shop")):
        name = text(entry.get("name"), MAX_NAME)
        if not name:
            continue
        if snowflake(entry.get("roleId")) is None:
            report.miss("economy_item_no_role", name=name)
            continue
        role = usable_role(view, entry.get("roleId"), report)
        if role is None:
            report.miss("economy_item_no_role", name=name)
            continue
        if role == view.guild_id or role not in view.assignable_roles:
            report.miss("role_not_given", id=str(role))
            continue
        if len(shop) >= MAX_ITEMS:
            over.append(name)
            continue
        item_id = _item_id(entry.get("id"), name)
        if item_id in seen:
            continue
        seen.add(item_id)
        shop.append({"id": item_id, "kind": "role", "name": name,
                     "description": text(entry.get("description"), MAX_DESCRIPTION),
                     "price": integer(entry.get("price"), 1, 1, MAX_PRICE), "role_id": role})
    for name in over:
        report.miss("economy_items_over_limit", name=name, max=MAX_ITEMS)

    balances, capped = {}, 0
    for member in items(data.get("members")):
        user = snowflake(member.get("userId"))
        if user is None:
            continue
        amount = integer(member.get("balance"), 0, 0, 10 ** 18)
        capped += amount > MAX_BALANCE
        daily = moment(member.get("lastDailyAt"))
        balances[user] = {"member_id": user, "balance": min(amount, MAX_BALANCE),
                          "daily_day": daily.date() if daily else None}
    if capped:
        report.miss("economy_balance_capped", count=capped, max=MAX_BALANCE)

    result.config = {
        "currency": SERVER,
        "currency_name": text(config.get("name"), MAX_CURRENCY_NAME, "Argent"),
        "currency_emoji": symbol,
        "sources": _sources(config),
        "daily_amount": integer(config.get("daily"), 100, 0, activity.MAX_AMOUNT),
        "daily_streak": False,
        "level_up_amount": 0,
        "items": shop,
    }
    if balances:
        result.rows["balances"] = list(balances.values())
    report.count("items", len(shop))
    report.count("balances", len(balances))
    return result


CONVERTERS = (Converter("economy", "economy", convert),)
