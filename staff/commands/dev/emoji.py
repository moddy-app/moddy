"""`/dev emoji` — look at an application emoji everywhere Discord draws one, or
replace its image.

With an ``image``, the emoji is replaced: Discord has no "change the picture",
so it is deleted and created again under the same name, with a new id. The
``<old> -> <new>`` line goes to the emoji tracking channel so the code can be
updated in bulk afterwards. Slash only (it needs a file field).
"""

import re

import discord
from discord import ui

from cogs.error_handler import BaseView
from config import COLORS
from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType
from utils.i18n import t

_LOG_CHANNEL_ID = 1519754560208375838
_EMOJI_RE = re.compile(r"<a?:(\w+):(\d+)>")


def _parse_input(raw: str):
    """``(name or None, id or None)`` from a name, an id, or ``<:name:id>``."""
    raw = raw.strip()
    m = _EMOJI_RE.match(raw)
    if m:
        return m.group(1), int(m.group(2))
    if raw.isdigit():
        return None, int(raw)
    return raw, None


async def _find(bot, name, emoji_id):
    for e in await bot.fetch_application_emojis():
        if emoji_id and e.id == emoji_id:
            return e
        if name and e.name.lower() == name.lower():
            return e
    return None


class EmojiPreviewView(BaseView):
    """Non-persistent preview view. Temporary by design."""

    def __init__(self, partial_emoji: discord.PartialEmoji, emoji_str: str,
                 locale: str = "en-US"):
        super().__init__()  # timeout=None
        self.locale = locale

        container = ui.Container(accent_colour=COLORS["developer"])

        # ── Header ──────────────────────────────────────────────────────────
        container.add_item(ui.TextDisplay(
            f"**{t('staff.dev.emoji.preview.title', locale=locale)}** — `{emoji_str}`"
        ))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.large))

        # ── Text contexts ────────────────────────────────────────────────────
        container.add_item(ui.TextDisplay(
            f"**{t('staff.dev.emoji.preview.text', locale=locale)}**\n"
            f"{emoji_str} {t('staff.dev.emoji.preview.inline', locale=locale)}\n"
            f"### {emoji_str} {t('staff.dev.emoji.preview.heading', locale=locale)}\n"
            f"**{t('staff.dev.emoji.preview.bold', locale=locale)}** {emoji_str}\n"
            f"-# {emoji_str} {t('staff.dev.emoji.preview.small', locale=locale)}"
        ))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.large))

        # ── Dropdown ─────────────────────────────────────────────────────────
        container.add_item(ui.TextDisplay(f"**{t('staff.dev.emoji.preview.select', locale=locale)}**"))
        select_row = ui.ActionRow()
        select = ui.Select(
            placeholder=t("staff.dev.emoji.preview.placeholder", locale=locale),
            options=[
                discord.SelectOption(
                    label=t("staff.dev.emoji.preview.option", locale=locale, number=i),
                    value=str(i),
                    emoji=partial_emoji,
                )
                for i in range(1, 4)
            ],
        )
        select.callback = self._noop
        select_row.add_item(select)
        container.add_item(select_row)
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.large))

        # ── Buttons ──────────────────────────────────────────────────────────
        container.add_item(ui.TextDisplay(f"**{t('staff.dev.emoji.preview.buttons', locale=locale)}**"))
        btn_row = ui.ActionRow()
        for label, style in (
            ("primary", discord.ButtonStyle.primary),
            ("secondary", discord.ButtonStyle.secondary),
            ("success", discord.ButtonStyle.success),
            ("danger", discord.ButtonStyle.danger),
        ):
            btn = ui.Button(label=t(f"staff.dev.emoji.preview.styles.{label}", locale=locale), style=style, emoji=partial_emoji)
            btn.callback = self._noop
            btn_row.add_item(btn)
        container.add_item(btn_row)

        # Link button (5th style)
        link_row = ui.ActionRow()
        link_btn = ui.Button(
            label=t("staff.dev.emoji.preview.link", locale=locale),
            style=discord.ButtonStyle.link,
            emoji=partial_emoji,
            url="https://moddy.app",
        )
        link_row.add_item(link_btn)
        container.add_item(link_row)

        self.add_item(container)

    async def _noop(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            t("staff.dev.emoji.preview.noop", locale=self.locale), ephemeral=True
        )


@staff_command
class EmojiCommand(StaffCommand):
    command_type = CommandType.DEV
    name = "emoji"
    description = "Preview an emoji of the app, or replace its image."
    options = [
        SlashOption("emoji", "string", "Name, ID, or full syntax (<:name:id>).", required=True),
        SlashOption("image", "attachment", "Give an image to replace the emoji (PNG or GIF)."),
    ]

    async def execute(self, ctx):
        locale = ctx.locale
        if not ctx.is_slash:
            await ctx.send(view=design.invalid_usage(locale, "/dev emoji"))
            return
        await ctx.defer()
        raw = ctx.opt("emoji", "").strip()
        name, emoji_id = _parse_input(raw)
        image = ctx.opt("image")

        if image is None and name and emoji_id:
            # Full syntax: may be any emoji, nothing to look up.
            partial = discord.PartialEmoji(name=name, id=emoji_id)
            await ctx.send(view=EmojiPreviewView(partial, str(partial), locale))
            return
        found = await _find(ctx.bot, name, emoji_id)
        if found is None:
            await ctx.send(view=design.error(
                t("staff.dev.emoji.not_found_title", locale=locale),
                t("staff.dev.emoji.not_found", locale=locale, emoji=f"`{raw}`")))
            return
        if image is None:
            partial = discord.PartialEmoji(name=found.name, id=found.id, animated=found.animated)
            await ctx.send(view=EmojiPreviewView(partial, str(partial), locale))
            return
        await self._replace(ctx, found, image)

    async def _replace(self, ctx, old, attachment):
        locale = ctx.locale
        data = await attachment.read()
        await old.delete()
        try:
            new = await ctx.bot.create_application_emoji(name=old.name, image=data)
        except (discord.HTTPException, ValueError) as exc:
            # The old one is gone: say it plainly, with what is needed to put it back.
            await ctx.send(view=design.error(
                t("staff.dev.emoji.lost_title", locale=locale),
                t("staff.dev.emoji.lost", locale=locale, emoji=f"`{old.name}: {old.id}`")
                + f"\n```{str(exc)[:300]}```"))
            return

        line = f"{old.name}: {old.id} -> {new.id}"
        channel = ctx.bot.get_channel(_LOG_CHANNEL_ID)
        if channel:
            try:
                await channel.send(f"`{line}`")
            except discord.HTTPException:
                pass  # the answer below carries the same line
        await ctx.send(view=design.success(
            t("staff.dev.emoji.replaced_title", locale=locale), f"{new} `{line}`"))
