"""What people see of the server backups (``/backup``).

One private message, updated in place: home → a backup → what applying it
changes → confirmation (modal) → checklist → result. The buttons sit under the
container, and each screen has one main action and a way back. Every button is a
dynamic item carrying a reference (``b.<uuid>`` / ``t.<template code>``), so an
old message still works; who may do what is checked by the actions
(services/backup_actions.py), not here. See docs/features/SERVER_BACKUPS.md.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Iterable, List, Optional

import discord
from discord import ui

from actions.adapters.slash import reason_text, result_view, run_interaction
from cogs.error_handler import BaseModal, BaseView
from config import COLORS
from moddy.ui import Collapsible, CollapsibleItem
from core.serverbackup import code as codes
from core.serverbackup import elements as el
from core.serverbackup.plan import CREATE, DELETE, UPDATE, Plan
from services.server_backup_service import (
    BackupError, Prepared, Restorer, Source, Step, ref_of, steps_of,
)
from utils import step_icons
from utils.emojis import (
    ADD, BACK, DONE, EDIT, ERROR, LINK, PLAY, REFRESH, SAVE, SETTINGS, SYNC, UNDO, WARNING,
)
from utils.emojis import DELETE as DELETE_ICON
from utils.errors import build_error_card
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.utils.backup_views")

TEMPLATE_URL = "https://discord.new/"
_NO_PING = discord.AllowedMentions.none()
#: What the list of actions may use in the confirmation modal.
_RECAP = 3300


def _tc(key: str, locale: str, **values) -> str:
    return t(f"commands.backup.{key}", locale=locale, **values)


def _tick(text: Any) -> str:
    return "`" + str(text).replace("`", "'") + "`"


def _box(*texts: str, color: Optional[str] = "primary") -> ui.Container:
    box = ui.Container(accent_colour=discord.Colour(COLORS[color]) if color else None)
    for text in texts:
        if text:
            box.add_item(ui.TextDisplay(text))
    return box


def _view(box: ui.Container, *buttons: ui.Item) -> BaseView:
    """The container, and its buttons in a row under it."""
    view = BaseView()
    view.add_item(box)
    if buttons:
        view.add_item(ui.ActionRow(*buttons))
    return view


def _name(text: str) -> str:
    return discord.utils.escape_markdown(text)


def element_name(element: str, locale: str) -> str:
    return _tc(f"elements.{element}", locale)


def amount(element: str, count: int, locale: str) -> str:
    """``4 roles``, ``1 channel``."""
    return _tc(f"units.{element}.{'one' if count == 1 else 'other'}", locale, count=count)


def item_name(element: str, name: str, locale: str) -> str:
    """The name of one thing a restoration touches, as people know it."""
    if element == el.SETTINGS:
        return _tc(f"settings.{name}", locale)
    if element == el.MODULES:
        return _tc("language", locale) if name == "language" else t(f"modules.{name}.name", locale=locale)
    if element in (el.CHANNELS, el.PERMISSIONS):
        return f"#{name}"
    return name


async def show(interaction: discord.Interaction, view: ui.LayoutView) -> None:
    """Replace the private card the person clicked on."""
    await interaction.edit_original_response(view=view, allowed_mentions=_NO_PING)


def refusal(result, locale: str) -> ui.LayoutView:
    """A backup saying no is not always a lack of rights."""
    code = result.reason_code or ""
    if result.status == "refused" and code.startswith(("backup_", "template_", "too_many_")):
        return build_error_card(_tc("refused", locale), reason_text(result, locale, ticks=True),
                                severity="warning")
    return result_view(result, locale)


async def refuse(interaction: discord.Interaction, result, locale: str) -> None:
    await interaction.followup.send(view=refusal(result, locale), ephemeral=True)


# --------------------------------------------------------------------------- #
# Home, and one backup
# --------------------------------------------------------------------------- #

def build_home(rows: List[Dict[str, Any]], limit: int, locale: str, *,
               notice: Optional[str] = None) -> ui.LayoutView:
    """``/backup``: the backups of the server, and the three things to do."""
    full = sum(1 for row in rows if row["kind"] == "manual") >= limit
    box = _box(f"### {SAVE} {_tc('home.title', locale)}\n{_tc('home.text', locale)}",
               f"{DONE} {notice}" if notice else "",
               f"-# {_tc('home.full', locale, max=limit)}" if full else "")
    if rows:
        box.add_item(ui.ActionRow(BackupPick(rows[:25], locale)))
    return _view(box, NavButton("create", locale, disabled=full), NavButton("code", locale),
                 NavButton("link", locale))


def contents(counts: Dict[str, int], elements: Iterable[str], locale: str) -> str:
    """``4 roles · 6 channels · permissions``: what a backup holds, in one line."""
    parts = []
    for element in elements:
        count = counts.get(element, 0) + (
            counts.get("categories", 0) if element == el.CHANNELS else 0)
        if not count:
            continue
        # How many permissions or settings there are says nothing to anyone.
        parts.append(_tc(f"short.{element}", locale) if element in (el.PERMISSIONS, el.SETTINGS)
                     else amount(element, count, locale))
    return " · ".join(parts)


def build_card(source: Source, locale: str, *, guild_id: int, owner: bool,
               created: Optional[Dict[str, int]] = None,
               link: Optional[Dict[str, Any]] = None) -> ui.LayoutView:
    """A backup (or a Discord template) and what can be done with it.

    ``created``: it was just made; what had to be left out is said. ``link``:
    the server's Discord template, refreshed with a full backup.
    """
    held = contents(source.counts, source.elements, locale)
    if created is not None:
        box = _box(f"### {DONE} {_tc('created', locale)}\n**{_name(source.name)}** · {held}",
                   color="success")
    else:
        about = [] if source.guild_id == guild_id else [_name(source.guild_name)]
        if source.created_at is not None:
            about.append(discord.utils.format_dt(source.created_at, "D"))
        if source.kind == "auto":
            about.append(_tc("home.auto", locale))
        box = _box(f"### {SAVE} {_name(source.name)}\n{held}\n-# {' · '.join(about)}")
    if source.code:
        box.add_item(ui.TextDisplay(f"**{_tc('code', locale)}** · {_tc('code_hint', locale)}\n"
                                    f"```\n{codes.pretty(source.code)}\n```"))
    if link and link.get("code"):
        box.add_item(ui.TextDisplay(f"**{_tc('link', locale)}** · {_tc('link_hint', locale)}\n"
                                    f"{TEMPLATE_URL}{link['code']}"))
    notes = [f"{WARNING} {_tc(f'left_out.{key}', locale, count=count)}"
             for key, count in (created or {}).items() if count]
    if link and link.get("error"):
        notes.append(f"{WARNING} {_tc('template.error_' + link['error'], locale)}")
    if not owner:
        notes.append(f"-# {_tc('owner_only', locale)}")
    if notes:
        box.add_item(ui.TextDisplay("\n".join(notes)))
    buttons = [NavButton("home", locale), BackupButton("use", source.ref, locale, disabled=not owner)]
    if source.kind != "template" and source.guild_id == guild_id:
        buttons.append(BackupButton("delete", source.ref, locale))
    return _view(box, *buttons)


# --------------------------------------------------------------------------- #
# What applying it changes
# --------------------------------------------------------------------------- #

_KINDS = (CREATE, UPDATE, DELETE)
#: Shown at once; the other remarks are folded.
_SERIOUS = ("channels_public",)


def _moved(plan: Plan, locale: str) -> List[str]:
    return [element_name(element, locale) for element, moved in (
        (el.ROLES, plan.order_roles), (el.CHANNELS, plan.order_channels)) if moved]


def summary(plan: Plan, locale: str) -> str:
    """One line per kind of action: **Create** 3 roles, 5 channels."""
    lines = []
    for kind in _KINDS:
        parts = [amount(element, len(plan.of(element, kind)), locale)
                 for element in plan.elements if plan.of(element, kind)]
        if parts:
            lines.append(f"**{_tc(f'plan.{kind}', locale)}** {', '.join(parts)}")
    if not lines and _moved(plan, locale):
        lines.append(f"**{_tc('plan.order', locale)}** {', '.join(_moved(plan, locale))}")
    return "\n".join(lines)


def details(plan: Plan, locale: str, budget: int) -> str:
    """Every action with its names, deletions first, within ``budget`` characters."""
    groups = [(kind, element, plan.of(element, kind)) for kind in reversed(_KINDS)
              for element in plan.elements if plan.of(element, kind)]
    blocks: Dict[str, List[str]] = {}
    for index, (kind, element, ops) in enumerate(groups):
        heading = element_name(element, locale)
        # What the short groups do not use goes to the next ones.
        room = max(40, budget // (len(groups) - index) - len(heading) - 20)
        names, used = [], 0
        for op in ops:
            name = item_name(element, op.name, locale)[:60]
            if used + len(name) + 2 > room - 25:
                names.append(_tc("plan.more", locale, count=len(ops) - len(names)))
                break
            names.append(name)
            used += len(name) + 2
        text = ", ".join(names)
        budget -= len(heading) + len(text) + 20
        blocks.setdefault(_tc(f"plan.{kind}", locale), []).append(
            f"{heading} — {discord.utils.escape_markdown(text)}")
    if _moved(plan, locale):
        blocks[_tc("plan.order", locale)] = [", ".join(_moved(plan, locale))]
    return "\n\n".join(f"**{kind}**\n" + "\n".join(lines) for kind, lines in blocks.items())


def alerts(plan: Plan, locale: str) -> List[str]:
    """What must be read before going on."""
    lines = [f"{ERROR} {t(f'actions.reasons.{code}', locale=locale)}" for code in plan.blockers]
    if any(op.kind == DELETE for op in plan.ops):
        lines.append(f"{WARNING} {_tc('warnings.replace', locale)}")
    return lines + [f"{WARNING} {_tc(f'warnings.{code}', locale)}"
                    for code in plan.warnings if code in _SERIOUS]


def remarks(plan: Plan, locale: str) -> List[str]:
    """What will stay different, and why."""
    lines = [_tc(f"warnings.{code}", locale) for code in plan.warnings if code not in _SERIOUS]
    reasons: Dict[str, List[str]] = {}
    for reason, element, name in plan.skipped:
        reasons.setdefault(reason, []).append(item_name(element, name, locale))
    for reason, names in reasons.items():
        shown = ", ".join(_tick(n[:40]) for n in names[:5])
        more = f" {_tc('plan.more', locale, count=len(names) - 5)}" if len(names) > 5 else ""
        lines.append(_tc(f"skipped.{reason}", locale, names=shown + more))
    return lines


def build_plan(prepared: Prepared, locale: str) -> ui.LayoutView:
    plan, source = prepared.plan, prepared.source
    ready = not plan.empty and not plan.blockers
    deletes = any(op.kind == DELETE for op in plan.ops)
    title = f"### {SAVE} {_tc('plan.title', locale, name=_name(source.name))}"
    box = _box(f"{title}\n{summary(plan, locale) if not plan.empty else _tc('plan.nothing', locale)}",
               "\n".join(alerts(plan, locale)), color="warning" if deletes else "primary")
    notes = remarks(plan, locale)
    if notes:
        box.add_item(Collapsible(CollapsibleItem(
            ui.TextDisplay("\n".join(f"- {line}" for line in notes)[:1500]),
            label=_tc("plan.notes", locale))))
    if ready:
        box.add_item(ui.TextDisplay(f"-# {_tc('plan.before' if deletes else 'plan.safe', locale)}"))
    chosen, available = el.to_mask(prepared.elements), el.to_mask(source.elements)
    buttons = [BackupButton("open", source.ref, locale)]
    if ready:
        buttons.append(ApplyButton(source.ref, chosen, plan.replace, plan.digest, locale,
                                   danger=deletes))
    buttons.append(OptionsButton(source.ref, available, chosen, plan.replace, locale))
    return _view(box, *buttons)


async def preview(interaction: discord.Interaction, ref: str, elements: List[str], replace: bool,
                  locale: str) -> bool:
    """Show what applying ``ref`` would change, in place. The interaction is deferred."""
    result = await run_interaction(interaction, "backups.preview", code=ref, elements=elements,
                                   replace=replace)
    if not result.ok:
        await refuse(interaction, result, locale)
        return False
    interaction.client.backups.remember(interaction.guild_id, interaction.user.id, result.native)
    await show(interaction, build_plan(result.native, locale))
    return True


async def use(interaction: discord.Interaction, code: str, locale: str, *, replace: bool = False
              ) -> None:
    """From a code or a button to that screen, everything selected."""
    result = await run_interaction(interaction, "backups.show", code=code)
    if not result.ok:
        await refuse(interaction, result, locale)
        return
    source, owner = result.native, interaction.user.id == interaction.guild.owner_id
    if not owner or not await preview(interaction, source.ref, source.elements, replace, locale):
        await show(interaction, build_card(source, locale, guild_id=interaction.guild_id, owner=owner))


async def home(interaction: discord.Interaction, locale: str, notice: Optional[str] = None
               ) -> Optional[ui.LayoutView]:
    """The first screen, or ``None`` once the refusal is told."""
    result = await run_interaction(interaction, "backups.list")
    if not result.ok:
        await refuse(interaction, result, locale)
        return None
    return build_home(result.native["rows"], result.native["limit"], locale, notice=notice)


# --------------------------------------------------------------------------- #
# Progress and result
# --------------------------------------------------------------------------- #

def applied(report: Dict[str, Any], locale: str) -> str:
    """``3 roles · 6 channels``: everything that was done, in one line."""
    return " · ".join(amount(element, sum(kinds.values()), locale)
                      for element, kinds in (report.get("done") or {}).items() if sum(kinds.values()))


def _failure(element: str, name: str, reason: str, locale: str) -> str:
    why = _tc(f"failures.{reason}", locale)
    if not element:
        return why
    if name == "order":
        return f"{_tc('plan.order', locale)} — {why}"
    return f"{_tick(item_name(element, name, locale)[:60])} — {why}"


def failure_lines(report: Dict[str, Any], locale: str, limit: int = 5) -> List[str]:
    failed = report.get("failed") or []
    lines = [_failure(*entry, locale) for entry in failed[:limit]]
    left = int(report.get("failed_total") or len(failed)) - min(len(failed), limit)
    if left > 0:
        lines.append(_tc("plan.more", locale, count=left))
    return lines


def checklist(steps: Iterable[Step], locale: str) -> str:
    """One line per step, what Discord refused right under the step it belongs to."""
    lines = []
    for step in steps:
        label = element_name(step.key, locale) if step.key in el.ELEMENTS else _tc(
            f"step.{step.key}", locale)
        total = len(step.ops)
        if total and step.state == "done":
            label += f" · {total}"
        elif total and (step.state != "todo" or step.count):
            refused = len(step.failed) if step.state == "failed" else 0
            label += f" · {max(0, step.count - refused)}/{total}"
        lines.append(step_icons.step_line(step.state, label))
        lines += [f"-# {_failure(*entry, locale)}" for entry in step.failed[:2]]
        if len(step.failed) > 2:
            lines.append(f"-# {_tc('plan.more', locale, count=len(step.failed) - 2)}")
    return "\n".join(lines)


_STATUS = {"done": (DONE, "success"), "partial": (WARNING, "warning"),
           "failed": (ERROR, "error"), "interrupted": (WARNING, "warning"),
           "stopped": ("", "warning")}      # no icon clearly fits yet


def _result_texts(report: Dict[str, Any], safety_code: Optional[str],
                  locale: str) -> List[str]:
    texts = [applied(report, locale), "\n".join(failure_lines(report, locale))]
    if safety_code:
        texts.append(f"-# {_tc('result.safety', locale, code=_tick(codes.pretty(safety_code)))}")
    return [text for text in texts if text]


def build_running(steps: Iterable[Step], name: str, locale: str, *buttons: ui.Item) -> ui.LayoutView:
    """Brocoli's live checklist: no accent until it is over."""
    return _view(_box(f"### {_tc('step.title', locale, name=_name(name))}", checklist(steps, locale),
                      f"-# {_tc('step.hint', locale)}", color=None), *buttons)


