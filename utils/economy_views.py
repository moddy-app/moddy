"""What members see of the Economy module: balance, daily gift, shop, orders.

Every control is a dynamic item that reads the shop again when clicked, so a
message from last month still works, at today's price.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
from datetime import timezone
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from actions.adapters.slash import reason_text, result_view, run_interaction
from cogs.error_handler import BaseModal, BaseView
from config import COLORS
from economy.money import ODDIES, Currency, currency_of, next_day, number
from levels import card
from modules.config_schema import short
from modules.economy import MODULE_ID, find_item
from services.economy_service import delivery_problem
from utils.app_emojis import ASSETS
from utils.emojis import (
    BACK, BUSINESS, DONE, GIFT, NEXT, PACKAGE, RECEIPT, SHOPPING_CART, UNDO,
)
from utils.errors import build_error_card
from utils.i18n import i18n, t
from utils.levels_views import read_avatar, read_background

logger = logging.getLogger("moddy.utils.economy_views")

CARD_NAME, ITEM_IMAGE = "balance.png", "article.jpg"
GOLD = (255, 200, 61)
PAGE_SIZE = 8
#: Under Discord's 4000 characters, whatever the hidden contents weigh.
MAX_PURCHASES_TEXT = 3400

_NO_PING = discord.AllowedMentions.none()


def _tc(key: str, locale: str, **values) -> str:
    return t(f"commands.economy.{key}", locale=locale, **values)


def _clean(text: str) -> str:
    return discord.utils.escape_markdown(text)


def _box(*texts: str, color: int = COLORS["primary"]) -> ui.Container:
    box = ui.Container(accent_colour=discord.Colour(color))
    for text in texts:
        box.add_item(ui.TextDisplay(text))
    return box


def _stamp(moment, style: str = "R") -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return discord.utils.format_dt(moment, style)


def _refusal(result, locale: str) -> ui.LayoutView:
    """Like ``result_view``, but a shop saying no is not a lack of rights."""
    reason = result.reason or ""
    if result.status != "refused" or not reason.startswith("actions.reasons.economy_"):
        return result_view(result, locale)
    return build_error_card(_tc("refused", locale), reason_text(result, locale, ticks=True),
                            severity="warning")


async def _currency(interaction: discord.Interaction, config: Dict[str, Any],
                    locale: str) -> Currency:
    return await currency_of(interaction.client, config, locale)


# --------------------------------------------------------------------------- #
# /balance
# --------------------------------------------------------------------------- #

def _oddie() -> bytes:
    return (ASSETS / "economy" / "oddie.png").read_bytes()


async def _symbol_image(bot, currency: Currency) -> Optional[bytes]:
    """The picture of the currency, for the card. None: the card does without."""
    if currency.kind == ODDIES:
        return await asyncio.to_thread(_oddie)
    if not (currency.symbol or "").startswith("<"):
        return None
    emoji = bot.get_emoji(discord.PartialEmoji.from_str(currency.symbol).id)
    if emoji is None:
        return None
    try:
        return await asyncio.wait_for(emoji.read(), timeout=4)
    except (discord.DiscordException, asyncio.TimeoutError, OSError):
        return None


def balance_texts(info: Dict[str, Any], currency: Currency, locale: str):
    """``(figures, line under them)`` of the card."""
    stats = [card.Stat(currency.name, number(info["balance"]))]
    if info["rank"]:
        stats.append(card.Stat(_tc("card.rank", locale), f"#{number(info['rank'])}",
                               card.MEDALS.get(info["rank"], (255, 255, 255))))
    if not info["config"]["daily_amount"]:
        return stats, ""
    return stats, _tc("card.gift" if info["gift"] else "card.streak", locale,
                      days=info["daily_streak"])


async def draw_balance(bot, member: discord.Member, info: Dict[str, Any], currency: Currency,
                       locale: str) -> discord.File:
    config = info["config"]
    background = await read_background(bot, member.guild.id, config)
    avatar, icon = await read_avatar(member), await _symbol_image(bot, currency)
    stats, footer = balance_texts(info, currency, locale)
    color = config["card_color"]
    png = await asyncio.to_thread(
        card.render, name=member.display_name, username=member.name, stats=stats, ratio=1.0,
        badge="", footer=footer, avatar=avatar, icon=icon, background=background,
        accent=discord.Colour(color).to_rgb() if color is not None else GOLD,
        shade=config["card_shade"], plain=config["card_background"] == "color")
    return discord.File(io.BytesIO(png), filename=CARD_NAME)


def build_balance_view(member: discord.Member, info: Dict[str, Any], currency: Currency,
                       locale: str, *, badge: str = "", mine: bool = True) -> ui.LayoutView:
    view = BaseView()  # no container: the picture is a card of its own
    if badge:
        view.add_item(ui.TextDisplay(f"**{_clean(member.display_name)}**{badge}"))
    stats, footer = balance_texts(info, currency, locale)
    view.add_item(ui.MediaGallery(discord.MediaGalleryItem(
        f"attachment://{CARD_NAME}", description=", ".join(
            [f"{stat.label} {stat.value}" for stat in stats] + ([footer] if footer else [])))))
    row = ui.ActionRow()
    if mine and info["gift"]:
        row.add_item(EconomyButton("daily", _tc("buttons.daily", locale),
                                   style=discord.ButtonStyle.primary))
    if info["config"]["items"]:
        row.add_item(EconomyButton("shop", _tc("buttons.shop", locale)))
        if mine:
            row.add_item(EconomyButton("purchases", _tc("buttons.purchases", locale)))
    if row.children:
        view.add_item(row)
    return view


# --------------------------------------------------------------------------- #
# Answers, shared by the commands and the buttons
# --------------------------------------------------------------------------- #

async def daily_view(interaction: discord.Interaction) -> ui.LayoutView:
    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "economy.daily")
    view = _refusal(result, locale)
    if result.ok:
        gift = result.native
        currency = await _currency(interaction, gift["config"], locale)
        view = BaseView()
        lines = [_tc("daily.balance", locale, amount=currency.amount(gift["balance"]))]
        if gift["config"]["daily_streak"]:
            lines.append(_tc("daily.streak", locale, days=f"`{gift['streak']}`"))
        view.add_item(_box(
            "### " + _tc("daily.title", locale, amount=currency.amount(gift["amount"])),
            "\n".join(lines), "-# " + _tc("daily.next", locale, when=_stamp(next_day())),
            color=COLORS["success"]))
    elif result.reason == "actions.reasons.economy_daily_taken":
        next(i for i in view.walk_children() if isinstance(i, ui.Container)).add_item(
            ui.TextDisplay("-# " + _tc("daily.next", locale, when=_stamp(next_day()))))
    return view


async def shop_view(interaction: discord.Interaction, page: int = 1) -> ui.LayoutView:
    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "economy.shop")
    if not result.ok:
        return _refusal(result, locale)
    currency = await _currency(interaction, result.native["config"], locale)
    return ShopView(result.native["items"], currency, interaction.user.id,
                    interaction.guild.name, locale, page)


async def purchases_view(interaction: discord.Interaction) -> ui.LayoutView:
    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "economy.purchases")
    if not result.ok:
        return _refusal(result, locale)
    view = BaseView()
    view.add_item(_box(f"### {RECEIPT} {_tc('purchases.title', locale)}",
                       purchases_text(result.native, locale)))
    return view


def purchases_text(rows: List[Dict[str, Any]], locale: str) -> str:
    lines: List[str] = []
    for row in rows:
        status = _tc(f"purchases.{row['status']}", locale)
        if row["status"] == "done" and row["expires_at"]:
            status = _tc("purchases.until", locale, when=_stamp(row["expires_at"]))
        line = f"**{_clean(row['item_name'])}** · {status} · {_stamp(row['created_at'], 'd')}"
        if row.get("content"):
            line += f"\n||{row['content']}||"
        if sum(map(len, lines)) + len(line) > MAX_PURCHASES_TEXT:
            break
        lines.append(line)
    return "\n".join(lines) or _tc("purchases.empty", locale)


# --------------------------------------------------------------------------- #
# The shop
# --------------------------------------------------------------------------- #

def left_text(left: Optional[int], locale: str) -> str:
    if left is None:
        return ""
    return _tc("shop.left", locale, count=f"`{number(left)}`") if left else _tc(
        "shop.sold_out", locale)


class ShopView(BaseView):
    """A page of the shop. Picking an article opens it privately."""

    __persistent__ = True

    def __init__(self, items: Optional[List[Dict[str, Any]]] = None,
                 currency: Optional[Currency] = None, owner_id: int = 0, guild_name: str = "",
                 locale: str = "en-US", page: int = 1):
        super().__init__()  # timeout=None
        if items is None:
            return  # registration shell
        pages = max(1, -(-len(items) // PAGE_SIZE))
        page = min(max(1, page), pages)
        shown = items[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
        box = _box(f"### {BUSINESS} {_tc('shop.title', locale)}\n-# {_clean(guild_name)}")
        for item in shown:
            details = " · ".join(filter(None, (
                _clean(short(item["description"] or "", 100)), left_text(item["left"], locale))))
            box.add_item(ui.TextDisplay(
                f"**{_clean(item['name'])}** · {currency.amount(item['price'])}"
                + (f"\n-# {details}" if details else "")))
        if shown:
            box.add_item(ui.ActionRow(ShopSelect(
                _tc("shop.pick", locale), [discord.SelectOption(
                    label=item["name"], value=item["id"],
                    description=currency.plain(item["price"])[:100]) for item in shown])))
        else:
            box.add_item(ui.TextDisplay(_tc("shop.empty", locale)))
        self.add_item(box)
        if pages > 1:
            self.add_item(ui.ActionRow(
                ShopPageButton("back", owner_id, page - 1, disabled=page <= 1),
                ui.Button(label=f"{page}/{pages}", disabled=True,
                          style=discord.ButtonStyle.secondary,
                          custom_id="moddy:economy:shop:indicator"),
                ShopPageButton("next", owner_id, page + 1, disabled=page >= pages)))

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(EconomyButton, ShopSelect, ShopPageButton, BuyButton, OrderButton)


async def item_message(interaction: discord.Interaction, item_id: str) -> Dict[str, Any]:
    """``send(**...)`` arguments: one article, seen by the member who asks."""
    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "economy.shop")
    if not result.ok:
        return {"view": _refusal(result, locale)}
    item = next((i for i in result.native["items"] if i["id"] == item_id), None)
    if item is None:
        from actions.spec import ActionResult
        return {"view": _refusal(ActionResult.refused("economy_unknown_item"), locale)}
    config, db = result.native["config"], interaction.client.db.economy
    module = await interaction.client.module_manager.get_module_instance(
        interaction.guild_id, MODULE_ID)
    balance = (await db.get(interaction.guild_id, module.scope, interaction.user.id))["balance"]
    problem = delivery_problem(interaction.guild, config, item, interaction.user)
    image = await db.get_image(interaction.guild_id, item_id)
    currency = await _currency(interaction, config, locale)
    view = build_item_view(item, currency, balance, locale, problem=problem, image=bool(image))
    out: Dict[str, Any] = {"view": view}
    if image:
        out["file"] = discord.File(io.BytesIO(image), filename=ITEM_IMAGE)
    return out


def build_item_view(item: Dict[str, Any], currency: Currency, balance: int, locale: str, *,
                    problem: Optional[str] = None, image: bool = False) -> ui.LayoutView:
    view = BaseView()
    box = _box(f"### {_clean(item['name'])}")
    if item["description"]:
        box.add_item(ui.TextDisplay(_clean(item["description"])))
    if image:
        box.add_item(ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{ITEM_IMAGE}")))
    facts = [_tc(f"item.{item['kind']}", locale, role=f"<@&{item['role_id']}>")]
    if item["days"]:
        facts.append(_tc("item.days", locale, days=f"`{item['days']}`"))
    if item["required_role_id"]:
        facts.append(_tc("item.required", locale, role=f"<@&{item['required_role_id']}>"))
    if item["per_member"]:
        facts.append(_tc("item.per_member", locale, count=f"`{item['per_member']}`"))
    if item["left"]:
        facts.append(_tc("item.left", locale, count=f"`{number(item['left'])}`"))
    box.add_item(ui.TextDisplay("\n".join(f"-# {fact}" for fact in facts)))
    box.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    box.add_item(ui.TextDisplay(_tc("item.price", locale, price=currency.amount(item["price"]),
                                    balance=currency.amount(balance))))

    # Why it cannot be bought, said here rather than after a click.
    if item["left"] == 0:
        problem = "economy_sold_out"
    why = t(f"actions.reasons.{problem}", locale=locale) if problem else None
    if why is None and balance < item["price"]:
        why = t("actions.reasons.economy_funds", locale=locale,
                missing=currency.amount(item["price"] - balance))
    if why:
        box.add_item(ui.TextDisplay(f"-# {why}"))
    box.add_item(ui.ActionRow(BuyButton(
        item["id"], item["price"], label=_tc("item.buy", locale), disabled=bool(why))))
    view.add_item(box)
    return view


def build_bought_view(row: Dict[str, Any], currency: Currency, locale: str) -> ui.LayoutView:
    view = BaseView()
    texts = [f"### {DONE} {_clean(row['item_name'])}"]
    if row["kind"] == "secret":
        texts.append(f"||{row['content']}||")
    texts.append(_tc(f"bought.{row['kind']}", locale, role=f"<@&{row['role_id']}>"))
    if row["expires_at"]:
        texts.append(_tc("bought.until", locale, when=_stamp(row["expires_at"], "f")))
    if row["kind"] == "secret":
        texts[-1] += " " + _tc("bought.dm" if row.get("dm_sent") else "bought.no_dm", locale)
    texts.append("-# " + _tc("bought.balance", locale, amount=currency.amount(row["balance"])))
    view.add_item(_box(*texts, color=COLORS["success"]))
    return view


async def _buy(interaction: discord.Interaction, item_id: str, price: int,
               note: Optional[str] = None) -> None:
    """After the interaction is deferred: buy, and replace the article's card."""
    # Two quick clicks are one purchase.
    if not interaction.client.activity_rewards.cooldown(
            (MODULE_ID, "buy", interaction.user.id, item_id), 3):
        return
    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "economy.buy", item_id=item_id, price=price,
                                   note=note)
    if result.ok:
        view = build_bought_view(result.native, await _currency(
            interaction, result.native["config"], locale), locale)
    else:
        view = _refusal(result, locale)
    await interaction.edit_original_response(view=view, attachments=[], allowed_mentions=_NO_PING)


