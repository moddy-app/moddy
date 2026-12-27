"""Staff team — command screens (/rank, /derank, /absence, /staff) and channel cards.

Every button and menu is a ``DynamicItem``: the custom_id says what is being
looked at, rights are re-checked on every click, so any screen or card keeps
working after a restart.

See docs/features/STAFF_TEAM.md.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Sequence

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from config import COLORS
from core.staff import rules
from utils.emojis import (DONE, EVENT_BUSY, GROUPS, HISTORY, MILITARY_TECH, PENDING,
                          UNDONE, WARNING)
from utils.i18n import i18n, t
from utils.members import get_or_fetch_member

logger = logging.getLogger("moddy.staff_views")

_P = "modules.staff"
_CID = "moddy:staff"
_UUID = r"[0-9a-f\-]{36}"
BUDGET = 3500

PROMOTE_MODE, DEMOTE_MODE = "u", "d"


def _t(key: str, locale: str, **values) -> str:
    return t(f"{_P}.{key}", locale=locale, **values)


def _guarded(callback):
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


def _service(bot):
    from services.staff_service import get_service
    return get_service(bot)


def _locale(interaction) -> str:
    return i18n.get_user_locale(interaction)


def _quote(text: str) -> str:
    text = discord.utils.escape_mentions(text.strip())
    return "\n".join(f"> {line}" for line in text.split("\n"))


def _day(value, *, end: bool = False) -> str:
    # ends_at is midnight after the last day: show the last day itself.
    return f"<t:{int(value.timestamp()) - (1 if end else 0)}:D>"


def _card(title: str, *blocks: str, colour: int = COLORS["primary"], icon: str = GROUPS,
          rows: Sequence[ui.ActionRow] = ()) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(colour))
    container.add_item(ui.TextDisplay(f"### {icon} {title}" if icon else f"### {title}"))
    for block in blocks:
        if block:
            container.add_item(ui.TextDisplay(block))
    for row in rows:
        container.add_item(row)
    view.add_item(container)
    return view


def error_card(code: str, locale: str) -> ui.LayoutView:
    from utils.errors import build_error_card

    return build_error_card(_t("error_title", locale), _t(f"errors.{code}", locale),
                            severity="warning")


def result_card(result, locale: str) -> ui.LayoutView:
    """The private answer of an action: done, or why not."""
    from actions.adapters.slash import result_view

    if result.status == "ok" and result.human_key:
        return _card(t(result.human_key, locale=locale), icon=DONE, colour=COLORS["success"])
    return result_view(result, locale)


# --------------------------------------------------------------------------- #
# Public cards
# --------------------------------------------------------------------------- #

def _change_line(event: Dict[str, Any]) -> str:
    """``@old → @new`` with what exists of the two."""
    names = [discord.utils.escape_mentions(n) for n in
             (event.get("from_name"), event.get("to_name")) if n]
    line = " → ".join(f"**{n}**" for n in names)
    if event.get("pole_name"):
        line += f"  ·  {discord.utils.escape_markdown(event['pole_name'])}"
    return line


def announcement_card(event: Dict[str, Any], locale: str) -> ui.LayoutView:
    return _card(_t(f"announce.{event['kind']}", locale),
                 f"<@{event['user_id']}>\n{_change_line(event)}", colour=COLORS["success"])


def log_card(event: Dict[str, Any], locale: str) -> ui.LayoutView:
    lines = [f"**{_t('fields.member', locale)}** <@{event['user_id']}>"]
    change = _change_line(event)
    if change:
        lines.append(f"**{_t('fields.post', locale)}** {change}")
    if event.get("actor_id"):
        lines.append(f"**{_t('fields.by', locale)}** <@{event['actor_id']}>")
    reason = event.get("reason")
    if reason:
        lines.append(f"**{_t('fields.reason', locale)}**\n{_quote(reason)}")
    return _card(_t(f"log.{event['kind']}", locale), "\n".join(lines), icon=HISTORY,
                 colour=COLORS["neutral"])


_ABSENCE_STYLE = {
    "pending": (COLORS["primary"], PENDING), "approved": (COLORS["success"], DONE),
    "refused": (COLORS["error"], UNDONE), "cancelled": (COLORS["neutral"], UNDONE),
    "ended": (COLORS["neutral"], DONE),
}


def absence_card(row: Dict[str, Any], locale: str,
                 manager_role_ids: Sequence[int] = ()) -> ui.LayoutView:
    """The request in the absence channel, redrawn at each step."""
    status = row["status"]
    colour, icon = _ABSENCE_STYLE[status]
    lines = [f"<@{row['user_id']}>",
             _t("absence.period", locale, start=_day(row["starts_at"]),
                end=_day(row["ends_at"], end=True))]
    if row.get("reason"):
        lines.append(_quote(row["reason"]))
    state = f"{icon} **{_t(f'absence.status.{status}', locale)}**"
    if row.get("decided_by") and status in ("approved", "refused"):
        state += f"  ·  <@{row['decided_by']}>"
    if row.get("decision_reason"):
        state += f"\n{_quote(row['decision_reason'])}"
    rows = []
    if status == "pending":
        rows.append(ui.ActionRow(AbsenceDecision("yes", str(row["id"]), locale=locale),
                                 AbsenceDecision("no", str(row["id"]), locale=locale)))
    pings = " ".join(f"<@&{r}>" for r in manager_role_ids)
    return _card(_t("absence.card_title", locale), "\n".join(lines), state,
                 f"-# {pings}" if pings else "", colour=colour, icon=EVENT_BUSY, rows=rows)


class AbsenceDecision(ui.DynamicItem[ui.Button],
                      template=rf"{_CID}:abs:(?P<verdict>yes|no):(?P<aid>{_UUID})"):
    def __init__(self, verdict: str, absence_id: str, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=_t(f"absence.{'accept' if verdict == 'yes' else 'refuse'}", locale),
            emoji=discord.PartialEmoji.from_str(DONE if verdict == "yes" else UNDONE),
            style=(discord.ButtonStyle.success if verdict == "yes"
                   else discord.ButtonStyle.danger),
            custom_id=f"{_CID}:abs:{verdict}:{absence_id}"))
        self.verdict, self.absence_id = verdict, absence_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["verdict"], match["aid"], locale=_locale(interaction))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if self.verdict == "no":
            await interaction.response.send_modal(
                RefuseAbsenceModal(self.absence_id, _locale(interaction)))
            return
        await _decide(interaction, self.absence_id, True, None)


async def _decide(interaction, absence_id: str, accept: bool, reason: Optional[str]) -> None:
    from actions.adapters.slash import run_interaction

    await interaction.response.defer(ephemeral=True, thinking=True)
    result = await run_interaction(interaction, "staff.absence_decide",
                                   absence_id=absence_id, accept=accept, reason=reason)
    await interaction.followup.send(view=result_card(result, _locale(interaction)),
                                    ephemeral=True)


class RefuseAbsenceModal(BaseModal):
    def __init__(self, absence_id: str, locale: str):
        super().__init__(title=_t("absence.refuse_title", locale)[:45], timeout=None)
        self.absence_id = absence_id
        self.reason = ui.TextInput(style=discord.TextStyle.paragraph, required=False,
                                   max_length=rules.MAX_REASON)
        self.add_item(ui.Label(text=_t("fields.reason", locale)[:45],
                               description=_t("absence.refuse_hint", locale)[:100],
                               component=self.reason))

    async def on_submit(self, interaction: discord.Interaction):
        await _decide(interaction, self.absence_id, False, self.reason.value.strip() or None)


# --------------------------------------------------------------------------- #
# /rank and /derank
# --------------------------------------------------------------------------- #

def rank_choices(service, guild, config, actor, target, mode: str) -> List[Dict[str, Any]]:
    """What ``actor`` may do to ``target``: ``{key, ladder, post, grades}``."""
    role_ids = [r.id for r in target.roles]
    posts = {p.ladder["id"]: p for p in rules.posts_of(config, role_ids)}
    choices = []
    for ladder in config["ladders"]:
        post = posts.get(ladder["id"])

        def allowed(grade, kind):
            return service.check_change(guild, config, actor, target, kind,
                                        ladder_id=ladder["id"], grade_id=grade["id"]).code is None

        if post is None:
            if mode == PROMOTE_MODE:
                grades = [g for g in ladder["grades"] if allowed(g, rules.ADD_POST)]
                if grades:
                    choices.append({"key": f"a.{ladder['id']}", "ladder": ladder,
                                    "post": None, "grades": grades})
        elif mode == PROMOTE_MODE:
            grades = [g for g in ladder["grades"][:post.index] if allowed(g, rules.PROMOTE)]
            if grades:
                choices.insert(0, {"key": f"p.{ladder['id']}", "ladder": ladder,
                                   "post": post, "grades": grades})
        else:
            grades = [g for g in ladder["grades"][post.index + 1:] if allowed(g, rules.DEMOTE)]
            removable = service.check_change(guild, config, actor, target, rules.REMOVE_POST,
                                             ladder_id=ladder["id"], grade_id=None).code is None
            if grades or removable:
                choices.append({"key": f"p.{ladder['id']}", "ladder": ladder, "post": post,
                                "grades": grades, "removable": removable})
    if mode == DEMOTE_MODE and posts and service.check_change(
            guild, config, actor, target, rules.DISMISS,
            ladder_id=None, grade_id=None).code is None:
        choices.append({"key": "x", "ladder": None, "post": None, "grades": []})
    return choices


def default_grade(choice: Dict[str, Any], mode: str) -> str:
    """The neighbour: one up, one down; the lowest grade for a new post."""
    if choice["key"] == "x":
        return "-"
    if choice["post"] is None:
        return choice["grades"][-1]["id"]
    if mode == PROMOTE_MODE:
        return choice["grades"][-1]["id"]
    return choice["grades"][0]["id"] if choice["grades"] else "remove"


def _refusal(service, guild, config, actor, target, mode: str) -> str:
    """Why there is nothing to do, as precisely as possible."""
    kind = rules.DISMISS if mode == DEMOTE_MODE else rules.ADD_POST
    ladder = config["ladders"][0]["id"] if config["ladders"] else None
    code = service.check_change(guild, config, actor, target, kind,
                                ladder_id=None if kind == rules.DISMISS else ladder,
                                grade_id=None).code
    if code in ("self", "target_owner", "target_bot", "not_in_team", "missing_manage_roles"):
        return code
    posts = rules.posts_of(config, [r.id for r in target.roles])
    if mode == PROMOTE_MODE and len(posts) == len(config["ladders"]) and all(
            p.index == 0 for p in posts):
        return "no_higher"
    return "not_manager"


def _role_name(guild, grade) -> str:
    role = guild.get_role(grade["role_id"])
    return role.name if role else str(grade["role_id"])


def rank_screen(service, guild, config, actor, target, mode: str, locale: str,
                key: Optional[str] = None, grade_id: Optional[str] = None) -> ui.LayoutView:
    paused_or_off = not config["ladders"] or not config["ranks"]["enabled"]
    if paused_or_off:
        return error_card("inactive", locale)
    choices = rank_choices(service, guild, config, actor, target, mode)
    if not choices:
        return error_card(_refusal(service, guild, config, actor, target, mode), locale)
    choice = next((c for c in choices if c["key"] == key), None)
    if choice is None and len(choices) == 1:
        choice = choices[0]

    posts = rules.posts_of(config, [r.id for r in target.roles])
    held = "  ".join(f"<@&{p.grade['role_id']}>" for p in posts) or _t("rank.no_post", locale)
    blocks = [f"{target.mention}\n-# {_t('rank.current', locale)} {held}"]
    rows: List[ui.ActionRow] = []

    def pole_name(ladder):
        pole = rules.pole_by_id(config, ladder["pole_id"])
        return pole["name"] if pole else None

    def label(c):
        if c["key"] == "x":
            return _t("rank.dismiss", locale), None
        if c["post"] is None:
            return (_t("rank.add", locale, role=_role_name(guild, c["ladder"]["grades"][-1])),
                    pole_name(c["ladder"]))
        return _role_name(guild, c["post"].grade), pole_name(c["ladder"])

    if len(choices) > 1:
        options = []
        for c in choices[:25]:
            text, hint = label(c)
            options.append(discord.SelectOption(
                label=text[:100], value=c["key"], description=hint and hint[:100],
                default=choice is not None and c["key"] == choice["key"]))
        rows.append(ui.ActionRow(RankSelect("post", mode, target.id, "-", options=options,
                                            placeholder=_t("rank.pick_post", locale))))

    if choice is not None:
        if grade_id in (None, "-") or not (
                grade_id == "remove" and choice.get("removable")
                or any(g["id"] == grade_id for g in choice["grades"])):
            grade_id = default_grade(choice, mode)
        options = [discord.SelectOption(label=_role_name(guild, g)[:100], value=g["id"],
                                        default=g["id"] == grade_id)
                   for g in choice["grades"][-24:]]
        if choice.get("removable"):
            options.append(discord.SelectOption(
                label=_t("rank.remove_post", locale), value="remove",
                default=grade_id == "remove"))
        if options:
            rows.append(ui.ActionRow(RankSelect(
                "grade", mode, target.id, choice["key"], options=options,
                placeholder=_t("rank.pick_grade", locale))))

        nothing = _t("rank.no_post", locale)
        if choice["key"] == "x":
            kind = rules.DISMISS
            before, after = held, _t("rank.out_of_team", locale)
        elif grade_id == "remove":
            kind = rules.REMOVE_POST
            before, after = f"<@&{choice['post'].grade['role_id']}>", nothing
        else:
            new = next(g for g in choice["grades"] if g["id"] == grade_id)
            kind = (rules.ADD_POST if choice["post"] is None
                    else rules.PROMOTE if mode == PROMOTE_MODE else rules.DEMOTE)
            before = (f"<@&{choice['post'].grade['role_id']}>" if choice["post"] else nothing)
            after = f"<@&{new['role_id']}>"
        blocks_after = f"**{before}**  →  **{after}**"
        rows.append(ui.ActionRow(RankConfirm(
            target.id, kind, choice["ladder"]["id"] if choice["ladder"] else "-",
            grade_id if grade_id not in ("remove", "-") else "-", locale=locale)))
    else:
        blocks_after = ""

    view = _card(_t(f"rank.title_{mode}", locale), *blocks,
                 icon=MILITARY_TECH,
                 colour=COLORS["primary" if mode == PROMOTE_MODE else "warning"],
                 rows=rows[:-1] if choice is not None else rows)
    if choice is not None:
        container = view.children[0]
        container.add_item(ui.Separator())
        container.add_item(ui.TextDisplay(blocks_after))
        container.add_item(rows[-1])
    return view


async def _rank_context(interaction, user_id: int):
    service = _service(interaction.client)
    config, paused = await service.config(interaction.guild_id)
    target = await get_or_fetch_member(interaction.guild, user_id)
    return service, config, paused, target


async def rank_view(interaction, user_id: int, mode: str, key: Optional[str] = None,
                    grade_id: Optional[str] = None) -> ui.LayoutView:
    locale = _locale(interaction)
    service, config, paused, target = await _rank_context(interaction, user_id)
    if paused:
        return error_card("inactive", locale)
    if target is None:
        return error_card("not_member", locale)
    return rank_screen(service, interaction.guild, config, interaction.user, target, mode,
                       locale, key, grade_id)


class RankSelect(ui.DynamicItem[ui.Select],
                 template=rf"{_CID}:rk:(?P<part>post|grade):(?P<mode>[ud]):(?P<uid>\d+):"
                          r"(?P<key>[a-z0-9_.\-]+)"):
    def __init__(self, part: str, mode: str, user_id: int, key: str, *, options=None,
                 placeholder: str = "", item: Optional[ui.Select] = None):
        super().__init__(item or ui.Select(
            custom_id=f"{_CID}:rk:{part}:{mode}:{user_id}:{key}",
            placeholder=placeholder[:150] or None,
            options=options or [discord.SelectOption(label="—", value="-")]))
        self.part, self.mode, self.user_id, self.key = part, mode, user_id, key

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["part"], match["mode"], int(match["uid"]), match["key"], item=item)

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        value = ((interaction.data or {}).get("values") or ["-"])[0]
        await interaction.response.defer()
        key, grade_id = (value, None) if self.part == "post" else (self.key, value)
        await interaction.edit_original_response(view=await rank_view(
            interaction, self.user_id, self.mode, key, grade_id))


class RankConfirm(ui.DynamicItem[ui.Button],
                  template=rf"{_CID}:rk:go:(?P<uid>\d+):(?P<kind>[a-z_]+):"
                           r"(?P<lid>[a-z0-9_\-]+):(?P<gid>[a-z0-9_\-]+)"):
    def __init__(self, user_id: int, kind: str, ladder_id: str, grade_id: str,
                 *, locale: str = "en-US"):
        danger = kind in (rules.DEMOTE, rules.REMOVE_POST, rules.DISMISS)
        super().__init__(ui.Button(
            label=_t("rank.confirm", locale),
            emoji=discord.PartialEmoji.from_str(DONE),
            style=discord.ButtonStyle.danger if danger else discord.ButtonStyle.primary,
            custom_id=f"{_CID}:rk:go:{user_id}:{kind}:{ladder_id}:{grade_id}"))
        self.user_id, self.kind, self.ladder_id, self.grade_id = user_id, kind, ladder_id, grade_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["uid"]), match["kind"], match["lid"], match["gid"],
                   locale=_locale(interaction))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        from modules.configs._common import load_before_modal

        ok, loaded = await load_before_modal(
            interaction, _service(interaction.client).config(interaction.guild_id))
        if not ok:
            return
        await interaction.response.send_modal(RankReasonModal(
            self, loaded[0]["ranks"]["reason_required"], _locale(interaction)))


class RankReasonModal(BaseModal):
    """The reason, then the change: submitting is the confirmation."""

    def __init__(self, button: RankConfirm, required: bool, locale: str):
        super().__init__(title=_t("rank.confirm_title", locale)[:45], timeout=None)
        self.button = button
        self.reason = ui.TextInput(style=discord.TextStyle.paragraph, required=required,
                                   max_length=rules.MAX_REASON)
        self.add_item(ui.Label(text=_t("fields.reason", locale)[:45],
                               description=_t("rank.reason_hint", locale)[:100],
                               component=self.reason))

    async def on_submit(self, interaction: discord.Interaction):
        from actions.adapters.slash import run_interaction

        await interaction.response.defer()
        button = self.button
        result = await run_interaction(
            interaction, "staff.rank", user_id=str(button.user_id), kind=button.kind,
            ladder_id=None if button.ladder_id == "-" else button.ladder_id,
            grade_id=None if button.grade_id == "-" else button.grade_id,
            reason=self.reason.value.strip() or None)
        await interaction.edit_original_response(
            view=result_card(result, _locale(interaction)))


# --------------------------------------------------------------------------- #
# /absence
# --------------------------------------------------------------------------- #

async def absence_screen(bot, guild_id: int, user_id: int, locale: str) -> ui.LayoutView:
    config, paused = await _service(bot).config(guild_id)
    if paused or not config["absences"]["enabled"]:
        return error_card("inactive", locale)
    rows = await bot.db.list_staff_absences(guild_id, user_id=user_id, limit=5)
    view = _card(_t("absence.title", locale), icon=EVENT_BUSY)
    container = view.children[0]
    if not rows:
        container.add_item(ui.TextDisplay(_t("absence.none", locale)))
    for row in rows:
        _, icon = _ABSENCE_STYLE[row["status"]]
        text = _t("absence.period", locale, start=_day(row["starts_at"]),
                  end=_day(row["ends_at"], end=True))
        status = _t(f"absence.status.{row['status']}", locale)
        container.add_item(ui.Section(
            ui.TextDisplay(f"{text}\n-# {icon} {status}"),
            accessory=AbsenceButton("cancel", str(row["id"]), locale=locale)))
    container.add_item(ui.ActionRow(AbsenceButton("new", "-", locale=locale)))
    return view


class AbsenceButton(ui.DynamicItem[ui.Button],
                    template=rf"{_CID}:my:(?P<action>new|cancel):(?P<aid>{_UUID}|-)"):
    def __init__(self, action: str, absence_id: str, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=_t(f"absence.{action}", locale),
            style=(discord.ButtonStyle.primary if action == "new"
                   else discord.ButtonStyle.secondary),
            custom_id=f"{_CID}:my:{action}:{absence_id}"))
        self.action, self.absence_id = action, absence_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["action"], match["aid"], locale=_locale(interaction))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        locale = _locale(interaction)
        if self.action == "new":
            await interaction.response.send_modal(AbsenceModal(locale))
            return
        from actions.adapters.slash import run_interaction

        await interaction.response.defer()
        result = await run_interaction(interaction, "staff.absence_cancel",
                                       absence_id=self.absence_id)
        await interaction.edit_original_response(view=await absence_screen(
            interaction.client, interaction.guild_id, interaction.user.id, locale))
        if result.status != "ok":
            await interaction.followup.send(view=result_card(result, locale), ephemeral=True)


class AbsenceModal(BaseModal):
    def __init__(self, locale: str):
        super().__init__(title=_t("absence.new", locale)[:45], timeout=None)
        example = _t("absence.date_hint", locale)[:100]
        self.start = ui.TextInput(required=False, max_length=10, placeholder=example)
        self.end = ui.TextInput(max_length=10, placeholder=example)
        self.reason = ui.TextInput(style=discord.TextStyle.paragraph, required=False,
                                   max_length=rules.MAX_REASON)
        for key, component in (("start", self.start), ("end", self.end),
                               ("reason", self.reason)):
            hint = _t(f"absence.{key}_hint", locale)[:100]
            label = _t(f"absence.{key}", locale) if key != "reason" else _t("fields.reason", locale)
            self.add_item(ui.Label(text=label[:45], description=hint, component=component))

    async def on_submit(self, interaction: discord.Interaction):
        from actions.adapters.slash import run_interaction

        await interaction.response.defer()
        locale = _locale(interaction)
        result = await run_interaction(
            interaction, "staff.absence", start=self.start.value.strip(),
            end=self.end.value.strip(), reason=self.reason.value.strip() or None)
        if result.status == "ok":
            await interaction.edit_original_response(view=await absence_screen(
                interaction.client, interaction.guild_id, interaction.user.id, locale))
        await interaction.followup.send(view=result_card(result, locale), ephemeral=True)


# --------------------------------------------------------------------------- #
# /staff
# --------------------------------------------------------------------------- #

def team_blocks(config, team, away: set, locale: str) -> List[str]:
    """One block per pole: every grade with who holds it."""
    holders: Dict[str, List[str]] = {}
    for member, posts in team:
        for post in posts:
            mark = f" {PENDING}" if member.id in away else ""
            holders.setdefault(post.grade["id"], []).append(f"<@{member.id}>{mark}")
    poles = [(p["id"], p["name"]) for p in config["poles"]] + [(None, "")]
    blocks = []
    for pole_id, name in poles:
        lines = []
        for ladder in (l for l in config["ladders"] if l["pole_id"] == pole_id):
            for grade in ladder["grades"]:
                people = holders.get(grade["id"], [])
                shown = ", ".join(people[:15])
                if len(people) > 15:
                    shown += f" +{len(people) - 15}"
                lines.append(f"<@&{grade['role_id']}>  {shown or '—'}")
        if lines:
            head = f"**{discord.utils.escape_markdown(name)}**\n" if name else ""
            blocks.append(head + "\n".join(lines))
    return blocks


async def team_screen(bot, guild, locale: str, screen: str = "team",
                      page: int = 0) -> ui.LayoutView:
    service = _service(bot)
    config, paused = await service.config(guild.id)
    if paused or not config["ladders"]:
        return error_card("inactive", locale)
    rows: List[ui.ActionRow] = [ui.ActionRow(TeamMemberSelect(
        placeholder=_t("team.pick_member", locale)))]
    if screen == "absents":
        absences = await bot.db.list_staff_absences(guild.id, limit=30)
        lines = [f"<@{r['user_id']}>  ·  "
                 + _t("absence.period", locale, start=_day(r["starts_at"]),
                      end=_day(r["ends_at"], end=True))
                 for r in absences if r["status"] == "approved"]
        title, blocks = _t("team.absents", locale), ["\n".join(lines) or _t("team.no_absent", locale)]
        rows.append(ui.ActionRow(TeamButton("team", 0, label=_t("team.back", locale))))
    else:
        team = await service.team_members(guild, config)
        if team is None:
            return error_card("unavailable", locale)
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        away = {r["user_id"] for r in await bot.db.list_staff_absences(guild.id, limit=500)
                if r["status"] == "approved" and r["starts_at"] <= now}
        pages: List[List[str]] = [[]]
        size = 0
        for block in team_blocks(config, team, away, locale):
            if pages[-1] and size + len(block) > BUDGET:
                pages.append([])
                size = 0
            pages[-1].append(block[:BUDGET])
            size += len(block)
        page = min(max(page, 0), len(pages) - 1)
        title, blocks = _t("team.title", locale), pages[page]
        blocks = [f"-# {_t('team.count', locale, count=len(team))}"] + blocks
        row = ui.ActionRow()
        if config["absences"]["enabled"]:
            row.add_item(TeamButton("absents", 0, label=_t("team.absents", locale)))
        if len(pages) > 1:
            row.add_item(TeamButton("team", max(page - 1, 0), label=_t("team.previous", locale),
                                    disabled=page == 0, key="prev"))
            row.add_item(TeamButton("team", page + 1, label=_t("team.next", locale),
                                    disabled=page >= len(pages) - 1, key="next"))
        if row.children:
            rows.append(row)
    return _card(title, *blocks, rows=rows)


async def member_screen(bot, guild, viewer, user_id: int, locale: str) -> ui.LayoutView:
    """One person: posts, absence, history. History and reasons are only shown
    to the person and to whoever manages them."""
    service = _service(bot)
    config, paused = await service.config(guild.id)
    if paused or not config["ladders"]:
        return error_card("inactive", locale)
    member = await get_or_fetch_member(guild, user_id)
    if member is None:
        return error_card("not_member", locale)
    role_ids = [r.id for r in member.roles]
    posts = rules.posts_of(config, role_ids)
    lines = []
    for post in posts:
        pole = rules.pole_by_id(config, post.ladder["pole_id"])
        lines.append(f"<@&{post.grade['role_id']}>"
                     + (f"  ·  {discord.utils.escape_markdown(pole['name'])}" if pole else ""))
    blocks = [f"{member.mention}\n" + ("\n".join(lines) or _t("rank.no_post", locale))]
    private = viewer.id == user_id or service.manages_person(guild, viewer, config, role_ids)
    absences = [r for r in await bot.db.list_staff_absences(guild.id, user_id=user_id, limit=3)
                if r["status"] == "approved"]
    if absences:
        blocks.append(f"{PENDING} " + "\n".join(_t(
            "absence.period", locale, start=_day(r["starts_at"]),
            end=_day(r["ends_at"], end=True)) for r in absences))
    if private:
        events = await bot.db.list_staff_events(guild.id, user_id=user_id, limit=8)
        history = []
        for event in events:
            label = _t(f"log.{event['kind']}", locale)
            line = f"<t:{int(event['created_at'].timestamp())}:d>  {label}"
            change = _change_line(event)
            if change:
                line += f"  {change}"
            if event.get("reason"):
                line += "\n-# " + discord.utils.escape_mentions(
                    " ".join(event["reason"].split()))[:150]
            history.append(line)
        blocks.append(f"**{HISTORY} {_t('team.history', locale)}**\n"
                      + ("\n".join(history) or _t("team.no_history", locale)))
    return _card(_t("team.member_title", locale), *blocks,
                 rows=[ui.ActionRow(TeamButton("team", 0, label=_t("team.back", locale)))])


class TeamButton(ui.DynamicItem[ui.Button],
                 template=rf"{_CID}:team:(?P<screen>team|absents):(?P<page>\d+)(?::(?P<key>prev|next))?"):
    def __init__(self, screen: str, page: int, *, label: str = "", disabled: bool = False,
                 key: str = ""):
        super().__init__(ui.Button(
            label=label[:80] or "—", disabled=disabled,
            custom_id=f"{_CID}:team:{screen}:{page}" + (f":{key}" if key else "")))
        self.screen, self.page = screen, page

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["screen"], int(match["page"]), label=item.label or "",
                   key=match["key"] or "")

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await interaction.edit_original_response(view=await team_screen(
            interaction.client, interaction.guild, _locale(interaction), self.screen, self.page),
            allowed_mentions=discord.AllowedMentions.none())


class TeamMemberSelect(ui.DynamicItem[ui.UserSelect], template=rf"{_CID}:team:member"):
    def __init__(self, *, placeholder: str = "", item: Optional[ui.UserSelect] = None):
        super().__init__(item or ui.UserSelect(custom_id=f"{_CID}:team:member",
                                               placeholder=placeholder[:150] or None))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(item=item)

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        values = (interaction.data or {}).get("values") or []
        await interaction.response.defer()
        if values:
            await interaction.edit_original_response(view=await member_screen(
                interaction.client, interaction.guild, interaction.user, int(values[0]),
                _locale(interaction)), allowed_mentions=discord.AllowedMentions.none())


DYNAMIC_ITEMS = (AbsenceDecision, RankSelect, RankConfirm, AbsenceButton, TeamButton,
                 TeamMemberSelect)


class StaffPersistence(BaseView):
    """Registers the dynamic items (every right is re-checked on each click)."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(*DYNAMIC_ITEMS)