def build_progress(restorer: Restorer) -> ui.LayoutView:
    """The checklist while the backup is applied, then the same one with its result."""
    locale, status, source = restorer.locale, restorer.status, restorer.source
    if status == "running":
        return build_running(restorer.steps, source.name, locale,
                             StopButton(restorer.job["id"], locale, stopping=restorer.stopping))
    icon, color = _STATUS[status]
    untouched = status == "stopped" and not restorer.count
    hint = "" if status == "done" else (
        f"-# {_tc('result.failed_text' if untouched else f'result.{status}_text', locale)}")
    buttons = []
    if status != "done":
        prepared = restorer.prepared
        buttons.append(RetryButton(source.ref, el.to_mask(prepared.elements), prepared.replace, locale,
                                   resume=status == "stopped"))
    if restorer.safety and not untouched:
        buttons.append(BackupButton("undo", ref_of(restorer.safety), locale))
    return _view(_box(f"### {icon} {_tc(f'result.{status}', locale)}".replace("###  ", "### "),
                      checklist((s for s in restorer.steps if s.state != "todo" or status == "stopped"),
                                locale),
                      hint, color=color), *buttons)


def result_content(status: str, report: Dict[str, Any], safety_code: Optional[str], locale: str, *,
                   server: str):
    """The same result as a notification: ``(content, variables)``."""
    from notifications.models import NotificationContent
    icon, color = _STATUS[status]
    texts = _result_texts(report, safety_code, locale)
    untouched = status == "stopped" and not (report.get("done") or report.get("failed"))
    return NotificationContent(
        title=_tc(f"result.{status}", locale), icon=icon, accent_color=COLORS[color],
        body=f"{_tc('result.server', locale, server='{server}')}\n"
             f"{_tc('result.failed_text' if untouched else f'result.{status}_text', locale)}\n\n{{details}}",
        template_id="backups.stopped_untouched" if untouched else f"backups.{status}"), {
            "server": discord.utils.escape_markdown(server), "details": "\n\n".join(texts)[:3000]}


