"""``/config`` → Economy.

A home with one line per question (which currency, what is sold, what earns
money, the card, exclusions) and one screen for each. Every change is saved at
once and the screen redrawn, so there is nothing to lose by leaving.

An article is added by picking what is sold: the form that opens only asks
what that kind needs. The rest (stock, limits, picture) is on its own screen.

Persistence: every control is a :class:`discord.ui.DynamicItem` whose custom_id
names what it does (and the article); the config is read again on each click.
Auth: Manage Server, re-checked on every click.
"""

from __future__ import annotations

import io
import logging
import re
from typing import Any, Callable, Dict, List, Optional

import discord
from discord import ui

from activity import sources as src
from cogs.error_handler import BaseView
from economy.money import (
    CURRENCIES, MAX_PRICE, ODDIES, ODDIES_DAILY_GIFT, ODDIES_DAILY_LIMIT, ODDIES_NAME, Currency,
    currency_of, daily_gift, today,
)
from levels.card import SHADES
from modules.configs._common import (
    ack, check_guild_perms, config_state, crumb, external_view, load_before_modal,
    module_manage_button, open_main_config, quote, refuse_unassignable_roles, say, state_accent,
)
from modules.configs._rewards import (
    EXCLUDED_CHANNELS, CardColorModal, CardImageModal, ImageModal, NumbersModal, SourceModal,
    source_line,
)
from modules.config_schema import short
from modules.economy import (
    KINDS, MAX_CURRENCY_NAME, MAX_DAYS, MAX_DESCRIPTION, MAX_EXCLUDED, MAX_ITEMS, MAX_NAME,
    MAX_QUESTION, MAX_STOCK, MODULE_ID, ODDIES_SOURCES, find_item, new_item_id, normalize_config,
    normalize_item, read_emoji,
)
from modules.levels import CARD_BACKGROUNDS
from utils.emojis import (
    BACK, BUSINESS, DELETE, DONE, EDIT, ERROR, IMAGE, PACKAGE, ROLE, TOGGLE_OFF, TOGGLE_ON,
    SAVINGS, VISIBILITY_OFF,
)
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.economy_config")

KIND_ICONS = {"role": ROLE, "custom": PACKAGE, "secret": VISIBILITY_OFF}
SCREENS = ("currency", "shop", "gains", "card", "limits")
ITEM_IMAGE = "article.jpg"
MAX_SECRET = 1000                 # one hidden text, shown whole in a message
MAX_SECRETS_INPUT = 4000          # Discord's limit for a text field
_ORDER_CHANNELS = [discord.ChannelType.text, discord.ChannelType.news]


def _tc(key: str, locale: str, **values) -> str:
    return t(f"modules.economy.config.{key}", locale=locale, **values)


# --------------------------------------------------------------------------- #
# Reading, saving, drawing
# --------------------------------------------------------------------------- #

async def _load(bot, guild_id: int) -> Optional[Dict[str, Any]]:
    return await bot.module_manager.get_module_config(guild_id, MODULE_ID, raise_errors=True)


async def render(interaction: discord.Interaction, screen: str = "home", **options) -> None:
    """Draw ``screen`` from what is stored now."""
    await ack(interaction)
    bot, guild_id = interaction.client, interaction.guild_id
    locale = i18n.get_user_locale(interaction)
    stored = await _load(bot, guild_id)
    view = external_view(bot, guild_id, locale, MODULE_ID, stored)
    if view is None:
        config = normalize_config(stored)
        if screen == "card":
            options["preview"] = await _draw_preview(interaction, config, locale)
        elif screen == "item":
            if find_item(config, options["item_id"]) is None:   # deleted meanwhile
                screen, options = "shop", {}
            else:
                options.update(await _item_state(bot, guild_id, options["item_id"]))
        view = await build(bot, guild_id, locale, stored, screen, **options)
    preview = getattr(view, "preview", None)
    await interaction.edit_original_response(view=view,
                                             attachments=[preview] if preview else [])


async def _item_state(bot, guild_id: int, item_id: str) -> Dict[str, Any]:
    db = bot.db.economy
    image = await db.get_image(guild_id, item_id)
    return {"preview": discord.File(io.BytesIO(image), filename=ITEM_IMAGE) if image else None,
            "sold": (await db.sold(guild_id, [item_id])).get(item_id, 0),
            "codes": (await db.secrets_left(guild_id, [item_id])).get(item_id, 0)}


