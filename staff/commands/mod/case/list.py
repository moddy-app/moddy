"""`mod.case.list` — list moderation cases for a user or guild."""

import discord
from discord import ui

from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType, cards
from staff.commands.mod.case._shared import _action_label, _status_label, _ts, resolve_subject
from utils import emojis
from utils.case_appeals import list_tag
from utils.cases_views import scope_name
from utils.components_v2 import one_line
from utils.i18n import t
from utils.moderation_cases import CaseType, SanctionAction, get_action_emoji
from utils.sanction_icons import case_status_icon

#: Cases shown: a message holds 4,000 characters.
PAGE = 10


@staff_command
class CaseListCommand(StaffCommand):
    command_type = CommandType.MODERATOR
    group = "case"
    group_description = "Moderation case management"
    name = "list"
    permission = "case_list"
    description = "List moderation cases for a user or guild."
    options = [
        SlashOption("user", "user", "Target user.", required=False),
        SlashOption("guild_id", "string", "Target guild id (instead of a user).", required=False),
    ]

    async def execute(self, ctx):
        subject_type, subject_id, subject_name, error = await resolve_subject(ctx)
        if error:
            await ctx.send(view=error)
            return

        rows = await ctx.bot.db.search_cases(
            subject_type=subject_type.value, subject_id=subject_id, limit=PAGE)
        total = await ctx.bot.db.count_cases(subject_type=subject_type.value, subject_id=subject_id)
        if not rows:
            await ctx.send(view=design.info(
                t("staff.mod.case.list_empty_title", locale=ctx.locale),
                t("staff.mod.case.list_empty", locale=ctx.locale, name=f"**{subject_name}**"),
            ))
            return
        await ctx.send(view=build_list_panel(ctx, rows, total, subject_name))


def build_list_panel(ctx, rows, total: int, subject_name: str):
    """One block per case: the sanction and where, why, then the reference to open it with."""
    locale = ctx.locale
    view = design.BaseView()
    container = design.make_container("info")
    view.add_item(container)
    container.add_item(ui.TextDisplay(design.title_line(
        emojis.FOLDERS, t("staff.mod.case.list_title", locale=locale, name=subject_name))))
    for row in rows:
        case_type = CaseType(row["type"])
        actions = [SanctionAction(a) for a in row.get("actions") or []]
        name = ", ".join(_action_label(a, locale, case_type) for a in actions) \
            or t("commands.cases.browser.no_sanction", locale=locale)
        where = discord.utils.escape_markdown(
            scope_name(ctx.bot, row["scope_type"], row.get("scope_id"), locale))
        container.add_item(ui.TextDisplay("\n".join(filter(None, (
            f"{get_action_emoji(actions[0]) if actions else emojis.FOLDER} **{name}** • {where}",
            one_line(row.get("reason")),
            f"-# {case_status_icon(row['status'])} {_status_label(row['status'], locale)} • "
            f"{_ts(row['created_at'])} • `{row['reference']}`{list_tag(row.get('appeal_status'), locale)}",
        )))))
    hint = t("staff.mod.case.list_more", locale=locale)
    if total > len(rows):
        hint = f"{t('staff.mod.case.list_count', locale=locale, shown=len(rows), total=total)}\n-# {hint}"
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    container.add_item(ui.TextDisplay(f"-# {hint}"))
    view.add_item(cards.pick_row(ctx, t("staff.hub.pick.case", locale=locale), (
        ("case", row["reference"], row["reference"],
         t("staff.mod.case.type_value." + row["type"], locale=locale),
         case_status_icon(row["status"]))
        for row in rows)))
    return view