# --------------------------------------------------------------------------- #
# Discord template of the server
# --------------------------------------------------------------------------- #

def build_template(current: Optional[Dict[str, Any]], locale: str) -> ui.LayoutView:
    title = f"### {LINK} {_tc('template.title', locale)}\n{_tc('template.text', locale)}"
    public = f"-# {_tc('template.public', locale)}"
    if current is None:
        return _view(_box(title, public), NavButton("home", locale), TemplateButton("create", locale))
    link = f"{TEMPLATE_URL}{current['code']}"
    outdated = bool(current.get("is_dirty"))
    box = _box(title, link, f"{WARNING} {_tc('template.dirty', locale)}" if outdated else "", public)
    # Nothing to update: no button for it.
    sync = [TemplateButton("sync", locale)] if outdated else []
    return _view(box, NavButton("home", locale), *sync, TemplateButton("edit", locale),
                 TemplateButton("delete", locale))


# --------------------------------------------------------------------------- #
# Modals
# --------------------------------------------------------------------------- #

def _checkboxes(elements: Iterable[str], locale: str, chosen: Optional[Iterable[str]] = None
                ) -> ui.CheckboxGroup:
    elements = list(elements)
    chosen = set(elements if chosen is None else chosen)
    return ui.CheckboxGroup(min_values=1, max_values=len(elements), options=[
        discord.CheckboxGroupOption(label=element_name(e, locale)[:100], value=e, default=e in chosen)
        for e in elements])


