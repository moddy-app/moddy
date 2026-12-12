"""``/config`` → Shades → Triggers → Emojis, GIFs & jokes (PLAN §10.1, §10.2, §11, P2-14).

- Server emojis: favourites (offered first) and excluded (never used), two
  selects over the server's emojis (the first 25).
- GIFs: frequency (never / rare / sometimes), the server's bank (state,
  tags), add one (Modal V2: stable link, English tags, description; SafeSearch
  before it is usable), remove one.
- Jokes: dark humour and 18+ switches (18+ only ever in NSFW channels).

Persistent (rule 8): stable ``moddy:shades:exprcfg:<item>`` custom ids on a
``timeout=None`` view registered in ``utils/persistent_views.py``; Manage
Server is re-checked on every click, every value re-read on each click.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from modules.configs._common import ack, check_guild_perms, crumb, show
from utils.emojis import BACK, INFO, MODDY_SQUARE_MIN
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.shades_expression_config")

_MODULE_ID = "shades"
_PREFIX = "moddy:shades:exprcfg"
CID = {name: f"{_PREFIX}:{name}" for name in (
    "favorites", "excluded", "frequency", "add", "remove", "dark", "adult", "back")}


def _ec(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.expression.{key}", locale=locale, **kwargs)


def gif_line(row: Dict[str, Any], locale: str) -> str:
    """One GIF of the server's bank, every value in backticks (rule 6)."""
    return _ec("gif_line", locale, id=f"`{row['id']}`",
               state=_ec(f"states.{row.get('state', 'pending')}", locale),
               tags=", ".join(f"`{tag}`" for tag in row.get("tags") or ()) or "`-`",
               url=f"`{str(row.get('url', ''))[:120]}`")


def apply_ids(config: Dict[str, Any], key: str, values: List[str]) -> Dict[str, Any]:
    emojis = dict(config.get("server_emojis") or {})
    emojis.setdefault("favorites", [])
    emojis.setdefault("excluded", [])
    emojis[key] = [v for v in values if v.isdigit()][:25]
    other = "excluded" if key == "favorites" else "favorites"
    emojis[other] = [v for v in emojis[other] if str(v) not in emojis[key]]
    config["server_emojis"] = emojis
    return config


def apply_frequency(config: Dict[str, Any], value: str) -> Dict[str, Any]:
    from shades.expression import GIF_FREQUENCIES

    if value in GIF_FREQUENCIES:
        gifs = dict(config.get("gifs") or {})
        gifs["frequency"] = value
        config["gifs"] = gifs
    return config


def apply_joke_switch(config: Dict[str, Any], key: str) -> Dict[str, Any]:
    jokes = dict(config.get("jokes") or {})
    jokes[key] = jokes.get(key) is not True
    config["jokes"] = jokes
    return config


async def _save(interaction: discord.Interaction, edit) -> Optional[str]:
    bot = interaction.client
    locale = i18n.get_user_locale(interaction)
    saved = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
    if not saved:
        return _ec("save_first", locale)
    config = edit(dict(saved))
    config.pop("state", None)  # the Manage panel owns the state
    ok, error = await bot.module_manager.save_module_config(
        interaction.guild_id, _MODULE_ID, config, actor_id=interaction.user.id, locale=locale)
    return _ec("saved", locale) if ok else t("modules.config.save.error", locale=locale,
                                            error=error)


def _emoji_options(guild, selected: List[int]) -> List[discord.SelectOption]:
    out = []
    for emoji in list(getattr(guild, "emojis", None) or ())[:25]:
        out.append(discord.SelectOption(
            label=str(emoji.name)[:100], value=str(emoji.id),
            emoji=discord.PartialEmoji(name=emoji.name, id=emoji.id,
                                       animated=bool(getattr(emoji, "animated", False))),
            default=emoji.id in selected))
    return out


