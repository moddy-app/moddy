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
from utils.emojis import DONE, EVENT_BUSY, HISTORY, MILITARY_TECH, UNDONE, WARNING
from utils.i18n import i18n, t
from utils.members import get_or_fetch_member
from utils.staff_icons import icon as staff_icon

logger = logging.getLogger("moddy.staff_views")

_P = "modules.staff"
_CID = "moddy:staff"
_UUID = r"[0-9a-f\-]{36}"
BUDGET = 3500

#: Accent of each rank event, the same everywhere it is told.
EVENT_COLOURS = {
    "hired": COLORS["primary"], "post_added": COLORS["primary"],
    "promoted": COLORS["success"], "demoted": COLORS["warning"],
    "post_removed": COLORS["error"], "dismissed": COLORS["error"],
}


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


def field(key: str, value: str, locale: str) -> str:
    """``**Label:** value``: every fact of a card is on its own labelled line."""
    return _t("fields.line", locale, label=_t(f"fields.{key}", locale), value=value)


def _words(key: str, text: str, locale: str) -> str:
    """Someone's own words: after the label when short, quoted under it when long."""
    text = text.strip()
    if len(text) <= 150 and "\n" not in text:
        return field(key, discord.utils.escape_mentions(text), locale)
    return field(key, "", locale).rstrip() + "\n" + _quote(text)


def _card(title: str, *blocks: str, colour: int = COLORS["primary"], icon: str = "",
          rows: Sequence[ui.ActionRow] = (), above: str = "",
          thumbnail: Optional[str] = None) -> ui.LayoutView:
    """One card. ``rows`` (buttons, menus) go under the container, never inside;
    ``above``: a line over it (mentions)."""
    view = ui.LayoutView(timeout=None)
    if above:
        view.add_item(ui.TextDisplay(above))
    container = ui.Container(accent_colour=discord.Colour(colour))
    head = ui.TextDisplay(f"### {icon} {title}" if icon else f"### {title}")
    texts = [ui.TextDisplay(block) for block in blocks if block]
    if thumbnail:
        container.add_item(ui.Section(head, *texts[:2], accessory=ui.Thumbnail(thumbnail)))
        texts = texts[2:]
    else:
        container.add_item(head)
    for text in texts:
        container.add_item(text)
    view.add_item(container)
    for row in rows:
        view.add_item(row)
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

def _rank(event: Dict[str, Any], side: str) -> Optional[str]:
    """The rank before (``from``) or after (``to``): its role while it exists."""
    if event.get(f"{side}_role_id"):
        return f"<@&{event[f'{side}_role_id']}>"
    name = event.get(f"{side}_name")
    return f"**{discord.utils.escape_mentions(name)}**" if name else None


def _change_line(event: Dict[str, Any]) -> str:
    """``old → new`` with what exists of the two."""
    return " → ".join(r for r in (_rank(event, "from"), _rank(event, "to")) if r)


def _event_lines(event: Dict[str, Any], locale: str) -> List[str]:
    lines = [field("staff", f"<@{event['user_id']}>", locale)]
    change = _change_line(event)
    if change:
        lines.append(field("rank", change, locale))
    if event.get("pole_name"):
        lines.append(field("pole", discord.utils.escape_markdown(event["pole_name"]), locale))
    return lines


def announcement_card(event: Dict[str, Any], locale: str,
                      avatar_url: Optional[str] = None) -> ui.LayoutView:
    kind = event["kind"]
    return _card(_t(f"announce.{kind}", locale), "\n".join(_event_lines(event, locale)),
                 icon=staff_icon(kind), colour=EVENT_COLOURS[kind], thumbnail=avatar_url)


def log_card(event: Dict[str, Any], locale: str,
             avatar_url: Optional[str] = None) -> ui.LayoutView:
    kind = event["kind"]
    lines = _event_lines(event, locale)
    if event.get("actor_id"):
        lines.append(field("by", f"<@{event['actor_id']}>", locale))
    if event.get("reason"):
        lines.append(_words("reason", event["reason"], locale))
    return _card(_t(f"log.{kind}", locale), "\n".join(lines), icon=staff_icon(kind),
                 colour=EVENT_COLOURS[kind], thumbnail=avatar_url)


_ABSENCE_COLOURS = {
    "pending": COLORS["warning"], "approved": COLORS["success"], "refused": COLORS["error"],
    "cancelled": COLORS["neutral"], "ended": COLORS["neutral"],
}


def _period(row: Dict[str, Any], locale: str) -> str:
    return _t("absence.period", locale, start=_day(row["starts_at"]),
              end=_day(row["ends_at"], end=True))


def absence_status(status: str, locale: str) -> str:
    return f"{staff_icon(status)} {_t(f'absence.status.{status}', locale)}"