class CreateModal(BaseModal):
    """``/backup create``: a name, and what to save."""

    def __init__(self, bot, locale: str):
        super().__init__(title=_tc("create_modal.title", locale)[:45])
        self.bot, self.locale = bot, locale
        self.name = ui.TextInput(max_length=60, required=False,
                                 placeholder=_tc("create_modal.name_placeholder", locale)[:100])
        self.elements = _checkboxes(el.ELEMENTS, locale)
        self.add_item(ui.Label(text=_tc("create_modal.name", locale)[:45], component=self.name))
        self.add_item(ui.Label(text=_tc("create_modal.elements", locale)[:45],
                               description=_tc("create_modal.elements_hint", locale)[:100],
                               component=self.elements))

    async def on_submit(self, interaction: discord.Interaction):
        locale = self.locale
        await interaction.response.defer()
        await show(interaction, _view(_box(
            step_icons.step_line("active", _tc("creating", locale)), color=None)))
        result = await run_interaction(interaction, "backups.create", name=self.name.value or None,
                                       elements=list(self.elements.values))
        if result.ok:
            await show(interaction, build_card(
                result.native["source"], locale, guild_id=interaction.guild_id,
                owner=interaction.user.id == interaction.guild.owner_id,
                created=result.native["left_out"], link=result.native["template"]))
            return
        view = await home(interaction, locale)
        if view is not None:
            await show(interaction, view)
        await refuse(interaction, result, locale)