async def _draw_preview(interaction: discord.Interaction, config: Dict[str, Any],
                        locale: str) -> Optional[discord.File]:
    """The balance card of whoever is configuring, with a flattering balance."""
    from utils.economy_views import draw_balance
    info = {"balance": 12_480, "rank": 1, "gift": False, "daily_day": today(), "daily_streak": 5,
            "config": {**config, "daily_amount": config["daily_amount"] or 1}}
    try:
        return await draw_balance(interaction.client, interaction.user, info,
                                  await currency_of(interaction.client, config, locale), locale,
                                  margin=0)
    except Exception:  # noqa: BLE001 - the settings work without their preview
        logger.warning("Balance card preview failed in %s", interaction.guild_id, exc_info=True)
        return None


async def build(bot, guild_id: int, locale: str, stored: Optional[Dict[str, Any]],
                screen: str = "home", **options) -> "EconomyConfigView":
    activity = getattr(bot, "activity_rewards", None)
    available = (await activity.available_sources(guild_id) if activity is not None
                 else [key for key, source in src.SOURCES.items() if source.module is None])
    config = normalize_config(stored)
    oddies = await currency_of(bot, {**config, "currency": ODDIES}, locale)
    current = oddies if config["currency"] == ODDIES else await currency_of(bot, config, locale)
    return EconomyConfigView(stored, locale, screen, available=available, currency=current,
                             **options)


async def save(interaction: discord.Interaction, screen: str,
               change: Callable[[Dict[str, Any]], Any], **options) -> bool:
    """Apply ``change`` to the stored config, save it, redraw ``screen``."""
    await ack(interaction)
    ok = await _store(interaction, change)
    await render(interaction, screen, **options)
    return ok


async def _store(interaction: discord.Interaction,
                 change: Callable[[Dict[str, Any]], Any]) -> bool:
    config = normalize_config(await _load(interaction.client, interaction.guild_id))
    change(config)
    ok, error = await interaction.client.module_manager.save_module_config(
        interaction.guild_id, MODULE_ID, config, actor_id=interaction.user.id,
        locale=i18n.get_user_locale(interaction))
    if not ok:
        await say(interaction, f"{ERROR} {error}")
    return ok


def _change_item(item_id: str, **values) -> Callable[[Dict[str, Any]], None]:
    def change(config: Dict[str, Any]) -> None:
        item = find_item(config, item_id)
        if item is not None:
            item.update(values)
    return change


# --------------------------------------------------------------------------- #
# Controls
# --------------------------------------------------------------------------- #

_BUTTONS = ("home", "main", "enable", "name", "daily", "streak", "level_up", "card_color",
            "card_auto", "card_image", *SCREENS)
_ITEM_BUTTONS = ("show", "edit", "limits", "image", "noimage", "content", "ask", "delete")


async def _open(interaction: discord.Interaction, build_modal) -> None:
    """Open the modal ``build_modal(locale, config)`` makes (None = redraw)."""
    ok, stored = await load_before_modal(
        interaction, _load(interaction.client, interaction.guild_id))
    if not ok:
        return
    modal = build_modal(i18n.get_user_locale(interaction), normalize_config(stored))
    if modal is None:
        await render(interaction, "shop")
        return
    modal.bot = interaction.client
    await interaction.response.send_modal(modal)