def absence_card(row: Dict[str, Any], locale: str,
                 manager_role_ids: Sequence[int] = (),
                 avatar_url: Optional[str] = None) -> ui.LayoutView:
    """The request in the absence channel, redrawn at each step."""
    status = row["status"]
    lines = [field("staff", f"<@{row['user_id']}>", locale),
             field("period", _period(row, locale), locale)]
    if row.get("reason"):
        lines.append(_words("reason", row["reason"], locale))
    lines.append(field("status", absence_status(status, locale), locale))
    if row.get("decided_by") and status in ("approved", "refused"):
        lines.append(field("by", f"<@{row['decided_by']}>", locale))
    if row.get("decision_reason"):
        lines.append(_words("answer", row["decision_reason"], locale))
    rows = []
    if status == "pending":
        rows.append(ui.ActionRow(AbsenceDecision("yes", str(row["id"]), locale=locale),
                                 AbsenceDecision("no", str(row["id"]), locale=locale)))
    return _card(_t("absence.card_title", locale), "\n".join(lines), icon=EVENT_BUSY,
                 colour=_ABSENCE_COLOURS[status], rows=rows, thumbnail=avatar_url,
                 above=" ".join(f"<@&{r}>" for r in manager_role_ids))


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

def givable_roles(service, guild, config, actor, target) -> List[int]:
    """The rank roles ``actor`` may give to ``target``, highest first."""
    held = [r.id for r in target.roles]
    found = []
    for role_id in (g["role_id"] for l in config["ladders"] for g in l["grades"]):
        change = rules.deduce(config, held, role_id)
        if change[0] != rules.REMOVE_POST and service.check_change(
                guild, config, actor, target, change[0], ladder_id=change[1],
                grade_id=change[2]).code is None:
            found.append(role_id)
    return found


def rank_screen(service, guild, config, actor, target, locale: str,
                role_id: Optional[int] = None) -> ui.LayoutView:
    """Pick a role; Moddy works out what it means for this person (promotion,
    demotion, new post, removal) and asks to confirm."""
    if not config["ladders"] or not config["ranks"]["enabled"]:
        return error_card("inactive", locale)
    held = [r.id for r in target.roles]
    posts = rules.posts_of(config, held)

    def check(kind, ladder_id=None, grade_id=None):
        return service.check_change(guild, config, actor, target, kind,
                                    ladder_id=ladder_id, grade_id=grade_id)

    can_dismiss = bool(posts) and check(rules.DISMISS).code is None
    if role_id is None:  # nothing possible whatever the role: say why at once
        first = rules.deduce(config, held, config["ladders"][0]["grades"][0]["role_id"])
        code = check(*first).code
        if code in ("self", "target_owner", "target_bot", "missing_manage_roles"):
            return error_card(code, locale)

    current = " ".join(f"<@&{p.grade['role_id']}>" for p in posts) or _t("rank.no_post", locale)
    lines = [field("staff", target.mention, locale), field("current", current, locale)]
    title, icon, colour = _t("rank.title", locale), MILITARY_TECH, COLORS["primary"]
    buttons: List[ui.Item] = []
    note = f"-# {_t('rank.hint', locale)}"
    if role_id is not None:
        change = rules.deduce(config, held, role_id)
        plan = check(*change) if change else None
        if plan is None or plan.code:
            text = (_t(f"errors.{plan.code}", locale) if plan
                    else _t("rank.not_a_rank", locale, role=f"<@&{role_id}>"))
            note = f"{WARNING} {text}"
            givable = givable_roles(service, guild, config, actor, target)[:20]
            if givable:
                note += "\n-# " + _t("rank.givable", locale,
                                     roles=" ".join(f"<@&{r}>" for r in givable))
            colour = COLORS["warning"]
        else:
            kind = plan.kind
            if plan.from_grade and len(posts) == 1:
                lines.pop()  # the change already says what they hold
            title, icon, colour = _t(f"log.{kind}", locale), staff_icon(kind), EVENT_COLOURS[kind]
            before = f"<@&{plan.from_grade['role_id']}>" if plan.from_grade else None
            after = f"<@&{plan.to_grade['role_id']}>" if plan.to_grade else None
            lines.append(field("change", f"{before} → {after}" if before and after
                               else after or _t("rank.removal", locale, role=before), locale))
            pole = rules.pole_by_id(config, plan.ladder["pole_id"])
            if pole:
                lines.append(field("pole", discord.utils.escape_markdown(pole["name"]), locale))
            if plan.common:
                lines.append(field("common", " ".join(f"<@&{r}>" for r in plan.common), locale))
            note = ""
            buttons.append(RankConfirm(target.id, change[0], change[1], change[2] or "-",
                                       locale=locale))
    if can_dismiss and role_id is None:
        buttons.append(RankConfirm(target.id, rules.DISMISS, "-", "-", locale=locale))
    rows = [ui.ActionRow(RankRole(target.id, role_id=role_id,
                                  placeholder=_t("rank.pick_role", locale)))]
    if buttons:
        rows.append(ui.ActionRow(*buttons))
    return _card(title, "\n".join(lines), note, icon=icon, colour=colour, rows=rows)