# --------------------------------------------------------------------------- #
# Controls
# --------------------------------------------------------------------------- #

class EconomyButton(
    ui.DynamicItem[ui.Button], template=r"moddy:economy:open:(?P<what>daily|shop|purchases)",
):
    """From the balance card. The answer is for whoever clicks."""

    ICONS = {"daily": GIFT, "shop": BUSINESS, "purchases": RECEIPT}

    def __init__(self, what: str, label: str = "-",
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary):
        super().__init__(ui.Button(label=label, style=style,
                                   emoji=discord.PartialEmoji.from_str(self.ICONS[what]),
                                   custom_id=f"moddy:economy:open:{what}"))
        self.what = what

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["what"])

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        build = {"daily": daily_view, "shop": shop_view, "purchases": purchases_view}[self.what]
        await interaction.followup.send(view=await build(interaction), ephemeral=True,
                                        allowed_mentions=_NO_PING)


class ShopSelect(ui.DynamicItem[ui.Select], template=r"moddy:economy:shop:pick"):
    def __init__(self, placeholder: Optional[str] = None,
                 options: Optional[List[discord.SelectOption]] = None):
        super().__init__(ui.Select(
            placeholder=placeholder, custom_id="moddy:economy:shop:pick",
            options=options or [discord.SelectOption(label="-", value="-")]))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(
            **await item_message(interaction, interaction.data["values"][0]), ephemeral=True,
            allowed_mentions=_NO_PING)