class EconomyConfigButton(
    ui.DynamicItem[ui.Button],
    template=rf"moddy:economy:cfgbtn:(?P<action>{'|'.join(_BUTTONS)})",
):
    def __init__(self, action: str, *, label: str = "", emoji: Optional[str] = None,
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary):
        super().__init__(ui.Button(
            label=label or action, emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            style=style, custom_id=f"moddy:economy:cfgbtn:{action}"))
        self.action = action

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["action"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        action = self.action
        if action == "main":
            await open_main_config(interaction)
        elif action == "home" or action in SCREENS:
            await render(interaction, action)
        elif action == "enable":
            await save(interaction, "home", lambda config: None)
        elif action == "card_auto":
            await save(interaction, "card", lambda c: c.update(card_color=None))
        elif action == "streak":
            await save(interaction, "gains", lambda c: c.update(
                daily_streak=not c["daily_streak"]))
        elif action in ("card_color", "card_image"):
            modal = CardColorModal if action == "card_color" else CardImageModal
            await _open(interaction, lambda locale, config: modal(locale, config, save))
        else:
            await _open(interaction, {"name": CurrencyModal, "daily": DailyModal,
                                      "level_up": LevelUpModal}[action])


class EconomyItemButton(
    ui.DynamicItem[ui.Button],
    template=(rf"moddy:economy:cfgitem:(?P<action>{'|'.join(_ITEM_BUTTONS)}):"
              r"(?P<item>[\w-]{1,16})"),
):
    """What concerns one article."""

    def __init__(self, action: str, item_id: str, *, label: str = "",
                 emoji: Optional[str] = None,
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary):
        super().__init__(ui.Button(
            label=label or action, emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            style=style, custom_id=f"moddy:economy:cfgitem:{action}:{item_id}"))
        self.action, self.item_id = action, item_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["action"], match["item"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        action, item_id = self.action, self.item_id
        db = interaction.client.db.economy
        if action in ("show", "ask"):
            await render(interaction, "item", item_id=item_id, deleting=action == "ask")
        elif action == "noimage":
            await ack(interaction)
            await db.set_image(interaction.guild_id, item_id, None)
            await render(interaction, "item", item_id=item_id)
        elif action == "delete":
            await ack(interaction)
            if await _store(interaction, lambda c: c.update(
                    items=[i for i in c["items"] if i["id"] != item_id])):
                config = normalize_config(await _load(interaction.client, interaction.guild_id))
                await db.forget_items(interaction.guild_id, [i["id"] for i in config["items"]])
            await render(interaction, "shop")
        else:
            def modal(locale: str, config: Dict[str, Any]):
                item = find_item(config, item_id)
                if item is None:
                    return None
                if action == "edit":
                    return ItemModal(locale, config, item["kind"], item)
                return {"limits": LimitsModal, "image": ItemImageModal,
                        "content": SecretModal}[action](locale, item)
            await _open(interaction, modal)


class EconomyConfigSelect(
    ui.DynamicItem[ui.Select],
    template=r"moddy:economy:cfgsel:(?P<action>currency|source|add|item|background|shade)",
):
    def __init__(self, action: str, *, placeholder: Optional[str] = None,
                 options: Optional[List[discord.SelectOption]] = None):
        super().__init__(ui.Select(
            placeholder=placeholder, options=options or [discord.SelectOption(label="-", value="-")],
            custom_id=f"moddy:economy:cfgsel:{action}"))
        self.action = action

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["action"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        value = (interaction.data.get("values") or [""])[0]
        if self.action == "currency" and value in CURRENCIES:
            await save(interaction, "currency", lambda c: c.update(currency=value))
        elif self.action == "source" and value in src.SOURCES:
            await _open(interaction, lambda locale, config: SourceModal(
                locale, value, config["sources"][value], save, "gains"))
        elif self.action == "add" and value in KINDS:
            await _open(interaction, lambda locale, config: ItemModal(locale, config, value))
        elif self.action == "item":
            await render(interaction, "item", item_id=value)
        elif self.action == "shade" and value in SHADES:
            await save(interaction, "card", lambda c: c.update(card_shade=value))
        elif self.action == "background" and value in CARD_BACKGROUNDS:
            await self._set_background(interaction, value)
        else:
            await render(interaction)

    async def _set_background(self, interaction: discord.Interaction, value: str) -> None:
        if value == "image":
            ok, stored = await load_before_modal(
                interaction, interaction.client.db.levels.has_card_image(interaction.guild_id))
            if not ok:
                return
            if not stored:  # nothing to show yet: ask for the picture first
                modal = CardImageModal(i18n.get_user_locale(interaction), {}, save)
                modal.bot = interaction.client
                await interaction.response.send_modal(modal)
                return
        await save(interaction, "card", lambda c: c.update(card_background=value))


class EconomyConfigChannels(
    ui.DynamicItem[ui.ChannelSelect],
    template=r"moddy:economy:cfgchan:(?P<action>orders|excluded)",
):
    def __init__(self, action: str, *, placeholder: Optional[str] = None, selected=()):
        one = action == "orders"
        super().__init__(ui.ChannelSelect(
            placeholder=placeholder, min_values=1 if one else 0,
            max_values=1 if one else MAX_EXCLUDED,
            channel_types=_ORDER_CHANNELS if one else EXCLUDED_CHANNELS,
            default_values=[discord.Object(id=i) for i in selected if i],
            custom_id=f"moddy:economy:cfgchan:{action}"))
        self.action = action

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["action"])

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        ids = [int(v) for v in interaction.data.get("values") or []]
        if self.action == "excluded":
            await save(interaction, "limits", lambda c: c.update(excluded_channel_ids=ids))
        elif ids:
            await save(interaction, "shop", lambda c: c.update(orders_channel_id=ids[0]))
        else:
            await render(interaction, "shop")


class EconomyConfigRoles(
    ui.DynamicItem[ui.RoleSelect], template=r"moddy:economy:cfgrole:excluded",
):
    def __init__(self, *, placeholder: Optional[str] = None, selected=()):
        super().__init__(ui.RoleSelect(
            placeholder=placeholder, min_values=0, max_values=MAX_EXCLUDED,
            default_values=[discord.Object(id=i) for i in selected],
            custom_id="moddy:economy:cfgrole:excluded"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        ids = [int(v) for v in interaction.data.get("values") or []]
        await save(interaction, "limits", lambda c: c.update(excluded_role_ids=ids))


# --------------------------------------------------------------------------- #
# Modals
# --------------------------------------------------------------------------- #

class _Modal(NumbersModal):
    def add_text(self, label: str, limit: int, *, hint: Optional[str] = None,
                 default: Optional[str] = None, required: bool = False,
                 long: bool = False) -> ui.TextInput:
        field = ui.TextInput(
            max_length=limit, default=default, required=required,
            style=discord.TextStyle.paragraph if long else discord.TextStyle.short)
        self.add_item(ui.Label(text=label[:45], component=field,
                               description=hint[:100] if hint else None))
        return field

    def add_role(self, label: str, *, selected: Optional[int] = None, required: bool = False,
                 hint: Optional[str] = None) -> ui.RoleSelect:
        field = ui.RoleSelect(
            min_values=1 if required else 0, max_values=1, required=required,
            default_values=[discord.Object(id=selected)] if selected else [])
        self.add_item(ui.Label(text=label[:45], component=field,
                               description=hint[:100] if hint else None))
        return field


class CurrencyModal(_Modal):
    def __init__(self, locale: str, config: Dict[str, Any]):
        super().__init__(_tc("currency.custom", locale), locale)
        self.name = self.add_text(
            _tc("currency.name", locale), MAX_CURRENCY_NAME, default=config["currency_name"],
            hint=_tc("currency.name_hint", locale))
        self.emoji = self.add_text(
            _tc("currency.emoji", locale), 64, default=config["currency_emoji"],
            hint=_tc("currency.emoji_hint", locale))

    async def on_submit(self, interaction: discord.Interaction):
        await ack(interaction)
        typed, emoji = self.emoji.value.strip(), None
        if typed:
            emoji = read_emoji(typed, interaction.guild)
            if emoji is None:
                await say(interaction, f"{ERROR} {_tc('currency.emoji_unknown', self.locale)}")
                return
        await save(interaction, "currency", lambda c: c.update(
            currency_name=self.name.value.strip() or None, currency_emoji=emoji))


class DailyModal(_Modal):
    def __init__(self, locale: str, config: Dict[str, Any]):
        super().__init__(_tc("gains.daily", locale), locale)
        self.add_number("daily_amount", t("modules.economy.fields.daily_amount", locale=locale),
                        config["daily_amount"], 0, src.MAX_AMOUNT, zero_is_off=True)

    async def on_submit(self, interaction: discord.Interaction):
        values = await self.read(interaction)
        if values is not None:
            await save(interaction, "gains", lambda c: c.update(values))


class LevelUpModal(_Modal):
    def __init__(self, locale: str, config: Dict[str, Any]):
        super().__init__(_tc("gains.level_up", locale), locale)
        self.add_number("level_up_amount", t("modules.economy.fields.level_up_amount",
                                             locale=locale),
                        config["level_up_amount"], 0, src.MAX_AMOUNT, zero_is_off=True)

    on_submit = DailyModal.on_submit


class ItemModal(_Modal):
    """Add or change an article: only what its kind needs, five fields at most."""

    def __init__(self, locale: str, config: Dict[str, Any], kind: str,
                 item: Optional[Dict[str, Any]] = None):
        super().__init__(_tc(f"shop.kind.{kind}.label", locale), locale)
        self.kind, self.item = kind, item
        old = item or {}
        self.role = self.question = self.channel = self.content = None
        if kind == "role":
            self.role = self.add_role(_tc("item.role", locale), required=True,
                                      selected=old.get("role_id"))
        self.name = self.add_text(
            _tc("item.name", locale), MAX_NAME, default=old.get("name"), required=kind != "role",
            hint=_tc("item.name_role_hint", locale) if kind == "role" else None)
        self.add_number("price", t("modules.economy.fields.price", locale=locale),
                        old.get("price"), 1, MAX_PRICE, hint=_tc("item.price_hint", locale))
        self.description = self.add_text(
            _tc("item.description", locale), MAX_DESCRIPTION, default=old.get("description"),
            hint=_tc("item.description_hint", locale))
        if kind == "role":
            self.add_number("days", t("modules.economy.fields.days", locale=locale),
                            old.get("days", 0), 0, MAX_DAYS, hint=_tc("item.days_hint", locale))
        elif kind == "custom":
            self.question = self.add_text(
                _tc("item.question", locale), MAX_QUESTION, default=old.get("question"),
                hint=_tc("item.question_hint", locale))
            if not config["orders_channel_id"]:
                self.channel = ui.ChannelSelect(channel_types=_ORDER_CHANNELS, required=True)
                self.add_item(ui.Label(text=_tc("shop.orders", locale)[:45],
                                       description=_tc("shop.orders_hint", locale)[:100],
                                       component=self.channel))
        elif item is None:
            self.content = self.add_text(
                _tc("item.content", locale), MAX_SECRET, required=True, long=True,
                hint=_tc("item.content_hint", locale))

    async def on_submit(self, interaction: discord.Interaction):
        values = await self.read(interaction)
        if values is None:
            return
        await ack(interaction)
        name = self.name.value.strip()
        if self.role is not None:
            role = self.role.values[0]
            if await refuse_unassignable_roles(interaction, [role.id]):
                return
            values["role_id"], name = role.id, name or role.name[:MAX_NAME]
        if self.question is not None:
            values["question"] = self.question.value.strip() or None
        new_id = new_item_id()
        values.update(name=name, description=self.description.value.strip() or None)

        def change(config: Dict[str, Any]) -> None:
            if self.channel is not None:
                config["orders_channel_id"] = self.channel.values[0].id
            if self.item is not None:
                _change_item(self.item["id"], **values)(config)
            else:
                config["items"].append(normalize_item({"id": new_id, "kind": self.kind,
                                                       **values}))
        if not await _store(interaction, change):
            await render(interaction, "shop")
            return
        if self.content is not None:
            await interaction.client.db.economy.set_secrets(
                interaction.guild_id, new_id, [self.content.value.strip()], shared=True)
        await render(interaction, "item", item_id=self.item["id"] if self.item else new_id)


class LimitsModal(_Modal):
    def __init__(self, locale: str, item: Dict[str, Any]):
        super().__init__(_tc("item.limits", locale), locale)
        self.item_id = item["id"]
        for key in ("stock", "per_member"):
            self.add_number(key, t(f"modules.economy.fields.{key}", locale=locale), item[key],
                            0, MAX_STOCK, hint=_tc(f"item.{key}_hint", locale))
        self.role = self.add_role(_tc("item.required_role", locale),
                                  selected=item["required_role_id"],
                                  hint=_tc("item.required_role_hint", locale))

    async def on_submit(self, interaction: discord.Interaction):
        values = await self.read(interaction)
        if values is None:
            return
        role = next(iter(self.role.values), None)
        await save(interaction, "item", _change_item(
            self.item_id, required_role_id=role.id if role else None, **values),
            item_id=self.item_id)


class ItemImageModal(ImageModal):
    def __init__(self, locale: str, item: Dict[str, Any]):
        super().__init__(_tc("item.image", locale), locale)
        self.item_id = item["id"]

    async def store(self, interaction: discord.Interaction, image: bytes) -> None:
        await interaction.client.db.economy.set_image(interaction.guild_id, self.item_id, image)
        await render(interaction, "item", item_id=self.item_id)


class SecretModal(_Modal):
    """Replace what a secret article gives. What is stored is never shown again
    here: only the buyers read it."""

    def __init__(self, locale: str, item: Dict[str, Any]):
        super().__init__(_tc("item.content", locale), locale)
        self.item_id = item["id"]
        self.mode = ui.RadioGroup(required=True, options=[
            discord.RadioGroupOption(
                label=_tc(f"item.mode.{mode}.label", locale)[:100], value=mode,
                description=_tc(f"item.mode.{mode}.hint", locale)[:100],
                default=mode == "shared") for mode in ("shared", "codes")])
        self.add_item(ui.Label(text=_tc("item.mode.title", locale)[:45], component=self.mode))
        self.content = self.add_text(_tc("item.content", locale), MAX_SECRETS_INPUT,
                                     required=True, long=True,
                                     hint=_tc("item.content_replace", locale))

    async def on_submit(self, interaction: discord.Interaction):
        await ack(interaction)
        shared, text = self.mode.value != "codes", self.content.value.strip()
        contents = [text] if shared else list(dict.fromkeys(
            line.strip() for line in text.splitlines() if line.strip()))
        if not contents or any(len(content) > MAX_SECRET for content in contents):
            await say(interaction, f"{ERROR} " + _tc("item.content_length", self.locale,
                                                     max=MAX_SECRET))
            return
        await interaction.client.db.economy.set_secrets(
            interaction.guild_id, self.item_id, contents, shared=shared)
        await render(interaction, "item", item_id=self.item_id)


# --------------------------------------------------------------------------- #
# Screens
# --------------------------------------------------------------------------- #

class EconomyConfigView(BaseView):
    """One screen of the panel. Persistent through its dynamic items."""

    __persistent__ = True

    def __init__(self, stored: Optional[Dict[str, Any]] = None, locale: str = "en-US",
                 screen: str = "home", *, available: Optional[List[str]] = None,
                 currency: Optional[Currency] = None, preview: Optional[discord.File] = None,
                 item_id: Optional[str] = None, sold: int = 0, codes: Optional[int] = 0,
                 deleting: bool = False):
        super().__init__()  # timeout=None
        self.stored, self.locale = stored, locale
        self.config = normalize_config(stored)
        self.oddies = self.config["currency"] == ODDIES
        self.available = list(src.SOURCES) if available is None else available
        self.currency = currency or Currency(self.config["currency"], (
            ODDIES_NAME if self.oddies else self.config["currency_name"]
            or t("modules.economy.default_currency", locale=locale)),
            None if self.oddies else self.config["currency_emoji"])
        self.preview = preview
        self.item = find_item(self.config, item_id) if item_id else None
        self.sold, self.codes, self.deleting = sold, codes, deleting
        self.state = config_state(stored)
        self.box = ui.Container(accent_colour=state_accent(self.state))
        getattr(self, f"_{screen}")()

    # -- small helpers ---------------------------------------------------- #

    def _tc(self, key: str, **values) -> str:
        return _tc(key, self.locale, **values)

    def _head(self, title: str, text: str, *crumbs: str) -> None:
        self.box.add_item(crumb(self.locale, MODULE_ID, *crumbs))
        self.box.add_item(ui.TextDisplay(f"### {title}"))
        if text:
            self.box.add_item(ui.TextDisplay(text))
        self._line()

    def _screen(self, screen: str) -> None:
        title = self._tc(f"{screen}.title")
        icon = f"{BUSINESS} " if screen == "shop" else ""
        self._head(icon + title, self._tc(f"{screen}.description"), title)

    def _line(self) -> None:
        self.box.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

    def _text(self, title: str, hint: str = "") -> None:
        self.box.add_item(ui.TextDisplay(f"**{title}**" + (f"\n-# {hint}" if hint else "")))

    def _section(self, title: str, hint: str, accessory: ui.Item) -> None:
        self.box.add_item(ui.Section(f"**{title}**\n-# {hint}", accessory=accessory))

    def _edit(self, action: str) -> EconomyConfigButton:
        return EconomyConfigButton(action, label=self._tc("edit"), emoji=EDIT)

    def _select(self, action: str, options: List[discord.SelectOption],
                placeholder: Optional[str] = None) -> None:
        self.box.add_item(ui.ActionRow(EconomyConfigSelect(
            action, placeholder=placeholder, options=options)))

    def _finish(self, back: Optional[ui.Item] = None) -> None:
        self.add_item(self.box)
        self.add_item(ui.ActionRow(back or EconomyConfigButton(
            "home", label=t("modules.config.buttons.back", locale=self.locale), emoji=BACK)))

    # -- home -------------------------------------------------------------- #

    def _home(self) -> None:
        self._head(f"{SAVINGS} {self._tc('title')}", self._tc("description"))
        for screen in SCREENS:
            self._section(self._tc(f"{screen}.title"), self._summary(screen), self._edit(screen))
        self.add_item(self.box)
        row = ui.ActionRow(EconomyConfigButton(
            "main", label=t("modules.config.buttons.back", locale=self.locale), emoji=BACK))
        if self.stored:
            row.add_item(module_manage_button(MODULE_ID, self.locale, state=self.state))
        else:
            row.add_item(EconomyConfigButton("enable", label=self._tc("enable"), emoji=DONE,
                                             style=discord.ButtonStyle.success))
        self.add_item(row)

    def _summary(self, screen: str) -> str:
        c = self.config
        if screen == "currency":
            name = " ".join(filter(None, (self.currency.symbol, self.currency.name)))
            return f"{name} · {self._tc('currency.kind.' + c['currency'] + '.short')}"
        if screen == "shop":
            count = len(c["items"])
            return self._tc("shop.summary", count=f"`{count}`") if count else self._tc("shop.none")
        if screen == "gains":
            return self._tc("gains.fixed") if self.oddies else self._tc(
                "gains.summary", daily=self.currency.amount(c["daily_amount"]))
        if screen == "card":
            return t(f"modules.levels.config.card.background.{c['card_background']}",
                     locale=self.locale)
        count = len(c["excluded_channel_ids"]) + len(c["excluded_role_ids"])
        return self._tc("limits.summary", count=f"`{count}`") if count else self._tc("limits.none")

    # -- currency ------------------------------------------------------------ #

    def _currency(self) -> None:
        self._screen("currency")
        self._select("currency", [discord.SelectOption(
            label=self._tc(f"currency.kind.{kind}.label"), value=kind,
            description=self._tc(f"currency.kind.{kind}.hint")[:100],
            default=kind == self.config["currency"]) for kind in CURRENCIES])
        if not self.oddies:
            self._section(self._tc("currency.custom"),
                          self._tc("currency.example", amount=self.currency.amount(1250)),
                          self._edit("name"))
        self.box.add_item(ui.TextDisplay(f"-# {self._tc('currency.switch')}"))
        self._finish()

    # -- gains ----------------------------------------------------------------- #

    def _gains(self) -> None:
        self._screen("gains")
        if self.oddies:
            lines = [source_line(key, settings, self.locale, self.currency.amount)
                     for key, settings in ODDIES_SOURCES.items()
                     if src.is_on(key, settings) and key in self.available]
            self.box.add_item(ui.TextDisplay(quote("\n".join(lines))))
            self.box.add_item(ui.TextDisplay(self._tc(
                "gains.oddies", limit=self.currency.amount(ODDIES_DAILY_LIMIT),
                daily=self.currency.amount(ODDIES_DAILY_GIFT),
                top=self.currency.amount(daily_gift(ODDIES_DAILY_GIFT, 99)))))
            self._finish()
            return
        shown = [key for key in src.SOURCES if key in self.available]
        self._text(self._tc("gains.activity"))
        self.box.add_item(ui.TextDisplay(quote("\n".join(
            source_line(key, self.config["sources"][key], self.locale, self.currency.amount)
            for key in shown))))
        self._select("source", [discord.SelectOption(
            label=t(f"activity.sources.{key}.name", locale=self.locale)[:100], value=key)
            for key in shown], t("modules.levels.config.sources.placeholder", locale=self.locale))
        self._line()
        daily = self.config["daily_amount"]
        self._section(self._tc("gains.daily"), self._tc(
            "gains.daily_value", amount=self.currency.amount(daily)) if daily else self._tc("off"),
            self._edit("daily"))
        if daily:
            on = self.config["daily_streak"]
            self._section(self._tc("gains.streak"), self._tc(
                "gains.streak_hint", top=self.currency.amount(daily_gift(daily, 99))),
                EconomyConfigButton("streak", label=self._tc("on" if on else "off"),
                                    emoji=TOGGLE_ON if on else TOGGLE_OFF))
        level_up = self.config["level_up_amount"]
        self._section(self._tc("gains.level_up"), self._tc(
            "gains.level_up_value", amount=self.currency.amount(level_up))
            if level_up else self._tc("off"), self._edit("level_up"))
        self._finish()

    # -- shop --------------------------------------------------------------------- #

    def _shop(self) -> None:
        self._screen("shop")
        items = self.config["items"]
        clean = discord.utils.escape_markdown
        self.box.add_item(ui.TextDisplay(quote("\n".join(
            f"**{clean(short(item['name'], 40))}** · {self.currency.amount(item['price'])} · "
            f"{self._tc('shop.kind.' + item['kind'] + '.short')}" for item in items))
            if items else self._tc("shop.empty")))
        if len(items) < MAX_ITEMS:
            self._select("add", [discord.SelectOption(
                label=self._tc(f"shop.kind.{kind}.label"), value=kind,
                emoji=discord.PartialEmoji.from_str(KIND_ICONS[kind]),
                description=self._tc(f"shop.kind.{kind}.hint")[:100])
                for kind in KINDS], self._tc("shop.add"))
        if items:
            self._select("item", [discord.SelectOption(
                label=item["name"], value=item["id"],
                emoji=discord.PartialEmoji.from_str(KIND_ICONS[item["kind"]]),
                description=self.currency.plain(item["price"])[:100]) for item in items],
                self._tc("shop.change"))
        if self.config["orders_channel_id"] or any(i["kind"] == "custom" for i in items):
            self._line()
            self._text(self._tc("shop.orders"), self._tc("shop.orders_hint"))
            self.box.add_item(ui.ActionRow(EconomyConfigChannels(
                "orders", selected=[self.config["orders_channel_id"]])))
        self._finish()

    def _item(self) -> None:
        item, item_id = self.item, self.item["id"]
        button = lambda action, key, **kw: EconomyItemButton(  # noqa: E731
            action, item_id, label=self._tc(key), **kw)
        name = discord.utils.escape_markdown(item["name"])
        self._head(f"{KIND_ICONS[item['kind']]} {name}", discord.utils.escape_markdown(item["description"] or ""),
                   self._tc("shop.title"), name)
        if self.preview is not None:
            self.box.add_item(ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{ITEM_IMAGE}")))
        facts = [self.currency.amount(item["price"]), self._tc(f"shop.kind.{item['kind']}.short")]
        if item["kind"] == "role":
            facts.append(f"<@&{item['role_id']}>")
            facts.append(self._tc("item.days_value", days=f"`{item['days']}`") if item["days"]
                         else self._tc("item.forever"))
        self._section(" · ".join(facts), self._tc("item.question_value", question=item["question"])
                      if item["question"] else self._tc("item.sold", count=f"`{self.sold}`"),
                      button("edit", "edit", emoji=EDIT))
        limits = [self._tc(f"item.{key}_value", count=f"`{item[key]}`")
                  for key in ("stock", "per_member") if item[key]]
        if item["required_role_id"]:
            limits.append(self._tc("item.required_value", role=f"<@&{item['required_role_id']}>"))
        self._section(self._tc("item.limits"), " · ".join(limits) or self._tc("item.no_limits"),
                      button("limits", "edit", emoji=EDIT))
        if item["kind"] == "secret":
            self._section(self._tc("item.content"), self._tc("item.mode.shared.label")
                          if self.codes is None else self._tc("item.codes", count=f"`{self.codes}`")
                          if self.codes else self._tc("item.no_codes"),
                          button("content", "edit", emoji=EDIT))
        self._line()
        if self.deleting:
            self.box.add_item(ui.TextDisplay(self._tc("item.delete_ask")))
            self.box.add_item(ui.ActionRow(
                button("delete", "item.delete", emoji=DELETE, style=discord.ButtonStyle.danger),
                button("show", "item.keep")))
        else:
            row = ui.ActionRow(button(
                "image", "item.image_change" if self.preview else "item.image_add", emoji=IMAGE))
            if self.preview is not None:
                row.add_item(button("noimage", "item.image_remove"))
            row.add_item(button("ask", "item.delete", emoji=DELETE))
            self.box.add_item(row)
        self._finish(EconomyConfigButton("shop", label=t("modules.config.buttons.back",
                                                         locale=self.locale), emoji=BACK))

    # -- card ------------------------------------------------------------------ #

    def _card(self) -> None:
        self._screen("card")
        tl = lambda key: t(f"modules.levels.config.card.{key}", locale=self.locale)  # noqa: E731
        if self.preview is not None:
            self.box.add_item(ui.MediaGallery(discord.MediaGalleryItem(
                f"attachment://{self.preview.filename}")))
        c = self.config
        self._text(tl("background.title"))
        self._select("background", [discord.SelectOption(
            label=tl(f"background.{value}")[:100], value=value,
            default=value == c["card_background"]) for value in CARD_BACKGROUNDS])
        if c["card_background"] == "image":
            self._text(tl("shade.title"))
            self._select("shade", [discord.SelectOption(
                label=tl(f"shade.{value}")[:100], value=value,
                default=value == c["card_shade"]) for value in SHADES])
            self.box.add_item(ui.TextDisplay(f"-# {self._tc('card.shared')}"))
            self.box.add_item(ui.ActionRow(EconomyConfigButton(
                "card_image", label=tl("image_change"), emoji=EDIT)))
        self._line()
        color = c["card_color"]
        self._section(tl("color"), f"`#{color:06X}`" if color is not None
                      else self._tc("card.color_auto"), self._edit("card_color"))
        if color is not None:
            self.box.add_item(ui.ActionRow(EconomyConfigButton(
                "card_auto", label=tl("color_reset"))))
        self._finish()

    # -- limits --------------------------------------------------------------- #

    def _limits(self) -> None:
        self._screen("limits")
        tl = lambda key: t(f"modules.levels.config.limits.{key}", locale=self.locale)  # noqa: E731
        self._text(self._tc("limits.channels"), tl("channels_hint"))
        self.box.add_item(ui.ActionRow(EconomyConfigChannels(
            "excluded", placeholder=tl("channels_placeholder"),
            selected=self.config["excluded_channel_ids"])))
        self._text(self._tc("limits.roles"), tl("roles_hint"))
        self.box.add_item(ui.ActionRow(EconomyConfigRoles(
            placeholder=tl("roles_placeholder"), selected=self.config["excluded_role_ids"])))
        self._finish()

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(EconomyConfigButton, EconomyItemButton, EconomyConfigSelect,
                              EconomyConfigChannels, EconomyConfigRoles)