async def rank_view(interaction, user_id: int, role_id: Optional[int] = None) -> ui.LayoutView:
    locale = _locale(interaction)
    service = _service(interaction.client)
    config, paused = await service.config(interaction.guild_id)
    if paused:
        return error_card("inactive", locale)
    target = await get_or_fetch_member(interaction.guild, user_id)
    if target is None:
        return error_card("not_member", locale)
    return rank_screen(service, interaction.guild, config, interaction.user, target, locale,
                       role_id)


class RankRole(ui.DynamicItem[ui.RoleSelect], template=rf"{_CID}:rk:role:(?P<uid>\d+)"):
    def __init__(self, user_id: int, *, role_id: Optional[int] = None, placeholder: str = "",
                 item: Optional[ui.RoleSelect] = None):
        super().__init__(item or ui.RoleSelect(
            custom_id=f"{_CID}:rk:role:{user_id}", placeholder=placeholder[:150] or None,
            default_values=[discord.SelectDefaultValue(
                id=role_id, type=discord.SelectDefaultValueType.role)] if role_id else []))
        self.user_id = user_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["uid"]), item=item)

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        values = (interaction.data or {}).get("values") or []
        await interaction.response.defer()
        await interaction.edit_original_response(
            view=await rank_view(interaction, self.user_id, int(values[0]) if values else None),
            allowed_mentions=discord.AllowedMentions.none())


class RankConfirm(ui.DynamicItem[ui.Button],
                  template=rf"{_CID}:rk:go:(?P<uid>\d+):(?P<kind>[a-z_]+):"
                           r"(?P<lid>[a-z0-9_\-]+):(?P<gid>[a-z0-9_\-]+)"):
    def __init__(self, user_id: int, kind: str, ladder_id: str, grade_id: str,
                 *, locale: str = "en-US"):
        dismiss = kind == rules.DISMISS
        super().__init__(ui.Button(
            label=_t("rank.dismiss" if dismiss else "rank.confirm", locale),
            style=discord.ButtonStyle.danger if dismiss else discord.ButtonStyle.primary,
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
    view = _card(_t("absence.title", locale), "" if rows else _t("absence.none", locale),
                 icon=EVENT_BUSY,
                 rows=[ui.ActionRow(AbsenceButton("new", "-", locale=locale))])
    for row in rows:
        lines = [field("period", _period(row, locale), locale),
                 field("status", absence_status(row["status"], locale), locale)]
        if row.get("reason"):
            lines.insert(1, field("reason", discord.utils.escape_mentions(
                " ".join(row["reason"].split()))[:150], locale))
        view.children[0].add_item(ui.Section(
            ui.TextDisplay("\n".join(lines)),
            accessory=AbsenceButton("cancel", str(row["id"]), locale=locale)))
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
            mark = f" {EVENT_BUSY}" if member.id in away else ""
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
        lines = [f"<@{r['user_id']}>\n-# {_period(r, locale)}"
                 for r in absences if r["status"] == "approved"]
        title, icon = _t("team.absents", locale), EVENT_BUSY
        blocks = ["\n".join(lines) or _t("team.no_absent", locale)]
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
        title, icon, blocks = _t("team.title", locale), staff_icon("tools"), pages[page]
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
    return _card(title, *blocks, icon=icon, rows=rows)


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
    ranks = []
    for post in posts:
        pole = rules.pole_by_id(config, post.ladder["pole_id"])
        ranks.append(f"<@&{post.grade['role_id']}>"
                     + (f" ({discord.utils.escape_markdown(pole['name'])})" if pole else ""))
    lines = [field("staff", member.mention, locale),
             field("rank", ", ".join(ranks) or _t("rank.no_post", locale), locale)]
    private = viewer.id == user_id or service.manages_person(guild, viewer, config, role_ids)
    absences = [r for r in await bot.db.list_staff_absences(guild.id, user_id=user_id, limit=3)
                if r["status"] == "approved"]
    if absences:
        lines.append(field("absence", ", ".join(_period(r, locale) for r in absences), locale))
    blocks = ["\n".join(lines)]
    if private:
        events = await bot.db.list_staff_events(guild.id, user_id=user_id, limit=8)
        history = []
        for event in events:
            label = _t(f"log.{event['kind']}", locale)
            line = f"{staff_icon(event['kind'])} **{label}**"
            change = _change_line(event)
            if change:
                line += f" · {change}"
            line += f" · <t:{int(event['created_at'].timestamp())}:d>"
            if event.get("reason"):
                line += "\n-# " + discord.utils.escape_mentions(
                    " ".join(event["reason"].split()))[:150]
            history.append(line)
        blocks.append(f"**{HISTORY} {_t('team.history', locale)}**\n"
                      + ("\n".join(history) or _t("team.no_history", locale)))
    return _card(_t("team.member_title", locale), *blocks, icon=staff_icon("tools"),
                 thumbnail=member.display_avatar.url,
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


DYNAMIC_ITEMS = (AbsenceDecision, RankRole, RankConfirm, AbsenceButton, TeamButton,
                 TeamMemberSelect)


class StaffPersistence(BaseView):
    """Registers the dynamic items (every right is re-checked on each click)."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(*DYNAMIC_ITEMS)
