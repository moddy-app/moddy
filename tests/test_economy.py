"""Economy module: money rules, config, earnings, purchases, screens, texts."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from activity.service import ActivityEvent, LevelUp
from economy.money import (
    ODDIES, ODDIES_DAILY_LIMIT, SERVER, Currency, currency_of, daily_gift, scope_of,
)
from modules import economy as mod
from modules.configs import economy_config as panel
from modules.economy import EconomyModule, find_item, normalize_config, read_emoji
from services import economy_service as service
from utils import economy_views as views

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
GUILD, ROLE, ORDERS = 900, 5, 77


def role_item(**values):
    return {"id": "r1", "kind": "role", "name": "VIP", "price": 100, "role_id": ROLE, **values}


def custom_item(**values):
    return {"id": "c1", "kind": "custom", "name": "Drawing", "price": 300, **values}


ITEMS = [role_item(days=30, stock=9, description="*" * mod.MAX_DESCRIPTION),
         custom_item(question="What?", per_member=1, required_role_id=8),
         {"id": "s1", "kind": "secret", "name": "Recipe", "price": 5}]
FULL = {"state": "active", "currency": SERVER, "currency_name": "crowns", "currency_emoji": "👑",
        "items": ITEMS, "orders_channel_id": ORDERS, "excluded_channel_ids": [1],
        "excluded_role_ids": [2], "card_background": "image", "card_color": 0xFFAA00}
FULL_SHOP = {**FULL, "items": [role_item(id=f"i{n}", name="*" * mod.MAX_NAME, price=mod.MAX_PRICE,
                                         description="*" * mod.MAX_DESCRIPTION)
                               for n in range(mod.MAX_ITEMS)]}
COIN = Currency(SERVER, "crowns", "👑")


# --------------------------------------------------------------------------- #
# Money
# --------------------------------------------------------------------------- #

def test_the_daily_gift_grows_then_stops_at_double():
    assert [daily_gift(50, day) for day in (1, 2, 11, 400)] == [50, 55, 100, 100]
    assert daily_gift(50, 9, grows=False) == 50


def test_oddies_are_shared_and_a_server_currency_is_not():
    assert scope_of(ODDIES, 1) == scope_of(ODDIES, 2) == 0
    assert scope_of(SERVER, 1) == 1


async def test_a_currency_writes_its_symbol_or_its_name():
    bot = NS(economy_emojis=NS(get=AsyncMock(return_value="<:oddie:1>")))
    oddies = await currency_of(bot, normalize_config(None), "en-US")
    assert re.fullmatch(r"`12\s480` <:oddie:1>", oddies.amount(12480))
    bot.economy_emojis.get.return_value = None      # Discord refused the emoji
    assert (await currency_of(bot, normalize_config(None), "en-US")).amount(5) == "`5` Oddies"
    own = await currency_of(bot, normalize_config({"currency": SERVER}), "fr")
    assert own.amount(5) == "`5` crédits"


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

def test_an_article_that_cannot_be_sold_is_dropped():
    for broken in ({"price": 0}, {"price": -5}, {"name": " "}, {"role_id": None}, {"kind": "x"}):
        assert normalize_config({"items": [role_item(**broken)]})["items"] == []
    assert normalize_config({"items": [role_item(), role_item()]})["items"][0]["id"] == "r1"


def test_an_article_without_id_keeps_the_same_one():
    stored = {"items": [{k: v for k, v in role_item().items() if k != "id"}]}
    first, second = (normalize_config(stored)["items"][0]["id"] for _ in range(2))
    assert first == second


def test_an_emoji_must_be_usable():
    guild = NS(emojis=[discord.PartialEmoji(name="coin", id=123456789012345678)])
    ok = "<:coin:123456789012345678>"
    assert read_emoji(":coin:", guild) == read_emoji("coin", guild) == read_emoji(ok, guild) == ok
    assert read_emoji("🪙", guild) == "🪙"
    for wrong in ("<:other:999999999999999999>", "hello", "**", "`1`"):
        assert read_emoji(wrong, guild) is None


def make_module(config=None, *, manage_roles=True, orders=True, role=True):
    vip = NS(id=ROLE, managed=False, mention="<@&5>", position=1)
    me = NS(id=1, guild_permissions=discord.Permissions(manage_roles=manage_roles),
            top_role=MagicMock(mention="@Moddy"))
    channel = MagicMock(id=ORDERS)
    channel.permissions_for.return_value = discord.Permissions.all()
    guild = MagicMock(id=GUILD, me=me)
    guild.name = "Test"
    guild.get_channel.side_effect = lambda i: channel if orders and i == ORDERS else None
    guild.get_role.side_effect = lambda i: vip if role and i == ROLE else None
    bot = NS(get_guild=lambda i: guild, db=NS(economy=AsyncMock()),
             activity_rewards=NS(accept=AsyncMock(return_value=True),
                                 cooldown=MagicMock(return_value=True)))
    module = EconomyModule(bot, GUILD)
    module.config = normalize_config(config)
    return module


@pytest.mark.parametrize("config, options, ok", [
    ({}, {}, True),
    ({"items": [role_item()]}, {}, True),
    ({"items": [role_item(price=0)]}, {}, False),
    ({"items": [role_item(price=-3)]}, {}, False),
    ({"items": [role_item(role_id=None)]}, {}, False),
    ({"items": [role_item(), role_item()]}, {}, False),              # same id twice
    ({"items": [role_item()]}, {"manage_roles": False}, False),
    ({"items": [role_item()]}, {"role": False}, True),               # deleted since: hidden
    ({"items": [custom_item()]}, {}, False),                         # nowhere to order
    ({"items": [custom_item()], "orders_channel_id": ORDERS}, {}, True),
    ({"items": [custom_item()], "orders_channel_id": ORDERS}, {"orders": False}, False),
    ({"items": [role_item(id=f"i{n}") for n in range(26)]}, {}, False),
    ({"daily_amount": -1}, {}, False),
    ({"sources": {"message": {"min": 1, "max": 10**9}}}, {}, False),
])
async def test_validation(config, options, ok, monkeypatch):
    monkeypatch.setattr("utils.guild_language.guild_locale", AsyncMock(return_value="fr"))
    monkeypatch.setattr(mod, "role_assignment_error", lambda *a: None)
    accepted, error = await make_module(**options).validate_config(config)
    assert accepted is ok and (ok or (error and "modules." not in error))


async def test_a_role_above_moddy_is_refused(monkeypatch):
    monkeypatch.setattr("utils.guild_language.guild_locale", AsyncMock(return_value="fr"))
    monkeypatch.setattr(mod, "role_assignment_error", lambda *a: "above")
    assert await make_module().validate_config({"items": [role_item()]}) == (False, "above")


# --------------------------------------------------------------------------- #
# Earning
# --------------------------------------------------------------------------- #

MEMBER = NS(id=42, roles=[])


async def test_a_server_cannot_make_oddies_generous():
    module = make_module()
    await module.load_config({"currency": ODDIES, "daily_amount": 9999, "level_up_amount": 9999,
                              "sources": {"message": {"min": 999, "max": 999},
                                          "boost": {"amount": 9999}}})
    assert module.config["daily_amount"] == 50 and not module.wants_activity("boost")
    await module.on_activity(ActivityEvent("message", None, MEMBER, NS(id=3)))
    call = module.bot.db.economy.earn.await_args
    assert call.args[0] == 0 and 1 <= call.args[2] <= 3
    assert call.kwargs["daily_limit"] == ODDIES_DAILY_LIMIT
    await module.on_level_up(LevelUp(None, MEMBER, 1, 9))
    assert module.bot.db.economy.earn.await_count == 1


async def test_oddies_have_one_cooldown_for_every_server():
    module = make_module()
    await module.load_config({"currency": ODDIES})
    module.bot.activity_rewards.cooldown.side_effect = lambda key, s: key[1] != ODDIES
    await module.on_activity(ActivityEvent("message", None, MEMBER, NS(id=3)))
    module.bot.db.economy.earn.assert_not_awaited()


async def test_a_server_currency_pays_what_the_server_decided():
    module = make_module()
    await module.load_config({"currency": SERVER, "sources": {"message": {"min": 7, "max": 7}},
                              "excluded_channel_ids": [3], "excluded_role_ids": [6]})
    earn = module.bot.db.economy.earn
    await module.on_activity(ActivityEvent("message", None, MEMBER, NS(id=4)))
    assert earn.await_args.args == (GUILD, 42, 7) and earn.await_args.kwargs["daily_limit"] is None
    await module.on_level_up(LevelUp(None, MEMBER, 4, 6))
    assert earn.await_args.args == (GUILD, 42, 100)
    await module.on_activity(ActivityEvent("message", None, MEMBER, NS(id=3)))
    await module.on_activity(ActivityEvent("message", None, NS(id=1, roles=[NS(id=6)]), NS(id=4)))
    assert earn.await_count == 2


# --------------------------------------------------------------------------- #
# Delivering
# --------------------------------------------------------------------------- #

def purchase(**values):
    return {"id": 12, "guild_id": GUILD, "scope_id": GUILD, "member_id": 42, "item_id": "r1",
            "item_name": "VIP", "kind": "role", "price": 100, "note": None, "role_id": ROLE,
            "status": "pending", "expires_at": None, "order_channel_id": None,
            "order_message_id": None, "handled_by": None, "balance": 0,
            "created_at": datetime.now(timezone.utc), **values}


def forbidden():
    return discord.Forbidden(NS(status=403, reason="no"), "no")


@pytest.fixture
def shop(monkeypatch):
    monkeypatch.setattr(service, "guild_locale", AsyncMock(return_value="fr"))
    monkeypatch.setattr(service, "currency_of", AsyncMock(return_value=COIN))
    monkeypatch.setattr(service, "role_assignment_problem", lambda *a: None)
    module = make_module(FULL)
    guild = module.bot.get_guild(GUILD)
    channel = guild.get_channel(ORDERS)
    channel.send = AsyncMock(return_value=NS(id=55, channel=NS(id=ORDERS)))
    module.bot.notifications = NS(send_dm=AsyncMock(return_value=NS(delivered=True)))
    module.bot.module_manager = NS(get_module_config=AsyncMock(return_value=FULL))
    member = NS(id=42, roles=[], add_roles=AsyncMock(), remove_roles=AsyncMock())
    monkeypatch.setattr(service, "get_or_fetch_member", AsyncMock(return_value=member))
    return NS(bot=module.bot, db=module.bot.db.economy, guild=guild, channel=channel,
              member=member, config=module.config)


async def test_a_role_is_given_then_settled(shop):
    await service.deliver(shop.bot, shop.guild, shop.config, shop.member, purchase())
    shop.member.add_roles.assert_awaited_once()
    shop.db.settle.assert_awaited_once_with(GUILD, 12, refund=False)


@pytest.mark.parametrize("kind", ["role", "custom"])
async def test_a_refused_delivery_is_refunded(shop, kind):
    shop.member.add_roles.side_effect = shop.channel.send.side_effect = forbidden()
    with pytest.raises(discord.Forbidden):
        await service.deliver(shop.bot, shop.guild, shop.config, shop.member, purchase(kind=kind))
    shop.db.settle.assert_awaited_once_with(GUILD, 12, refund=True)


async def test_an_order_waits_for_the_team(shop):
    await service.deliver(shop.bot, shop.guild, shop.config, shop.member, purchase(kind="custom"))
    shop.db.set_order_message.assert_awaited_once_with(12, ORDERS, 55)
    shop.db.settle.assert_not_awaited()


async def test_a_secret_is_sent_in_the_name_of_the_server(shop):
    row = purchase(kind="secret", content="CODE-1", status="done")
    await service.deliver(shop.bot, shop.guild, shop.config, shop.member, row)
    call = shop.bot.notifications.send_dm.await_args.kwargs
    assert call["variables"]["content"] == "CODE-1" and "CODE-1" not in call["content"].body
    assert call["source"].author.value == "guild" and row["dm_sent"]
    shop.bot.notifications.send_dm.side_effect = RuntimeError
    await service.deliver(shop.bot, shop.guild, shop.config, shop.member, row)
    assert row["dm_sent"] is False                     # still shown in the answer


def test_what_blocks_a_purchase_before_paying(shop):
    problem = lambda item, *roles: service.delivery_problem(  # noqa: E731
        shop.guild, shop.config, find_item(shop.config, item),
        NS(roles=[NS(id=r) for r in roles]))
    assert problem("r1") is None and problem("s1") is None
    assert problem("r1", ROLE) == "economy_owned"
    assert problem("c1") == "economy_required_role" and problem("c1", 8) is None
    shop.config["orders_channel_id"] = 404
    assert problem("c1", 8) == "economy_undeliverable"
    shop.guild.me.guild_permissions = discord.Permissions.none()
    assert problem("r1") == "economy_undeliverable"


async def test_expired_roles_are_taken_back_or_tried_later(shop, monkeypatch):
    shop.bot.get_guild = lambda i: shop.guild
    shop.db.expired_roles.return_value = [purchase(status="done")]
    assert await service.take_back_expired_roles(shop.bot) == 1
    shop.db.role_expired.assert_awaited_with(12)
    shop.member.remove_roles.side_effect = forbidden()
    assert await service.take_back_expired_roles(shop.bot) == 0
    shop.db.role_expired.assert_awaited_with(12, retry=service.RETRY)
    monkeypatch.setattr(service, "get_or_fetch_member", AsyncMock(return_value=None))
    await service.take_back_expired_roles(shop.bot)
    shop.db.role_expired.assert_awaited_with(12, retry=service.RETRY)
    shop.guild.get_role.side_effect = lambda i: None   # the role was deleted
    await service.take_back_expired_roles(shop.bot)
    shop.db.role_expired.assert_awaited_with(12)


@pytest.mark.parametrize("has_role", [True, False])
async def test_an_interrupted_purchase_is_finished_or_refunded(shop, has_role):
    shop.member.roles = [NS(id=ROLE)] if has_role else []
    shop.db.interrupted.return_value = [purchase()]
    await service.settle_interrupted(shop.bot)
    shop.db.settle.assert_awaited_once_with(GUILD, 12, refund=not has_role)


# --------------------------------------------------------------------------- #
# Screens
# --------------------------------------------------------------------------- #

def check(view):
    payload = json.dumps(view.to_components(), ensure_ascii=False)
    assert view.total_children_count <= 40 and view.content_length() <= 4000
    assert not re.search(r"\[(modules|commands|activity|actions)\.", payload)
    assert not re.search(r"\{\w+\}", payload), payload
    return payload


def panel_view(stored, locale, screen):
    return panel.EconomyConfigView(stored, locale, screen, codes=3, item_id=(
        stored["items"][-1]["id"] if screen == "item" else None))


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("screen", ("home", "item", *panel.SCREENS))
@pytest.mark.parametrize("stored", [None, FULL, FULL_SHOP, {**FULL, "currency": ODDIES}],
                         ids=["new", "full", "full_shop", "oddies"])
def test_every_panel_screen_fits(screen, locale, stored):
    if stored is not None or screen != "item":
        check(panel_view(stored, locale, screen))


@pytest.mark.parametrize("locale", LOCALES)
def test_every_modal_fits(locale):
    new, config = normalize_config(None), normalize_config(FULL)
    modals = [panel.ItemModal(locale, c, kind) for kind in mod.KINDS for c in (new, config)]
    for item in config["items"]:
        modals += [panel.ItemModal(locale, config, item["kind"], item),
                   panel.LimitsModal(locale, item), panel.ItemImageModal(locale, item),
                   panel.SecretModal(locale, item)]
    modals += [cls(locale, config) for cls in (
        panel.CurrencyModal, panel.DailyModal, panel.LevelUpModal)]
    modals.append(views.QuestionModal(config["items"][1], locale, 300))
    for modal in modals:
        data = modal.to_dict()
        assert len(data["components"]) <= 5 and not data["title"].startswith("[")
        assert "[modules." not in json.dumps(data, ensure_ascii=False)


def member_views(locale):
    config = normalize_config(FULL)
    shop_rows = [{**i, "left": left} for i, left in zip(
        normalize_config(FULL_SHOP)["items"], [None, 0, 4] * 9)]
    info = {"balance": 10, "rank": 1, "gift": True, "daily_streak": 3, "config": config}
    member = NS(display_name="A*b", name="ab")
    until = datetime.now(timezone.utc) + timedelta(days=3)
    yield views.build_balance_view(member, info, COIN, locale, badge="[x](y)")
    yield views.ShopView(shop_rows, COIN, 42, locale, 2)
    yield views.ShopView([], COIN, 42, locale)
    for item in config["items"]:
        yield views.build_item_view({**item, "left": 2}, COIN, 10, locale)
        yield views.build_bought_view(purchase(kind=item["kind"], content="x", expires_at=until),
                                      COIN, locale)
    for status in ("pending", "done", "refunded"):
        yield views.OrderView(purchase(status=status, handled_by=7, note="a\nb"), COIN, locale)


@pytest.mark.parametrize("locale", LOCALES)
def test_every_member_message_fits(locale):
    for view in member_views(locale):
        check(view)


def test_every_control_answers_after_a_restart():
    registered = []
    bot = NS(add_dynamic_items=lambda *items: registered.extend(items))
    for cls in (panel.EconomyConfigView, views.ShopView, views.OrderView):
        cls.register_persistent(bot)
    drawn = [*member_views("fr"), *(panel_view(FULL, "fr", s)
                                    for s in ("home", "item", *panel.SCREENS))]
    ids = {i.custom_id for v in drawn for i in v.walk_children()
           if "moddy:economy:" in (getattr(i, "custom_id", None) or "")
           and not i.custom_id.endswith(":indicator")}
    assert len(ids) > 30
    for cid in ids:
        assert sum(bool(c.__discord_ui_compiled_template__.fullmatch(cid))
                   for c in registered) == 1, cid


def test_the_article_says_why_it_cannot_be_bought():
    item = {**normalize_config(FULL)["items"][0], "left": 2}

    def state(balance, **options):
        view = views.build_item_view({**item, **options.pop("item", {})}, COIN, balance, "en-US",
                                     **options)
        return next(i for i in view.walk_children()
                    if isinstance(i, views.BuyButton)).item.disabled, check(view)
    assert state(100)[0] is False
    assert state(40)[0] and "`60` 👑" in state(40)[1]
    assert state(100, item={"left": 0})[0]
    assert state(100, problem="economy_owned")[0]


def test_purchases_never_go_over_the_limit_of_a_message():
    rows = [purchase(item_name="*" * 60, content="x" * 1000) for _ in range(10)]
    assert len(views.purchases_text(rows, "fr")) < 3500


async def test_two_quick_clicks_buy_once(monkeypatch):
    run = AsyncMock()
    monkeypatch.setattr(views, "run_interaction", run)
    interaction = NS(user=NS(id=1), client=NS(activity_rewards=NS(
        cooldown=lambda key, seconds: False)))
    await views._buy(interaction, "r1", 100)
    run.assert_not_awaited()


def fake_interaction(config):
    stored = {"config": config}

    async def save(guild_id, module_id, new, **kwargs):
        stored["config"] = new
        return True, None
    manager = NS(get_module_config=AsyncMock(side_effect=lambda *a, **k: stored["config"]),
                 save_module_config=save)
    db = NS(economy=AsyncMock(get_image=AsyncMock(return_value=None),
                              sold=AsyncMock(return_value={}),
                              secrets_left=AsyncMock(return_value={})))
    return NS(client=NS(module_manager=manager, db=db), guild_id=GUILD, user=NS(id=1),
              locale="fr", response=NS(is_done=lambda: True),
              edit_original_response=AsyncMock()), stored, db.economy


@pytest.fixture
def allowed(monkeypatch):
    monkeypatch.setattr(panel, "check_guild_perms", AsyncMock(return_value=True))
    monkeypatch.setattr(panel, "external_view", lambda *a, **k: None)
    monkeypatch.setattr(panel, "refuse_unassignable_roles", AsyncMock(return_value=False))


async def test_adding_articles_from_the_panel(allowed):
    interaction, stored, db = fake_interaction({"state": "active"})
    modal = panel.ItemModal("fr", normalize_config(None), "role")
    modal.role._values = [NS(id=ROLE, name="VIP")]
    modal.numbers["price"][0]._value, modal.numbers["days"][0]._value = "1 500", "7"
    await modal.on_submit(interaction)
    item = stored["config"]["items"][0]
    assert (item["name"], item["price"], item["days"], item["role_id"]) == ("VIP", 1500, 7, ROLE)
    modal = panel.ItemModal("fr", normalize_config(None), "secret")
    modal.name._value, modal.numbers["price"][0]._value = "Link", "5"
    modal.content._value = "https://x"
    await modal.on_submit(interaction)
    secret = stored["config"]["items"][1]
    db.set_secrets.assert_awaited_once_with(GUILD, secret["id"], ["https://x"], shared=True)
    assert "https://x" not in json.dumps(stored["config"])      # never in the config


async def test_deleting_an_article_forgets_its_secrets(allowed):
    interaction, stored, db = fake_interaction(FULL)
    await panel.EconomyItemButton("ask", "s1").callback(interaction)
    assert len(stored["config"]["items"]) == 3                  # asked first
    await panel.EconomyItemButton("delete", "s1").callback(interaction)
    assert [i["id"] for i in stored["config"]["items"]] == ["r1", "c1"]
    db.forget_items.assert_awaited_once_with(GUILD, ["r1", "c1"])


async def test_one_code_per_line(allowed):
    interaction, _, db = fake_interaction(FULL)
    modal = panel.SecretModal("fr", {"id": "s1"})
    modal.mode._value, modal.content._value = "codes", "A\n\n B \nA"
    await modal.on_submit(interaction)
    db.set_secrets.assert_awaited_once_with(GUILD, "s1", ["A", "B"], shared=False)


# --------------------------------------------------------------------------- #
# Commands and texts
# --------------------------------------------------------------------------- #

def test_the_leaderboard_is_published_once_for_two_modules():
    from bot import ModdyBot
    from cogs.leaderboard import leaderboard_command
    added = {}

    def add(command, guild, override=False):
        assert override or command.name not in added
        added[command.name] = command
    fake = NS(tree=NS(clear_commands=lambda guild: None, add_command=add), _guild_only_commands=[],
              module_slash_commands={"levels": [leaderboard_command],
                                     "economy": [leaderboard_command]},
              staff_slash_groups=[], staff_guild_commands=[])
    ModdyBot._register_guild_command_set(fake, NS(id=1), set(), {"levels", "economy"})
    assert list(added) == ["leaderboard"]


def test_the_coin_is_a_valid_application_emoji():
    from PIL import Image
    path = views.ASSETS / "economy" / "oddie.png"
    with Image.open(path) as image:
        assert image.size == (128, 128) and image.mode == "RGBA"
    assert path.stat().st_size < 256 * 1024


def test_texts_exist_in_the_five_languages():
    def keys(node, prefix=""):
        for key, value in node.items():
            if isinstance(value, dict):
                yield from keys(value, f"{prefix}{key}.")
            else:
                yield prefix + key, sorted(re.findall(r"\{\w+\}", value))
    found = []
    for locale in LOCALES:
        data = json.loads(Path(f"locales/{locale}.json").read_text(encoding="utf-8"))
        found.append({name: dict(keys(node)) for name, node in (
            ("module", data["modules"]["economy"]), ("actions", data["actions"]["economy"]),
            ("commands", data["commands"]["economy"]), ("board", data["commands"]["leaderboard"]),
            ("reasons", {k: v for k, v in data["actions"]["reasons"].items()
                         if k.startswith("economy_")}))})
    assert all(other == found[0] for other in found)


def test_typing_economy_finds_every_command():
    from cogs import economy as cog
    twins = {c.name: c for c in cog.economy_group.commands}
    assert set(twins) == {"balance", "daily", "shop", "leaderboard"}
    member = twins["balance"].get_parameter("member")
    assert not member.required and str(member.description).startswith("The member to look at")
    # Discord hides a whole command or nothing: the staff ones stay apart.
    assert cog.economy_group.default_permissions is None
    assert cog.staff_group.default_permissions.manage_guild
    assert {c.name for c in cog.staff_group.commands} == {"add", "remove", "set"}
