"""Shades team report card (P2-16, PLAN §8.7 b): the card posted in the team's
``shades_reports`` channel and its persistent buttons.

``moddy:shades:report:<id>:<action>`` (``DynamicItem``): ``ctx`` (see the
stored context), ``unblock`` / ``extend`` (lift / extend the member's block),
``cut`` / ``reenable`` (Shades off / back on for that server: the watcher's
breaker), ``case`` (how to open a case / global sanction), ``fp`` (false
positive: feeds the evaluation counters). Every click re-checks the
``shades_manage`` staff node and re-reads the report from Redis; the card
itself holds nothing but the id.
"""

from __future__ import annotations

import json
import logging
import re

import discord
from discord import ui

from cogs.error_handler import BaseView
from utils.components_v2 import create_error_message
from utils.emojis import BLACKLIST, DONE
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.shades.report_views")

STAFF_NODE = "shades_manage"
ACTIONS = ("ctx", "unblock", "extend", "cut", "reenable", "case", "fp")
#: Actions that need a member on the report.
MEMBER_ACTIONS = ("unblock", "extend")
EXTEND_S = 86400
_STYLE = {"cut": discord.ButtonStyle.danger, "reenable": discord.ButtonStyle.success}


def _guarded(callback):
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as exc:  # noqa: BLE001
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, exc, self.__class__.__name__)
    return wrapper


def build_card(report: dict, *, title: str, mention_role: int = 0,
               locale: str = "en-US") -> BaseView:
    """Same lines as a ``shades_alerts`` card, plus the buttons."""
    from shades import reports

    view = BaseView()
    container = ui.Container(accent_colour=discord.Colour(
        0xED4245 if report.get("severity") != "info" else 0xFEE75C))
    if mention_role:
        container.add_item(ui.TextDisplay(f"<@&{int(mention_role)}>"))
    container.add_item(ui.TextDisplay(f"### {BLACKLIST} {title}"))
    container.add_item(ui.TextDisplay("\n".join(reports.lines(report))))
    view.add_item(container)
    wanted = [a for a in ACTIONS if a not in MEMBER_ACTIONS or report.get("user_id")]
    for start in range(0, len(wanted), 4):
        row = ui.ActionRow()
        for action in wanted[start:start + 4]:
            row.add_item(ReportButton(report["id"], action, locale=locale))
        view.add_item(row)
    return view


class ReportButton(ui.DynamicItem[ui.Button],
                   template=r"moddy:shades:report:(?P<id>[0-9a-f]{6,32}):(?P<action>[a-z]+)"):
    def __init__(self, report_id: str, action: str, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=t(f"shades.report.buttons.{action}", locale=locale)[:80],
            style=_STYLE.get(action, discord.ButtonStyle.secondary),
            custom_id=f"moddy:shades:report:{report_id}:{action}"))
        self.report_id, self.action = report_id, action

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["id"], match["action"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        await interaction.response.defer(ephemeral=True, thinking=False)
        from utils.staff_permissions import has_staff_node

        if self.action not in ACTIONS:
            return await _error(interaction, "unknown", locale)
        if not await has_staff_node(interaction.client, interaction.user.id, STAFF_NODE):
            return await _error(interaction, "no_permission", locale)
        from shades import reports

        redis = getattr(interaction.client, "redis", None)
        report = await reports.load(redis, self.report_id)
        if report is None:
            return await _error(interaction, "unknown", locale)
        handler = getattr(self, f"_do_{self.action}")
        text = await handler(interaction, report, redis, locale)
        logger.info("Shades report %s: %s by %s", self.report_id, self.action,
                    interaction.user.id)
        if text:
            await _say(interaction, text)

    async def _do_ctx(self, interaction, report, redis, locale):
        signals = json.dumps(report.get("signals") or {}, ensure_ascii=False)[:900]
        body = t("shades.report.context", locale=locale, signals=f"`{signals}`",
                 excerpt=f"`{report.get('excerpt') or '-'}`")
        return f"### {t('shades.report.context_title', locale=locale)}\n{body}"

    async def _do_unblock(self, interaction, report, redis, locale):
        from shades import blocks

        result = await blocks.unblock(interaction.client, user_id=int(report["user_id"]),
                                      guild_id=int(report["guild_id"]),
                                      lifted_by=interaction.user.id, as_team=True)
        key = "unblocked" if getattr(result, "ok", False) else "nothing_to_lift"
        return _done(t(f"shades.report.done.{key}", locale=locale))

    async def _do_extend(self, interaction, report, redis, locale):
        from shades import blocks

        result = await blocks.block(interaction.client, user_id=int(report["user_id"]),
                                    guild_id=int(report["guild_id"]), source="team",
                                    reason=f"team report {report['id']}",
                                    author_id=interaction.user.id, duration_s=EXTEND_S)
        if not getattr(result, "ok", False):
            return await _error(interaction, "failed", locale)
        return _done(t("shades.report.done.extended", locale=locale))

    async def _do_cut(self, interaction, report, redis, locale):
        from shades import watch

        if not await watch.cut(interaction.client, int(report["guild_id"]),
                               by=interaction.user.id):
            return await _error(interaction, "failed", locale)
        return _done(t("shades.report.done.cut", locale=locale))

    async def _do_reenable(self, interaction, report, redis, locale):
        from shades import watch

        removed = await watch.reset(interaction.client, int(report["guild_id"]))
        key = "reenabled" if removed else "not_cut"
        return _done(t(f"shades.report.done.{key}", locale=locale))

    async def _do_case(self, interaction, report, redis, locale):
        return t("shades.report.case", locale=locale,
                 user=f"`{report.get('user_id') or '-'}`", guild=f"`{report['guild_id']}`")

    async def _do_fp(self, interaction, report, redis, locale):
        from shades import guardrails

        if report.get("status") != "false_positive":
            report["status"] = "false_positive"
            from shades import reports

            await reports.update(redis, report)
            await guardrails.mark_false_positive(
                redis, str((report.get("signals") or {}).get("kind") or report["category"]))
            try:
                await redis.lpush("shades:guard:fp", json.dumps(
                    {"id": report["id"], "category": report["category"],
                     "signals": report.get("signals") or {}}))
                await redis.ltrim("shades:guard:fp", 0, 499)
            except Exception:  # noqa: BLE001
                pass
        return _done(t("shades.report.done.false_positive", locale=locale))


def _done(text: str) -> str:
    return f"{DONE} {text}"


async def _say(interaction: discord.Interaction, text: str) -> None:
    view = BaseView()
    container = ui.Container()
    container.add_item(ui.TextDisplay(text))
    view.add_item(container)
    await interaction.followup.send(view=view, ephemeral=True)


async def _error(interaction: discord.Interaction, key: str, locale: str) -> None:
    await interaction.followup.send(view=create_error_message(
        t("shades.report.errors.title", locale=locale),
        t(f"shades.report.errors.{key}", locale=locale)), ephemeral=True)


class ShadesReportPersistence(BaseView):
    """Marker view: registers the report card's dynamic items at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(ReportButton)
