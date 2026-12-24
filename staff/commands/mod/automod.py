"""`/staff automod` — the automod's labeling queue and learned data.

The card shows the queue size and throughput, the Google Vision monthly budget
(SafeSearch + /ocr) and the size of every learned set (image hashes, embedding
references, blocklist terms). Its buttons purge one wrongly learned entry by id
(:class:`AutomodForgetCommand`).

See docs/features/AUTOMOD.md §9.
"""

import discord
from discord import ui

from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType
from staff.framework import cards
from cogs.error_handler import BaseView
from utils import emojis
from utils.i18n import t

#: What can be forgotten -> its name in the locales.
LEARNED = {"hash": "hashes", "reference": "references", "term": "terms"}


@staff_command
class AutomodLearningCommand(StaffCommand):
    command_type = CommandType.STAFF
    name = "automod"
    permission = "automod_label"
    description = "Automod: labeling queue, quotas, what it learned."

    async def execute(self, ctx):
        if getattr(ctx.bot, "db", None) is None:
            await ctx.send(view=design.error(t("staff.automod.unavailable", locale=ctx.locale)))
            return
        await ctx.send(view=cards.attach(ctx, await _status_panel(ctx), "automod"))


@staff_command
class AutomodForgetCommand(StaffCommand):
    """Purge one learned entry, by the id shown in the database."""

    command_type = CommandType.MODERATOR
    name = "automod_forget"
    permission = "automod_label"
    description = "Purge one wrongly learned entry."
    options = [
        SlashOption("kind", "string", "What it is.", required=True, choices=list(LEARNED)),
        SlashOption("id", "integer", "Entry id.", required=True),
    ]

    async def execute(self, ctx):
        kind, entry_id = ctx.opt("kind"), int(ctx.opt("id"))
        db = getattr(ctx.bot, "db", None)
        if db is None:
            await ctx.send(view=design.error(t("staff.automod.unavailable", locale=ctx.locale)))
            return
        labels = getattr(ctx.bot, "automod_labels", None)
        if kind == "hash":
            images = getattr(ctx.bot, "automod_images", None)
            done = bool(images and await images.remove_hash(entry_id))
        elif kind == "reference":
            done = await db.delete_learned_reference(entry_id)
            if done and labels is not None:
                await labels.load_learned()
        else:
            done = await db.delete_learned_term(entry_id)
            if done and labels is not None:
                await labels.reload_terms()
        name = t(f"staff.automod.{LEARNED[kind]}", locale=ctx.locale)
        if done:
            await ctx.send(view=design.success(
                t("staff.automod.deleted", locale=ctx.locale, action=name, id=entry_id)))
        else:
            await ctx.send(view=design.error(
                t("staff.automod.not_found", locale=ctx.locale, id=entry_id)))


async def _status_panel(ctx) -> BaseView:
    db = ctx.bot.db
    loc = ctx.locale
    queue = await db.label_queue_stats()
    hashes = await db.count_image_hashes()
    refs = await db.count_learned_references()
    terms = len(await db.list_learned_terms())
    svc = getattr(ctx.bot, "automod_images", None)
    budget = await svc.budget_snapshot() if svc else {}

    allow = t("staff.automod.allowed", locale=loc)
    view = BaseView()
    container = design.make_container("info")
    container.add_item(ui.TextDisplay(design.title_line(
        emojis.SHIELD, t("staff.automod.title", locale=loc))))
    container.add_item(ui.TextDisplay(
        f"**{t('staff.automod.queue', locale=loc)}**\n"
        f"- {t('staff.automod.pending', locale=loc)} `{queue['pending']}`\n"
        f"- {t('staff.automod.created_24h', locale=loc)} `{queue['created_24h']}`\n"
        f"- {t('staff.automod.labeled_24h', locale=loc)} `{queue['labeled_24h']}`"
        f" · {t('staff.automod.revoked_24h', locale=loc)} `{queue['revoked_24h']}`"))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    ss = budget.get("safe_search", {})
    ssp = budget.get("safe_search_profile", {})
    ocr = budget.get("document_text", {})
    container.add_item(ui.TextDisplay(
        f"**{t('staff.automod.budget', locale=loc)}**\n"
        f"- SafeSearch `{ss.get('used', 0)}` / `{ss.get('limit', 0)}`\n"
        f"- {t('staff.automod.safe_search_profiles', locale=loc)} `{ssp.get('used', 0)}` / `{ssp.get('limit', 0)}`\n"
        f"- /ocr `{ocr.get('used', 0)}` / `{ocr.get('limit', 0)}`"))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    container.add_item(ui.TextDisplay(
        f"**{t('staff.automod.learned', locale=loc)}**\n"
        f"- {t('staff.automod.hashes', locale=loc)} "
        f"{t('staff.automod.scam', locale=loc)} `{hashes.get('scam_block', 0)}` / {allow} `{hashes.get('scam_allow', 0)}` · "
        f"nsfw `{hashes.get('nsfw_block', 0)}` / {allow} `{hashes.get('nsfw_allow', 0)}`\n"
        f"- {t('staff.automod.references', locale=loc)} `{refs}`\n"
        f"- {t('staff.automod.terms', locale=loc)} `{terms}`"))
    view.add_item(container)
    return view