class CodeModal(BaseModal):
    """A code from any server, or the link of a Discord template."""

    def __init__(self, bot, locale: str):
        super().__init__(title=_tc("buttons.code", locale)[:45])
        self.bot, self.locale = bot, locale
        self.code = ui.TextInput(max_length=200, placeholder="7K2M-9XQ4-PD3T-W8HB")
        self.add_item(ui.Label(text=_tc("code_modal.code", locale)[:45], component=self.code,
                               description=_tc("code_modal.hint", locale)[:100]))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await use(interaction, self.code.value, self.locale)


class OptionsModal(BaseModal):
    """What to apply, and what becomes of the rest."""

    def __init__(self, bot, ref: str, available: List[str], chosen: List[str], replace: bool,
                 locale: str):
        super().__init__(title=_tc("buttons.options", locale)[:45])
        self.bot, self.ref, self.locale = bot, ref, locale
        self.elements = _checkboxes(available, locale, chosen)
        self.rest = ui.RadioGroup(options=[
            discord.RadioGroupOption(label=_tc(f"rest.{value}", locale)[:100], value=value,
                                     default=(value == "delete") is replace,
                                     description=_tc(f"rest.{value}_hint", locale)[:100])
            for value in ("keep", "delete")])
        self.add_item(ui.Label(
            text=_tc("options.elements", locale)[:45], component=self.elements,
            description=_tc("create_modal.elements_hint", locale)[:100]
            if el.MODULES in available else None))
        self.add_item(ui.Label(text=_tc("rest.label", locale)[:45], component=self.rest))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await preview(interaction, self.ref, list(self.elements.values),
                      self.rest.value == "delete", self.locale)