class ShopPageButton(
    ui.DynamicItem[ui.Button],
    template=r"moddy:economy:shop:(?P<way>back|next):(?P<owner>[0-9]+):(?P<page>[0-9]+)",
):
    """Whoever opened the shop turns its pages; anyone else gets their own."""

    def __init__(self, way: str, owner_id: int, page: int, *, disabled: bool = False):
        super().__init__(ui.Button(
            style=discord.ButtonStyle.secondary, disabled=disabled,
            emoji=discord.PartialEmoji.from_str(BACK if way == "back" else NEXT),
            custom_id=f"moddy:economy:shop:{way}:{owner_id}:{page}"))
        self.owner_id, self.page = owner_id, page

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["way"], int(match["owner"]), int(match["page"]))

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id == self.owner_id:
            await interaction.response.defer()
            await interaction.edit_original_response(
                view=await shop_view(interaction, self.page), allowed_mentions=_NO_PING)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(view=await shop_view(interaction, self.page),
                                        ephemeral=True, allowed_mentions=_NO_PING)


class BuyButton(
    ui.DynamicItem[ui.Button],
    template=r"moddy:economy:buy:(?P<item>[\w-]{1,16}):(?P<price>[0-9]+)",
):
    """Carries the price that was shown: another one is refused."""

    def __init__(self, item_id: str, price: int, *, label: str = "-", disabled: bool = False):
        super().__init__(ui.Button(label=label, style=discord.ButtonStyle.success,
                                   disabled=disabled,
                                   emoji=discord.PartialEmoji.from_str(SHOPPING_CART),
                                   custom_id=f"moddy:economy:buy:{item_id}:{price}"))
        self.item_id, self.price = item_id, price

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["item"], int(match["price"]))

    async def callback(self, interaction: discord.Interaction):
        module = await interaction.client.module_manager.get_module_instance(
            interaction.guild_id, MODULE_ID)
        item = find_item(module.config, self.item_id) if module is not None else None
        if item is not None and item["question"]:
            modal = QuestionModal(item, i18n.get_user_locale(interaction), self.price)
            modal.bot = interaction.client
            await interaction.response.send_modal(modal)
            return
        await interaction.response.defer()
        await _buy(interaction, self.item_id, self.price)