class AddGifModal(BaseModal):
    """Link (stable host), English tags, short description."""

    def __init__(self, locale: str):
        super().__init__(title=_ec("add.modal_title", locale)[:45], timeout=None)
        self.locale = locale
        self.url = ui.TextInput(style=discord.TextStyle.short, max_length=500, required=True,
                                placeholder="https://media.tenor.com/...")
        self.tags = ui.TextInput(style=discord.TextStyle.short, max_length=200, required=True,
                                 placeholder="applause, celebrate")
        self.description = ui.TextInput(style=discord.TextStyle.paragraph, max_length=200,
                                        required=False)
        for key, item in (("url", self.url), ("tags", self.tags),
                          ("description", self.description)):
            self.add_item(ui.Label(text=_ec(f"add.fields.{key}", locale)[:45],
                                   description=_ec(f"add.fields.{key}_description", locale)[:100],
                                   component=item))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from services import shades_gifs

        result = await shades_gifs.add_guild_gif(
            interaction.client, interaction.guild_id, url=self.url.value, tags=self.tags.value,
            description=self.description.value or "", added_by=interaction.user.id)
        note = _ec(f"add.results.{result.status}", self.locale)
        await show(interaction, await ShadesExpressionView.build(
            interaction.client, interaction.guild_id, self.locale, note=note))