class ConfirmModal(BaseModal):
    """The last step: everything that will happen, and the server name to type."""

    def __init__(self, bot, prepared: Prepared, server: str, locale: str):
        super().__init__(title=_tc("confirm_modal.title", locale)[:45])
        self.bot, self.prepared, self.locale = bot, prepared, locale
        self.add_item(ui.TextDisplay(recap(prepared.plan, locale)))
        self.name = ui.TextInput(max_length=100, placeholder=server[:100])
        self.add_item(ui.Label(text=_tc("confirm_modal.name", locale)[:45],
                               description=_tc("confirm_modal.name_hint", locale)[:100],
                               component=self.name))

    async def on_submit(self, interaction: discord.Interaction):
        locale, prepared = self.locale, self.prepared
        await interaction.response.defer()
        await step_icons.load(interaction.client)
        if self.name.value.strip() == interaction.guild.name.strip():
            steps = steps_of(prepared.plan)
            steps[0].state = "active"
            await show(interaction, build_running(steps, prepared.source.name, locale))

        async def progress(restorer: Restorer) -> None:
            await show(interaction, build_progress(restorer))

        result = await run_interaction(
            interaction, "backups.restore", extras={"progress": progress},
            code=prepared.source.ref, elements=prepared.elements, replace=prepared.replace,
            confirm_name=self.name.value, digest=prepared.plan.digest)
        if result.ok:
            return                                   # the restoration updates the card itself
        if result.reason_code != "backup_changed" or not await preview(
                interaction, prepared.source.ref, prepared.elements, prepared.replace, locale):
            await show(interaction, build_plan(prepared, locale))
        await refuse(interaction, result, locale)


class TemplateModal(BaseModal):
    """What Discord shows on the ``discord.new`` link."""

    def __init__(self, bot, locale: str, current: Optional[Dict[str, Any]] = None):
        super().__init__(title=_tc("template_modal.title", locale)[:45])
        current = current or {}
        self.bot, self.locale = bot, locale
        self.name = ui.TextInput(max_length=100, required=False,
                                 default=(current.get("name") or "")[:100] or None)
        self.description = ui.TextInput(
            max_length=120, required=False,
            default=(current.get("description") or "")[:120] or None)
        self.add_item(ui.Label(text=_tc("template_modal.name", locale)[:45], component=self.name,
                               description=_tc("template_modal.name_hint", locale)[:100]))
        self.add_item(ui.Label(text=_tc("template_modal.description", locale)[:45],
                               component=self.description))
        self.add_item(ui.TextDisplay(f"-# {_tc('template_modal.code_hint', locale)}"))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        result = await run_interaction(interaction, "backups.template_edit", name=self.name.value,
                                       description=self.description.value)
        if result.ok:
            await show(interaction, build_template(result.native, self.locale))
        else:
            await refuse(interaction, result, self.locale)


def recap(plan: Plan, locale: str) -> str:
    """Every action, for the confirmation modal."""
    urgent = [line.split("> ", 1)[-1] for line in alerts(plan, locale)]
    return "\n\n".join(urgent + [details(plan, locale, _RECAP)])[:3900]


# --------------------------------------------------------------------------- #
# Buttons
# --------------------------------------------------------------------------- #

_PRIMARY, _SECONDARY, _DANGER = (discord.ButtonStyle.primary, discord.ButtonStyle.secondary,
                                 discord.ButtonStyle.danger)


#: No icon where none of Moddy's clearly fits (CLAUDE.md rule 3).
def _button(label: str, icon: Optional[str], style: discord.ButtonStyle, custom_id: str, locale: str,
            disabled: bool = False) -> ui.Button:
    text = t("modules.config.buttons.back", locale=locale) if label == "back" else _tc(
        f"buttons.{label}", locale)
    return ui.Button(label=text, style=style, custom_id=custom_id, disabled=disabled,
                     emoji=discord.PartialEmoji.from_str(icon) if icon else None)


class BackupCardView(BaseView):
    """Registers every control of the backup cards (all dynamic items)."""

    __persistent__ = True

    def __init__(self):
        super().__init__()

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(NavButton, BackupButton, OptionsButton, ApplyButton, StopButton,
                              RetryButton, BackupPick, TemplateButton)