class QuestionModal(BaseModal):
    """What the team needs to know to deliver the article."""

    def __init__(self, item: Dict[str, Any], locale: str, price: int):
        super().__init__(title=item["name"][:45], timeout=None)
        self.item_id, self.price = item["id"], price
        self.answer = ui.TextInput(max_length=500, style=discord.TextStyle.paragraph)
        self.add_item(ui.Label(text=item["question"], component=self.answer,
                               description=_tc("item.question_hint", locale)[:100]))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await _buy(interaction, self.item_id, self.price, self.answer.value)


# --------------------------------------------------------------------------- #
# Orders (staff channel)
# --------------------------------------------------------------------------- #

class OrderView(BaseView):
    """The card of one order: what to deliver, to whom, then who dealt with it."""

    __persistent__ = True

    def __init__(self, row: Optional[Dict[str, Any]] = None, currency: Optional[Currency] = None,
                 locale: str = "en-US"):
        super().__init__()  # timeout=None
        if row is None:
            return
        tc = lambda key, **kw: _tc(f"order.{key}", locale, **kw)  # noqa: E731
        texts = [f"### {PACKAGE} {tc('title', id=row['id'])}",
                 tc("body", item=_clean(row["item_name"]), member=f"<@{row['member_id']}>",
                    price=currency.amount(row["price"]))]
        if row["note"]:
            texts.append("\n".join(f"> {line}" for line in row["note"].splitlines()))
        pending = row["status"] == "pending"
        if not pending:
            texts.append(f"-# {tc(row['status'], staff='<@' + str(row['handled_by']) + '>')}")
        box = _box(*texts, color=COLORS[
            "warning" if pending else "success" if row["status"] == "done" else "neutral"])
        if pending:
            box.add_item(ui.ActionRow(
                OrderButton("done", row["id"], label=tc("deliver")),
                OrderButton("refund", row["id"], label=tc("refund"))))
        self.add_item(box)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Its buttons are registered by :class:`ShopView`."""


class OrderButton(
    ui.DynamicItem[ui.Button],
    template=r"moddy:economy:order:(?P<outcome>done|refund):(?P<id>[0-9]+)",
):
    def __init__(self, outcome: str, purchase_id: int, *, label: str = "-"):
        done = outcome == "done"
        super().__init__(ui.Button(
            label=label, custom_id=f"moddy:economy:order:{outcome}:{purchase_id}",
            emoji=discord.PartialEmoji.from_str(DONE if done else UNDO),
            style=discord.ButtonStyle.success if done else discord.ButtonStyle.secondary))
        self.outcome, self.purchase_id = outcome, purchase_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["outcome"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        locale = i18n.get_user_locale(interaction)
        # The action redraws the card, for the dashboard too.
        result = await run_interaction(interaction, "economy.handle_order",
                                       purchase_id=self.purchase_id,
                                       refund=self.outcome == "refund")
        await interaction.followup.send(view=_refusal(result, locale), ephemeral=True)