class ShadesExpressionView(BaseView):
    """Server emojis + GIF bank + joke switches. Persistent; Manage Server per click."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *, guild=None,
                 config: Optional[Dict[str, Any]] = None, gifs: Optional[list] = None,
                 note: Optional[str] = None, gifs_unavailable: bool = False):
        super().__init__()  # timeout=None
        from shades.expression import GIF_FREQUENCIES, settings_of

        self.bot = bot
        self.locale = locale
        settings = settings_of(config or {})
        rows = gifs or []
        container = ui.Container()
        container.add_item(crumb(locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_ec('title', locale)}"))
        container.add_item(ui.TextDisplay(_ec("description", locale)))
        if note:
            container.add_item(ui.TextDisplay(f"-# {INFO} {note}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # Server emojis.
        container.add_item(ui.TextDisplay(
            f"**{_ec('emojis.section_title', locale)}**\n-# {_ec('emojis.section_description', locale)}"))
        for key, selected in (("favorites", settings.emojis.favorites),
                              ("excluded", settings.emojis.excluded)):
            options = _emoji_options(guild, list(selected))
            select = ui.Select(custom_id=CID[key], min_values=0,
                               max_values=max(1, len(options)),
                               placeholder=_ec(f"emojis.{key}_placeholder", locale)[:150],
                               options=options or [discord.SelectOption(label="-", value="none")],
                               disabled=not options)
            select.callback = self.on_favorites if key == "favorites" else self.on_excluded
            container.add_item(ui.ActionRow(select))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # GIFs.
        container.add_item(ui.TextDisplay(
            f"**{_ec('gifs.section_title', locale)}**\n-# {_ec('gifs.section_description', locale)}"))
        frequency = ui.Select(custom_id=CID["frequency"], min_values=1, max_values=1, options=[
            discord.SelectOption(label=_ec(f"gifs.frequencies.{f}", locale)[:100], value=f,
                                 default=f == settings.gifs.frequency) for f in GIF_FREQUENCIES])
        frequency.callback = self.on_frequency
        container.add_item(ui.ActionRow(frequency))
        lines = [gif_line(r, locale) for r in rows]
        body = (_ec("gifs.unavailable", locale) if gifs_unavailable
                else "\n".join(lines)[:2500] if lines else _ec("gifs.empty", locale))
        container.add_item(ui.TextDisplay(body))
        remove_options = [discord.SelectOption(label=f"#{r['id']} {', '.join(r.get('tags') or ())}"[:100],
                                               value=str(r["id"])) for r in rows[:25]]
        remove = ui.Select(custom_id=CID["remove"], min_values=1, max_values=1,
                           placeholder=_ec("gifs.remove_placeholder", locale)[:150],
                           options=remove_options or [discord.SelectOption(label="-", value="none")],
                           disabled=not remove_options)
        remove.callback = self.on_remove
        container.add_item(ui.ActionRow(remove))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # Jokes (buttons show nothing: the current value is written, rule 9).
        container.add_item(ui.TextDisplay(
            f"**{_ec('jokes.section_title', locale)}**\n-# {_ec('jokes.section_description', locale)}"
            f"\n{_ec('jokes.dark_on' if settings.jokes.allow_dark else 'jokes.dark_off', locale)}"
            f"\n{_ec('jokes.adult_on' if settings.jokes.allow_adult else 'jokes.adult_off', locale)}"))
        self.add_item(container)

        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=CID["back"])
        back.callback = self.on_back
        add = ui.Button(label=_ec("add.button", locale)[:80], style=discord.ButtonStyle.secondary,
                        custom_id=CID["add"])
        add.callback = self.on_add
        dark = ui.Button(label=_ec("jokes.dark_disable" if settings.jokes.allow_dark
                                   else "jokes.dark_enable", locale)[:80],
                         style=discord.ButtonStyle.secondary, custom_id=CID["dark"])
        dark.callback = self.on_dark
        adult = ui.Button(label=_ec("jokes.adult_disable" if settings.jokes.allow_adult
                                    else "jokes.adult_enable", locale)[:80],
                          style=discord.ButtonStyle.secondary, custom_id=CID["adult"])
        adult.callback = self.on_adult
        self.add_item(ui.ActionRow(back, add, dark, adult))

    @classmethod
    async def build(cls, bot, guild_id: int, locale: str, *,
                    note: Optional[str] = None) -> "ShadesExpressionView":
        from services import shades_gifs

        config = await bot.module_manager.get_module_config(guild_id, _MODULE_ID) or {}
        rows = await shades_gifs.list_guild(bot, guild_id)
        return cls(bot, locale, guild=bot.get_guild(guild_id), config=config, gifs=rows or [],
                   note=note, gifs_unavailable=rows is None)

    async def _apply(self, interaction: discord.Interaction, edit) -> None:
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        note = await _save(interaction, edit)
        await show(interaction, await ShadesExpressionView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction), note=note))

    @staticmethod
    def _values(interaction: discord.Interaction) -> List[str]:
        return [str(v) for v in (interaction.data or {}).get("values") or []]

    async def on_favorites(self, interaction: discord.Interaction):
        values = self._values(interaction)
        await self._apply(interaction, lambda c: apply_ids(c, "favorites", values))

    async def on_excluded(self, interaction: discord.Interaction):
        values = self._values(interaction)
        await self._apply(interaction, lambda c: apply_ids(c, "excluded", values))

    async def on_frequency(self, interaction: discord.Interaction):
        values = self._values(interaction)
        await self._apply(interaction, lambda c: apply_frequency(c, values[0] if values else ""))

    async def on_dark(self, interaction: discord.Interaction):
        await self._apply(interaction, lambda c: apply_joke_switch(c, "allow_dark"))

    async def on_adult(self, interaction: discord.Interaction):
        await self._apply(interaction, lambda c: apply_joke_switch(c, "allow_adult"))

    async def on_add(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await interaction.response.send_modal(AddGifModal(i18n.get_user_locale(interaction)))

    async def on_remove(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        locale = i18n.get_user_locale(interaction)
        values = self._values(interaction)
        note = None
        if values and values[0].isdigit():
            from services import shades_gifs

            ok = await shades_gifs.remove_guild_gif(interaction.client, interaction.guild_id,
                                                    int(values[0]))
            note = _ec("saved" if ok else "failed", locale)
        await show(interaction, await ShadesExpressionView.build(
            interaction.client, interaction.guild_id, locale, note=note))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_triggers_config import ShadesTriggersView

        await show(interaction, await ShadesTriggersView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction)))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())