class NavButton(ui.DynamicItem[ui.Button],
                template=r"moddy:backup:nav:(?P<action>home|create|code|link)"):
    """The home screen (also « Back ») and its three buttons."""

    _LOOK = {"home": ("back", BACK, _SECONDARY), "create": ("create", ADD, _PRIMARY),
             "code": ("code", None, _SECONDARY), "link": ("link", LINK, _SECONDARY)}

    def __init__(self, action: str, locale: str = "en-US", *, disabled: bool = False):
        super().__init__(_button(*self._LOOK[action], f"moddy:backup:nav:{action}", locale, disabled))
        self.action = action

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"])

    async def callback(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        if self.action in ("create", "code"):
            modal = CreateModal if self.action == "create" else CodeModal
            await interaction.response.send_modal(modal(interaction.client, locale))
            return
        await interaction.response.defer()
        if self.action == "home":
            view = await home(interaction, locale)
            if view is not None:
                await show(interaction, view)
            return
        result = await run_interaction(interaction, "backups.template")
        if result.ok:
            await show(interaction, build_template(result.native, locale))
        else:
            await refuse(interaction, result, locale)


class BackupButton(
    ui.DynamicItem[ui.Button],
    template=rf"moddy:backup:(?P<action>open|use|undo|delete|purge):(?P<ref>{codes.REF_PATTERN})",
):
    """``open`` a backup (also « Back »), see what it changes (``use``, or ``undo``, which
    also deletes what was added since), ``delete`` asks, ``purge`` deletes."""

    _LOOK = {"open": ("back", BACK, _SECONDARY), "use": ("use", None, _PRIMARY),
             "undo": ("undo", UNDO, _SECONDARY),
             "delete": ("delete", DELETE_ICON, _SECONDARY), "purge": ("delete", DELETE_ICON, _DANGER)}

    def __init__(self, action: str, ref: str, locale: str = "en-US", *, disabled: bool = False):
        super().__init__(_button(*self._LOOK[action], f"moddy:backup:{action}:{ref}", locale, disabled))
        self.action, self.ref = action, ref

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], match["ref"])

    async def callback(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        await interaction.response.defer()
        if self.action in ("use", "undo"):
            await use(interaction, self.ref, locale, replace=self.action == "undo")
        elif self.action == "purge":
            result = await run_interaction(interaction, "backups.delete", code=self.ref)
            if not result.ok:
                await refuse(interaction, result, locale)
                return
            view = await home(interaction, locale, _tc(
                "delete.done", locale, name=_name(result.native["name"])))
            if view is not None:
                await show(interaction, view)
        else:
            await open_backup(interaction, self.ref, locale, deleting=self.action == "delete")


async def open_backup(interaction: discord.Interaction, ref: str, locale: str, *,
                      deleting: bool = False) -> None:
    result = await run_interaction(interaction, "backups.show", code=ref)
    if not result.ok:
        await refuse(interaction, result, locale)
        return
    await show(interaction, build_delete(result.native, locale) if deleting else build_card(
        result.native, locale, guild_id=interaction.guild_id,
        owner=interaction.user.id == interaction.guild.owner_id))


def build_delete(source: Source, locale: str) -> ui.LayoutView:
    return _view(_box(f"### {DELETE_ICON} {_tc('delete.title', locale, name=_name(source.name))}\n"
                      + _tc("delete.text", locale), color="error"),
                 BackupButton("open", source.ref, locale), BackupButton("purge", source.ref, locale))


class OptionsButton(
    ui.DynamicItem[ui.Button],
    template=rf"moddy:backup:options:(?P<ref>{codes.REF_PATTERN}):(?P<available>[0-9]+)"
             r":(?P<chosen>[0-9]+):(?P<replace>[01])",
):
    def __init__(self, ref: str, available: int, chosen: int, replace: bool, locale: str = "en-US"):
        super().__init__(_button("options", SETTINGS, _SECONDARY,
                                 f"moddy:backup:options:{ref}:{available}:{chosen}:{int(replace)}",
                                 locale))
        self.ref, self.available, self.chosen, self.replace = ref, available, chosen, replace

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["ref"], int(match["available"]), int(match["chosen"]),
                   match["replace"] == "1")

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(OptionsModal(
            interaction.client, self.ref, el.from_mask(self.available), el.from_mask(self.chosen),
            self.replace, i18n.get_user_locale(interaction)))


