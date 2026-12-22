"""
Economy module: members earn money by being active and spend it in the shop.

It answers one question, "what can I buy here?". Two currencies to pick from
(``economy/money.py``): Moddy's Oddies, shared by every server and earned under
Moddy's own rules, or the server's, which it names and gives as it likes.

- what earns money: ``activity/`` (shared with Levels), through
  :meth:`EconomyModule.on_activity`, plus the daily gift and level-ups;
- balances, stock, purchases: ``bot.db.economy``;
- buying and delivering: ``services/economy_service.py``;
- commands: ``cogs/economy.py`` through ``services/economy_actions.py``;
- ``/config`` screens: ``modules/configs/economy_config.py``.

See docs/features/ECONOMY.md for the stored config.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets as random_ids
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

from activity import sources as src
from activity.service import ActivityEvent, LevelUp, is_excluded
from economy.money import (
    CURRENCIES, MAX_PRICE, ODDIES, ODDIES_AMOUNTS, ODDIES_DAILY_GIFT, ODDIES_DAILY_LIMIT,
    SERVER, scope_of, today,
)
from levels.card import SHADES
from modules.config_schema import FREE_TEXT, Snowflake
from modules.levels import CARD_BACKGROUNDS, SourceSettings, _ids, _number
from modules.module_manager import ModuleBase
from utils.bot_permissions import (
    channel_map, channel_validation_error, role_assignment_error,
)
from utils.emojis import is_standard_discord_emoji
from utils.i18n import t

logger = logging.getLogger("moddy.modules.economy")

MODULE_ID = "economy"

#: role = given at once; custom = the team delivers it; secret = a hidden text.
KINDS = ("role", "custom", "secret")
ORDER_PERMISSIONS = ["view_channel", "send_messages"]

MAX_ITEMS = 25
MAX_EXCLUDED = 25
MAX_NAME = 60
MAX_DESCRIPTION = 200
MAX_QUESTION = 45                 # the label of a text field, for Discord
MAX_CURRENCY_NAME = 24
MAX_STOCK = 100_000
MAX_DAYS = 365

#: What a server's own currency gives out of the box. Reactions and
#: invitations are the easiest to farm: the server turns them on itself.
DEFAULT_AMOUNTS = {
    "message": {"min": 1, "max": 5},
    "voice": {"min": 1, "max": 3},
    "boost": {"amount": 500},
    "bump": {"amount": 50},
    "starboard": {"amount": 50},
}
ODDIES_SOURCES = src.normalize(ODDIES_AMOUNTS, {})

_EMOJI = re.compile(r"<a?:\w{2,32}:\d{15,22}>")


# --------------------------------------------------------------------------- #
# Stored config
# --------------------------------------------------------------------------- #

class Item(BaseModel):
    """One article of the shop."""

    model_config = {"extra": "allow"}

    id: Optional[str] = Field(None, max_length=16, description="Article id (kept as is).")
    kind: Literal[KINDS] = Field("role", description=(
        "'role' = Moddy gives role_id at once; 'custom' = the team delivers it from the orders "
        "channel; 'secret' = Moddy sends a hidden text, written in /config only."))
    name: str = Field(max_length=MAX_NAME, json_schema_extra=FREE_TEXT,
                      description="Name shown in the shop.")
    description: Optional[str] = Field(None, max_length=MAX_DESCRIPTION,
                                       json_schema_extra=FREE_TEXT,
                                       description="A line under the name.")
    price: int = Field(ge=1, le=MAX_PRICE, description="Price, in the server's currency.")
    role_id: Optional[Snowflake] = Field(None, description="kind 'role': the role sold.")
    days: int = Field(0, ge=0, le=MAX_DAYS, description=(
        "kind 'role': days before Moddy takes the role back; 0 = kept for good."))
    question: Optional[str] = Field(None, max_length=MAX_QUESTION, json_schema_extra=FREE_TEXT,
                                    description=("kind 'custom': what to ask the buyer (a "
                                                 "colour, a text); null = nothing."))
    stock: int = Field(0, ge=0, le=MAX_STOCK, description=(
        "How many are for sale in total, sold ones included; 0 = no limit."))
    per_member: int = Field(0, ge=0, le=MAX_STOCK, description=(
        "How many one member may buy; 0 = no limit."))
    required_role_id: Optional[Snowflake] = Field(
        None, description="Only members with this role may buy it.")


class EconomyConfig(BaseModel):
    """``guilds.data.modules.economy``."""

    model_config = {"extra": "allow"}

    currency: Literal[CURRENCIES] = Field(ODDIES, description=(
        "'oddies' = Moddy's currency: one balance shared by every server, gains fixed by Moddy; "
        "'server' = this server's own currency. Balances of the two never mix, prices keep "
        "their number."))
    currency_name: Optional[str] = Field(
        None, max_length=MAX_CURRENCY_NAME, json_schema_extra=FREE_TEXT,
        description="Name of the server's own currency; null = a default name.")
    currency_emoji: Optional[str] = Field(None, max_length=64, description=(
        "Emoji of the server's own currency; null = its name is written instead."))
    sources: Dict[Literal[tuple(src.SOURCES)], SourceSettings] = Field(
        default_factory=dict, description=(
            "Own currency only: what earns money, per source, and how much."))
    daily_amount: int = Field(100, ge=0, le=src.MAX_AMOUNT, description=(
        "Own currency only: the daily gift; 0 = off."))
    daily_streak: bool = Field(True, description=(
        "Own currency only: the gift grows by 10 % per day in a row, up to double."))
    level_up_amount: int = Field(50, ge=0, le=src.MAX_AMOUNT, description=(
        "Own currency only: earned per level gained in the Levels module; 0 = off."))
    items: List[Item] = Field(default_factory=list, max_length=MAX_ITEMS,
                              description="The articles of the shop, in display order.")
    orders_channel_id: Optional[Snowflake] = Field(None, description=(
        "Staff channel where the orders of 'custom' articles arrive."))
    excluded_channel_ids: List[Snowflake] = Field(
        default_factory=list, max_length=MAX_EXCLUDED,
        description="Channels and categories where nothing earns money.")
    excluded_role_ids: List[Snowflake] = Field(
        default_factory=list, max_length=MAX_EXCLUDED,
        description="Roles whose members earn no money from their activity.")
    card_background: Literal[CARD_BACKGROUNDS] = Field("avatar", description=(
        "Background of the balance card: 'avatar' = the member's avatar, blurred; 'color' = the "
        "card colour alone; 'image' = the server's picture, shared with the level card."))
    card_shade: Literal[tuple(SHADES)] = Field(
        "medium", description="How much the server's picture is darkened.")
    card_color: Optional[int] = Field(None, ge=0, le=0xFFFFFF, description=(
        "Colour of the balance card; null = gold."))


def new_item_id() -> str:
    return random_ids.token_hex(4)


def _text(value: Any, limit: int) -> Optional[str]:
    return (" ".join(value.split())[:limit] or None) if isinstance(value, str) else None


def normalize_item(raw: Any) -> Optional[Dict[str, Any]]:
    """A complete article, or None when it could never be sold."""
    if not isinstance(raw, dict):
        return None
    kind, name = raw.get("kind", "role"), _text(raw.get("name"), MAX_NAME)
    price = _number(raw.get("price"), 0, 0, MAX_PRICE)
    role = next(iter(_ids([raw.get("role_id")], 1)), None) if kind == "role" else None
    if kind not in KINDS or not name or price < 1 or (kind == "role" and role is None):
        return None
    item_id = raw.get("id")
    return {
        **raw,
        "id": item_id if isinstance(item_id, str) and re.fullmatch(r"[\w-]{1,16}", item_id)
        # Stable: reading the same config twice must name the same article.
        else hashlib.blake2s(f"{kind}:{name}:{role}".encode(), digest_size=4).hexdigest(),
        "kind": kind, "name": name, "price": price, "role_id": role,
        "description": _text(raw.get("description"), MAX_DESCRIPTION),
        "days": _number(raw.get("days"), 0, 0, MAX_DAYS) if kind == "role" else 0,
        "question": _text(raw.get("question"), MAX_QUESTION) if kind == "custom" else None,
        "stock": _number(raw.get("stock"), 0, 0, MAX_STOCK),
        "per_member": _number(raw.get("per_member"), 0, 0, MAX_STOCK),
        "required_role_id": next(iter(_ids([raw.get("required_role_id")], 1)), None),
    }


def normalize_config(stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The complete config, whatever is stored (absent keys = defaults)."""
    raw = dict(stored or {})
    items: Dict[str, Dict[str, Any]] = {}
    for entry in raw.get("items") if isinstance(raw.get("items"), list) else []:
        item = normalize_item(entry)
        if item is not None:
            items.setdefault(item["id"], item)
    emoji = raw.get("currency_emoji")
    return {
        **raw,
        "currency": raw.get("currency") if raw.get("currency") in CURRENCIES else ODDIES,
        "currency_name": _text(raw.get("currency_name"), MAX_CURRENCY_NAME),
        "currency_emoji": emoji.strip()[:64] or None if isinstance(emoji, str) else None,
        "sources": src.normalize(raw.get("sources"), DEFAULT_AMOUNTS),
        "daily_amount": _number(raw.get("daily_amount"), 100, 0, src.MAX_AMOUNT),
        "daily_streak": raw.get("daily_streak") is not False,
        "level_up_amount": _number(raw.get("level_up_amount"), 50, 0, src.MAX_AMOUNT),
        "items": list(items.values())[:MAX_ITEMS],
        "orders_channel_id": next(iter(_ids([raw.get("orders_channel_id")], 1)), None),
        "excluded_channel_ids": _ids(raw.get("excluded_channel_ids"), MAX_EXCLUDED),
        "excluded_role_ids": _ids(raw.get("excluded_role_ids"), MAX_EXCLUDED),
        "card_background": (raw.get("card_background")
                            if raw.get("card_background") in CARD_BACKGROUNDS else "avatar"),
        "card_shade": raw.get("card_shade") if raw.get("card_shade") in SHADES else "medium",
        "card_color": _number(raw.get("card_color"), None, 0, 0xFFFFFF),
    }


