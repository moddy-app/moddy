"""What the ``/config`` screens of the reward modules (Levels, Economy) share:
the modals for amounts, activity sources and the card, and how a source reads.

``save`` below is the panel's own ``save(interaction, screen, change)``.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Dict, Optional

import discord
from discord import ui

from core.activity import sources as src
from cogs.error_handler import BaseModal
from core.levels.card import HEIGHT, WIDTH, prepare_background
from moddy.ui import ColorPicker
from modules.configs._common import ack, say
from utils.emojis import ERROR
from utils.i18n import t

EXCLUDED_CHANNELS = [
    discord.ChannelType.text, discord.ChannelType.news, discord.ChannelType.voice,
    discord.ChannelType.stage_voice, discord.ChannelType.forum, discord.ChannelType.category]

MAX_IMAGE_BYTES = 8 * 1024 * 1024


def _tc(key: str, locale: str, **values) -> str:
    return t(f"modules.levels.config.{key}", locale=locale, **values)


def source_line(source: str, settings: Dict[str, int], locale: str,
                amount: Callable[[int], str]) -> str:
    """``**Messages** · `10` to `20` XP per message``. ``amount`` writes a gain."""
    spec = src.SOURCES[source]
    name = f"**{t(f'activity.sources.{source}.name', locale=locale)}**"
    if not src.is_on(source, settings):
        return f"{name} · {_tc('sources.off', locale)}"
    gain = amount(settings[spec.amounts[-1]])
    if spec.ranged and settings["min"] != settings["max"]:
        gain = _tc("sources.between", locale, min=settings['min'], max=gain)
    detail = _tc(f"sources.detail.{source}", locale,
                 **{g.key: f"{settings[g.key]}" for g in spec.guards})
    return f"{name} · {gain} {detail}"


class NumbersModal(BaseModal):
    """Number fields that name the wrong one instead of a generic refusal."""

    def __init__(self, title: str, locale: str):
        super().__init__(title=title[:45], timeout=None)
        self.locale = locale
        self.numbers: Dict[str, tuple] = {}

    def add_number(self, key: str, label: str, value: Any, low, high, *, kind=int,
                   zero_is_off: bool = False, hint: Optional[str] = None) -> None:
        if hint is None:
            hint = _tc("modal.zero_off" if zero_is_off else "modal.range", self.locale,
                       min=low, max=high)
        field = ui.TextInput(default=None if value is None else f"{value:g}"
                             if isinstance(value, float) else str(value),
                             max_length=max(9, len(str(high))), required=True)
        self.add_item(ui.Label(text=label[:45], description=hint[:100], component=field))
        self.numbers[key] = (field, label, low, high, kind)

    async def read(self, interaction: discord.Interaction) -> Optional[Dict[str, Any]]:
        values = {}
        for key, (field, label, low, high, kind) in self.numbers.items():
            try:
                value = kind("".join(field.value.split()).replace(",", "."))
            except ValueError:
                value = None
            if value is None or not low <= value <= high:
                await ack(interaction)
                await say(interaction, f"{ERROR} " + t(
                    "modules.levels.errors.range", locale=self.locale, field=label,
                    min=low, max=high))
                return None
            values[key] = value
        return values


class SourceModal(NumbersModal):
    """How much one source gives, and its guards. Built from the registry."""

    def __init__(self, locale: str, source: str, settings: Dict[str, int], save, screen: str):
        super().__init__(t(f"activity.sources.{source}.name", locale=locale), locale)
        self.source, self.save, self.screen = source, save, screen
        self.add_item(ui.TextDisplay(t(f"activity.sources.{source}.description", locale=locale)))
        spec = src.SOURCES[source]
        for name in spec.amounts:
            self.add_number(name, t(f"activity.fields.{name}", locale=locale), settings[name],
                            0, src.MAX_AMOUNT, zero_is_off=name != "min")
        for guard in spec.guards:
            self.add_number(guard.key, t(f"activity.fields.{guard.key}", locale=locale),
                            settings[guard.key], guard.minimum, guard.maximum)

    async def on_submit(self, interaction: discord.Interaction):
        values = await self.read(interaction)
        if values is not None:
            await self.save(interaction, self.screen,
                            lambda c: c["sources"].update({self.source: values}))


class CardColorModal(NumbersModal):
    def __init__(self, locale: str, config: Dict[str, Any], save):
        super().__init__(_tc("card.color", locale), locale)
        self.save = save
        self.color = ColorPicker(required=True, default=config["card_color"])
        self.add_item(ui.Label(text=_tc("card.color", locale)[:45],
                               description=_tc("card.color_hint", locale)[:100],
                               component=self.color))

    async def on_submit(self, interaction: discord.Interaction):
        value = self.color.value
        await self.save(interaction, "card", lambda c: c.update(
            card_color=value.value if value is not None else None))


class ImageModal(NumbersModal):
    """Asks for one picture; :meth:`store` gets it cropped to the card's shape."""

    def __init__(self, title: str, locale: str):
        super().__init__(title, locale)
        self.upload = ui.FileUpload(min_values=1, max_values=1, required=True)
        self.add_item(ui.Label(text=title[:45], description=_tc(
            "card.image_hint", locale, width=WIDTH, height=HEIGHT)[:100], component=self.upload))

    async def store(self, interaction: discord.Interaction, image: bytes) -> None:
        raise NotImplementedError

    async def on_submit(self, interaction: discord.Interaction):
        from core.tools.media_errors import MediaError
        await ack(interaction)
        attachment = self.upload.values[0]
        try:
            if attachment.size > MAX_IMAGE_BYTES:
                raise MediaError("too_big")
            image = await asyncio.to_thread(_cropped, await attachment.read())
        except MediaError as exc:
            key = "card.image_too_big" if exc.code.startswith("too_") else "card.image_unreadable"
            await say(interaction, f"{ERROR} " + _tc(
                key, self.locale, max=MAX_IMAGE_BYTES // 1024 // 1024))
            return
        await self.store(interaction, image)


def _cropped(raw: bytes) -> bytes:
    from core.tools.image_ops import load_frames
    return prepare_background(load_frames(raw)[0][0])


class CardImageModal(ImageModal):
    """The server's picture, behind its level and balance cards."""

    def __init__(self, locale: str, config: Dict[str, Any], save):
        super().__init__(_tc("card.image", locale), locale)
        self.save = save

    async def store(self, interaction: discord.Interaction, image: bytes) -> None:
        await interaction.client.db.levels.set_card_image(interaction.guild_id, image)
        await self.save(interaction, "card", lambda c: c.update(card_background="image"))
