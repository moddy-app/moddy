"""Economy as actions: ``/balance``, ``/daily``, ``/shop``, ``/leaderboard``,
the order buttons and the staff ``/economy`` commands.

See docs/guides/ACTIONS.md. Buying and the daily gift are for people only: a
shade never spends someone's money.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk
from core.economy.money import MAX_BALANCE, MAX_PRICE, SERVER, today
from modules.economy import MODULE_ID, find_item
from services import economy_service as service

PAGE_SIZE = 10
PEOPLE = frozenset({"human", "dashboard"})

KEYWORDS = ("economy", "économie", "economie", "economía", "economia", "wirtschaft", "oddies",
            "solde", "balance", "saldo", "guthaben", "argent", "money", "dinero", "dinheiro",
            "geld", "boutique", "shop", "tienda", "loja")


async def _module(ctx: ActionContext):
    return await ctx.bot.module_manager.get_module_instance(ctx.guild.id, MODULE_ID)


async def _member(ctx: ActionContext, member_id: int):
    from utils.members import get_or_fetch_member
    return await get_or_fetch_member(ctx.guild, member_id)


class ShowBalanceParams(BaseModel):
    model_config = {"extra": "forbid"}

    member_id: Optional[int] = Field(None, ge=1, description=(
        "Discord id of the member to look at; leave out for the requester."))


@action("economy.show", module=MODULE_ID, params=ShowBalanceParams, risk=Risk.READ,
        keywords=KEYWORDS)
async def show_balance(ctx: ActionContext, p: ShowBalanceParams) -> ActionResult:
    module, member_id = await _module(ctx), p.member_id or ctx.actor.id
    if member_id == ctx.actor.id:
        await module.seen(member_id)
    row = await ctx.bot.db.economy.get(ctx.guild.id, module.scope, member_id)
    gift = bool(module.config["daily_amount"]) and row["daily_day"] != today()
    result = ActionResult("ok", data={
        "member_id": str(member_id), "currency": module.config["currency"],
        "balance": row["balance"], "rank": row["rank"], "daily_gift_available": gift})
    result.native = {**row, "gift": gift, "config": module.config}
    return result


class LeaderboardParams(BaseModel):
    model_config = {"extra": "forbid"}

    page: int = Field(1, ge=1, le=100_000, description=f"Page of {PAGE_SIZE} members, from 1.")


@action("economy.leaderboard", module=MODULE_ID, params=LeaderboardParams, risk=Risk.READ,
        keywords=KEYWORDS)
async def leaderboard(ctx: ActionContext, p: LeaderboardParams) -> ActionResult:
    module, db = await _module(ctx), ctx.bot.db.economy
    total = await db.count(ctx.guild.id, module.scope)
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(p.page, pages)   # the list may have shrunk since the page was drawn
    offset = (page - 1) * PAGE_SIZE
    rows = [{"rank": rank, **row} for rank, row in enumerate(
        await db.top(ctx.guild.id, module.scope, limit=PAGE_SIZE, offset=offset), offset + 1)]
    own = (await db.get(ctx.guild.id, module.scope, ctx.actor.id))["rank"] if ctx.actor.id else None
    result = ActionResult("ok", data={
        "page": page, "pages": pages, "ranked_members": total, "your_rank": own,
        "members": [{**row, "member_id": str(row["member_id"])} for row in rows]})
    result.native = {"page": page, "pages": pages, "rows": rows, "own_rank": own,
                     "config": module.config}
    return result


@action("economy.daily", module=MODULE_ID, params=NoParams, risk=Risk.LOW, surfaces=PEOPLE,
        keywords=KEYWORDS)
async def daily(ctx: ActionContext, p: NoParams) -> ActionResult:
    module = await _module(ctx)
    config = module.config
    if not config["daily_amount"]:
        return ActionResult.refused("economy_no_daily")
    await module.seen(ctx.actor.id)
    gift = await ctx.bot.db.economy.daily(module.scope, ctx.actor.id, day=today(),
                                          base=config["daily_amount"],
                                          grows=config["daily_streak"])
    if gift is None:
        return ActionResult.refused("economy_daily_taken")
    return ActionResult("ok", done=gift, data=gift, native={**gift, "config": config})


@action("economy.shop", module=MODULE_ID, params=NoParams, risk=Risk.READ, keywords=KEYWORDS)
async def shop(ctx: ActionContext, p: NoParams) -> ActionResult:
    module, db = await _module(ctx), ctx.bot.db.economy
    items = [item for item in module.config["items"]
             if not item["role_id"] or ctx.guild.get_role(item["role_id"])]
    ids = [item["id"] for item in items]
    sold, secrets = await db.sold(ctx.guild.id, ids), await db.secrets_left(ctx.guild.id, ids)
    rows = [{**item, "left": left_of(item, sold, secrets)} for item in items]
    result = ActionResult("ok", data={
        "currency": module.config["currency"],
        "items": [{key: row[key] for key in ("id", "name", "description", "kind", "price", "left")}
                  for row in rows]})
    result.native = {"items": rows, "config": module.config}
    return result


def left_of(item: dict, sold: dict, secrets: dict) -> Optional[int]:
    """How many can still be bought; None = no limit."""
    limits = [max(0, item["stock"] - sold.get(item["id"], 0))] if item["stock"] else []
    if item["kind"] == "secret":
        codes = secrets.get(item["id"], 0)      # absent = nothing to give
        limits += [] if codes is None else [codes]
    return min(limits, default=None)


class BuyParams(BaseModel):
    model_config = {"extra": "forbid"}

    item_id: str = Field(..., max_length=16, description="Id of the article.")
    price: int = Field(..., ge=1, le=MAX_PRICE, description="The price the buyer saw.")
    note: Optional[str] = Field(None, max_length=500, description=(
        "The buyer's answer to the article's question."))


@action("economy.buy", module=MODULE_ID, params=BuyParams, risk=Risk.LOW, surfaces=PEOPLE,
        private_content=True, keywords=KEYWORDS)
async def buy(ctx: ActionContext, p: BuyParams) -> ActionResult:
    module, member = await _module(ctx), ctx.actor.member
    item = find_item(module.config, p.item_id)
    if item is None:
        return ActionResult.refused("economy_unknown_item")
    if item["price"] != p.price:
        return ActionResult.refused("economy_price_changed")
    problem = service.delivery_problem(ctx.guild, module.config, item, member)
    if problem:
        return ActionResult.refused(problem)
    await module.seen(member.id)
    outcome, row = await ctx.bot.db.economy.buy(ctx.guild.id, module.scope, member.id, item,
                                                note=p.note)
    if outcome != "ok":
        return ActionResult.refused(f"economy_{outcome}", **row)
    await service.deliver(ctx.bot, ctx.guild, module.config, member, row)
    done = {"purchase_id": row["id"], "item_id": item["id"], "price": row["price"]}
    return ActionResult("ok", done=done, data={**done, "balance": row["balance"]},
                        native={**row, "config": module.config})


@action("economy.purchases", module=MODULE_ID, params=NoParams, risk=Risk.READ, surfaces=PEOPLE,
        keywords=KEYWORDS)
async def purchases(ctx: ActionContext, p: NoParams) -> ActionResult:
    rows = await ctx.bot.db.economy.purchases_of(ctx.guild.id, ctx.actor.id)
    return ActionResult("ok", data={"count": len(rows)}, native=rows)


class OrderParams(BaseModel):
    model_config = {"extra": "forbid"}

    purchase_id: int = Field(..., ge=1, description="Number of the order.")
    refund: bool = Field(False, description=(
        "false: the buyer got the article; true: cancel and give the money back."))


# Whoever moderates handles the orders: neither choice creates money.
@action("economy.handle_order", module=MODULE_ID, params=OrderParams, risk=Risk.MEDIUM,
        member_perms=("manage_messages",), keywords=KEYWORDS)
async def handle_order(ctx: ActionContext, p: OrderParams) -> ActionResult:
    row = await ctx.bot.db.economy.purchase(ctx.guild.id, p.purchase_id)
    if row is None or row["kind"] != "custom":
        return ActionResult.refused("economy_unknown_order")
    row = await ctx.bot.db.economy.settle(ctx.guild.id, p.purchase_id, refund=p.refund,
                                          handled_by=ctx.actor.id)
    if row is None:
        return ActionResult.refused("economy_order_closed")
    await service.close_order(ctx.bot, ctx.guild, row, refund=p.refund)
    done = {"purchase_id": row["id"], "status": row["status"]}
    return ActionResult("ok", done=done, data=done, native=row,
                        human_key=f"actions.economy.handle_order.{row['status']}")


class EditBalanceParams(BaseModel):
    model_config = {"extra": "forbid"}

    member_id: int = Field(..., ge=1, description="Discord id of the member to change.")
    operation: Literal["add", "remove", "set"] = Field(..., description=(
        "add or remove an amount, or set the exact balance."))
    amount: int = Field(..., ge=0, le=MAX_BALANCE, description="How much.")


# No ``targets``: money is not a sanction, a manager may correct anyone's
# balance, their own included. Refused in Oddies, worth something elsewhere too.
@action("economy.edit_balance", module=MODULE_ID, params=EditBalanceParams, risk=Risk.MEDIUM,
        member_perms=("manage_guild",), keywords=KEYWORDS)
async def edit_balance(ctx: ActionContext, p: EditBalanceParams) -> ActionResult:
    module = await _module(ctx)
    if module.config["currency"] != SERVER:
        return ActionResult.refused("economy_oddies_fixed")
    member = await _member(ctx, p.member_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="member_id")
    if member.bot:
        return ActionResult.refused("economy_bot")
    await module.seen(member.id)
    before, after = await ctx.bot.db.economy.edit(module.scope, member.id, **(
        {"value": p.amount} if p.operation == "set"
        else {"delta": p.amount if p.operation == "add" else -p.amount}))
    done = {"member_id": str(member.id), "before": before, "after": after}
    return ActionResult("ok", done=done, data=done, human_key="actions.economy.edit_balance.human",
                        human_vars={"before": before, "after": after},
                        native={"config": module.config})