def find_item(config: Dict[str, Any], item_id: str) -> Optional[Dict[str, Any]]:
    return next((item for item in config["items"] if item["id"] == item_id), None)


def read_emoji(text: str, guild: Any) -> Optional[str]:
    """What someone typed as an emoji: a server emoji (``<:x:1>`` or ``:x:``)
    Moddy can use, or a standard one. None when it is neither."""
    text = text.strip()
    if _EMOJI.fullmatch(text):
        emoji_id = int(text.rstrip(">").rsplit(":", 1)[1])
        return text if any(e.id == emoji_id for e in guild.emojis) else None
    name = text.strip(":")
    found = next((e for e in guild.emojis if e.name == name), None)
    if found is not None:
        return str(found)
    return text if is_standard_discord_emoji(text) else None


# --------------------------------------------------------------------------- #
# Module
# --------------------------------------------------------------------------- #

class EconomyModule(ModuleBase):
    """A currency, a daily gift and a shop."""

    MODULE_ID = MODULE_ID
    MODULE_NAME = "Economy"
    MODULE_DESCRIPTION = "Une monnaie, un cadeau quotidien et une boutique pour le serveur"
    MODULE_EMOJI = ""  # no icon of its own yet (DOLLARS means billing)
    MODULE_ORDER = 56
    CONFIG_SCHEMA = EconomyConfig
    CONFIG_DELETABLE = True
    # Manage Roles (selling roles) and Manage Server (reading invitations) are
    # checked by validate_config, only when the config uses them.
    REQUIRED_BOT_PERMISSIONS: List[str] = []

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.config = self.get_default_config()

    def get_default_config(self) -> Dict[str, Any]:
        return normalize_config(None)

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        config = normalize_config(stored)
        config.pop("state", None)
        config.pop("app", None)
        return config

    @classmethod
    def channel_requirements(cls, config: Dict[str, Any]) -> Dict[int, List[str]]:
        return channel_map(((config or {}).get("orders_channel_id"), ORDER_PERMISSIONS))

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        self.config = normalize_config(config_data)
        if self.config["currency"] == ODDIES:
            # Whatever the server stored, Oddies are earned the same everywhere.
            self.config.update(sources=ODDIES_SOURCES, daily_amount=ODDIES_DAILY_GIFT,
                               daily_streak=True, level_up_amount=0)
        self.enabled = bool(config_data)
        return True

    async def validate_config(self, config_data: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        from utils.guild_language import guild_locale

        guild = self.bot.get_guild(self.guild_id)
        locale = await guild_locale(self.bot, self.guild_id)

        def refuse(key: str, **values) -> Tuple[bool, str]:
            return False, t(f"modules.economy.errors.{key}", locale=locale, **values)

        def out_of_range(raw: Dict[str, Any], ranges: Dict[str, Tuple[int, int]]):
            for key, (low, high) in ranges.items():
                value = raw.get(key)
                if value is not None and (isinstance(value, bool) or not isinstance(value, int)
                                          or not low <= value <= high):
                    return refuse("range", field=t(f"modules.economy.fields.{key}",
                                                   locale=locale), min=low, max=high)
            return None

        problem = src.find_problem(config_data.get("sources"))
        if problem is not None:
            if not problem.source:
                return refuse("invalid")
            return refuse("source_range",
                          source=t(f"activity.sources.{problem.source}.name", locale=locale),
                          field=t(f"activity.fields.{problem.field}", locale=locale),
                          min=problem.minimum, max=problem.maximum)
        wrong = out_of_range(config_data, {"daily_amount": (0, src.MAX_AMOUNT),
                                           "level_up_amount": (0, src.MAX_AMOUNT)})
        if wrong:
            return wrong

        items = config_data.get("items") or []
        if not isinstance(items, list):
            return refuse("invalid")
        if len(items) > MAX_ITEMS:
            return refuse("too_many_items", max=MAX_ITEMS)
        for raw in items:
            if not isinstance(raw, dict):
                return refuse("invalid")
            wrong = out_of_range(raw, {"price": (1, MAX_PRICE), "days": (0, MAX_DAYS),
                                       "stock": (0, MAX_STOCK), "per_member": (0, MAX_STOCK)})
            if wrong:
                return wrong
        config = normalize_config(config_data)
        if len(config["items"]) != len(items):
            return refuse("item")   # no name, no role, or the same id twice

        if guild is None:
            return refuse("guild_not_found")

        if config["orders_channel_id"] or any(i["kind"] == "custom" for i in config["items"]):
            channel = guild.get_channel(config["orders_channel_id"] or 0)
            if channel is None:
                return refuse("orders_channel")
            error = channel_validation_error(channel, guild, ORDER_PERMISSIONS, locale)
            if error:
                return False, error

        # A deleted role sells nothing and blocks nothing: the shop hides it.
        roles = [i["role_id"] for i in config["items"]
                 if i["role_id"] and guild.get_role(i["role_id"])]
        if roles:
            if guild.me is not None and not guild.me.guild_permissions.manage_roles:
                return refuse("manage_roles")
            error = role_assignment_error(guild, roles, locale)
            if error:
                return False, error
        if (config["currency"] == SERVER and src.is_on("invite", config["sources"]["invite"])
                and guild.me is not None and not guild.me.guild_permissions.manage_guild):
            return refuse("manage_guild")
        return True, None

    async def after_config_change(self, previous: Dict[str, Any]) -> None:
        kept = [item["id"] for item in self.config["items"]]
        if {i["id"] for i in normalize_config(previous)["items"]} - set(kept):
            await self.bot.db.economy.forget_items(self.guild_id, kept)

    # ----------------------------------------------------------------- #
    # Earning
    # ----------------------------------------------------------------- #

    @property
    def scope(self) -> int:
        return scope_of(self.config["currency"], self.guild_id)

    @property
    def uses_oddies(self) -> bool:
        return self.config["currency"] == ODDIES

    def wants_activity(self, source: str) -> bool:
        return src.is_on(source, self.config["sources"][source])

    async def on_activity(self, event: ActivityEvent) -> None:
        if not self.enabled:
            return
        activity = self.bot.activity_rewards
        settings, member = self.config["sources"][event.source], event.member
        if (not src.is_on(event.source, settings)
                or is_excluded(self.config, member, event.channel)
                or not await activity.accept(MODULE_ID, event, settings)):
            return
        # Oddies: writing in ten servers at once is still one message a minute.
        if self.uses_oddies and settings.get("cooldown") and not activity.cooldown(
                (MODULE_ID, ODDIES, event.source, member.id), settings["cooldown"]):
            return
        await self.earn(member, src.roll(event.source, settings, event.units))

    async def on_level_up(self, event: LevelUp) -> None:
        amount = self.config["level_up_amount"] * (event.new_level - event.old_level)
        if self.enabled and amount > 0:
            await self.earn(event.member, amount)

    async def earn(self, member: Any, amount: int) -> None:
        if amount <= 0:
            return
        await self.seen(member.id)
        await self.bot.db.economy.earn(
            self.scope, member.id, amount, day=today(),
            daily_limit=ODDIES_DAILY_LIMIT if self.uses_oddies else None)

    async def seen(self, member_id: int) -> None:
        """Remember who is here, for the leaderboard: a balance in Oddies says
        nothing about it. One write per member and day is enough."""
        if self.bot.activity_rewards.cooldown(
                (MODULE_ID, "seen", self.guild_id, member_id), 86_400):
            await self.bot.db.economy.seen(self.guild_id, member_id)

    async def on_member_join(self, member: Any) -> None:
        await self.bot.db.economy.set_present(self.guild_id, member.id, True)

    async def on_member_remove(self, member: Any) -> None:
        await self.bot.db.economy.set_present(self.guild_id, member.id, False)