class ApplyButton(
    ui.DynamicItem[ui.Button],
    template=rf"moddy:backup:apply:(?P<ref>{codes.REF_PATTERN}):(?P<mask>[0-9]+)"
             r":(?P<replace>[01]):(?P<digest>[0-9a-f]{16})",
):
    def __init__(self, ref: str, mask: int, replace: bool, digest: str, locale: str = "en-US", *,
                 danger: bool = False):
        super().__init__(_button("apply", DONE, _DANGER if danger else _PRIMARY,
                                 f"moddy:backup:apply:{ref}:{mask}:{int(replace)}:{digest}", locale))
        self.ref, self.mask, self.replace, self.digest = ref, mask, replace, digest

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["ref"], int(match["mask"]), match["replace"] == "1", match["digest"])

    async def callback(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        prepared = interaction.client.backups.recall(interaction.guild_id, interaction.user.id)
        if prepared and (prepared.source.ref, prepared.plan.digest) == (self.ref, self.digest):
            await interaction.response.send_modal(ConfirmModal(
                interaction.client, prepared, interaction.guild.name, locale))
            return
        # An old message (or a restart): show what it changes today, then confirm that.
        await interaction.response.defer()
        if await preview(interaction, self.ref, el.from_mask(self.mask), self.replace, locale):
            await interaction.followup.send(ephemeral=True, view=build_error_card(
                _tc("refreshed", locale), _tc("refreshed_text", locale), severity="info"))


class StopButton(ui.DynamicItem[ui.Button], template=r"moddy:backup:stop:(?P<job>[0-9a-f-]{36})"):
    """Under the live checklist. What is done stays; the action in progress ends first."""

    def __init__(self, job_id: str, locale: str = "en-US", *, stopping: bool = False):
        super().__init__(_button("stopping" if stopping else "stop", None, _DANGER,
                                 f"moddy:backup:stop:{job_id}", locale, stopping))
        self.job_id = job_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["job"])

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()

        async def progress(restorer: Restorer) -> None:
            await show(interaction, build_progress(restorer))

        result = await run_interaction(interaction, "backups.stop", extras={"progress": progress},
                                       job_id=self.job_id)
        if not result.ok:
            await refuse(interaction, result, i18n.get_user_locale(interaction))


class RetryButton(
    ui.DynamicItem[ui.Button],
    template=rf"moddy:backup:retry:(?P<ref>{codes.REF_PATTERN}):(?P<mask>[0-9]+):(?P<replace>[01])",
):
    """After a partial result or a stop: what is still missing, with the same options."""

    def __init__(self, ref: str, mask: int, replace: bool, locale: str = "en-US", *,
                 resume: bool = False):
        super().__init__(_button("resume" if resume else "retry", PLAY if resume else REFRESH, _PRIMARY,
                                 f"moddy:backup:retry:{ref}:{mask}:{int(replace)}", locale))
        self.ref, self.mask, self.replace = ref, mask, replace

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["ref"], int(match["mask"]), match["replace"] == "1")

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await preview(interaction, self.ref, el.from_mask(self.mask), self.replace,
                      i18n.get_user_locale(interaction))


class BackupPick(ui.DynamicItem[ui.Select], template=r"moddy:backup:pick"):
    """The menu of the home screen: opens one backup."""

    def __init__(self, rows: Iterable[Dict[str, Any]] = (), locale: str = "en-US"):
        options = [discord.SelectOption(
            label=row["name"][:100], value=ref_of(row),
            description=f"{row['created_at']:%Y-%m-%d %H:%M} UTC" + (
                f" · {_tc('home.auto', locale)}" if row["kind"] == "auto" else ""))
            for row in rows] or [discord.SelectOption(label="-")]
        super().__init__(ui.Select(custom_id="moddy:backup:pick", options=options,
                                   placeholder=_tc("home.pick", locale)[:150]))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await open_backup(interaction, self.item.values[0], i18n.get_user_locale(interaction))


class TemplateButton(ui.DynamicItem[ui.Button],
                     template=r"moddy:backup:template:(?P<action>create|sync|edit|delete)"):
    """The ``discord.new`` link of the server."""

    _LOOK = {"create": ("link_create", ADD, _PRIMARY), "sync": ("link_sync", SYNC, _PRIMARY),
             "edit": ("link_edit", EDIT, _SECONDARY), "delete": ("delete", DELETE_ICON, _SECONDARY)}
    _ACTIONS = {"create": "template_publish", "sync": "template_publish", "delete": "template_delete"}

    def __init__(self, action: str, locale: str = "en-US"):
        super().__init__(_button(*self._LOOK[action], f"moddy:backup:template:{action}", locale))
        self.action = action

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"])

    async def callback(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        if self.action == "edit":
            # Read first, so that what is not retyped is not erased. A modal must
            # open within 3 s: past 2, the click is refused rather than lost.
            current, why = None, t("actions.reasons.template_none", locale=locale)
            try:
                current = await asyncio.wait_for(
                    interaction.client.backups.template(interaction.guild), 2)
            except (BackupError, discord.HTTPException, asyncio.TimeoutError):
                why = t("actions.reasons.backup_unavailable", locale=locale)
            if current is None:
                await interaction.response.send_message(view=build_error_card(
                    _tc("refused", locale), why, severity="warning"), ephemeral=True)
                return
            await interaction.response.send_modal(
                TemplateModal(interaction.client, locale, current))
            return
        await interaction.response.defer()
        result = await run_interaction(interaction, f"backups.{self._ACTIONS[self.action]}")
        if result.ok:
            await show(interaction, build_template(result.native, locale))
        else:
            await refuse(interaction, result, locale)
