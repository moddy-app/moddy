"""What people see of the server backups (``/backup``).

Card of a backup → choices (modal) → plan → server name typed (modal) →
progress → result. Every button is a dynamic item carrying a reference
(``b.<uuid>`` / ``t.<template code>``), so an old card still works; who may do
what is checked by the actions (services/backup_actions.py), not here.
See docs/features/SERVER_BACKUPS.md.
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
from serverbackup import code as codes
from serverbackup import elements as el
from serverbackup.plan import CREATE, DELETE, UPDATE, Plan
from services.server_backup_service import BackupError, Prepared, Restorer, Source, ref_of
from utils.emojis import DELETE as DELETE_ICON
from utils.emojis import DONE, EDIT, ERROR, HISTORY, LINK, LOADING, SAVE, SYNC, UNDO, WARNING
from utils.errors import build_error_card
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.utils.backup_views")

TEMPLATE_URL = "https://discord.new/"
_NO_PING = discord.AllowedMentions.none()
#: A message holds 4000 characters: what the folded details may use.
_DETAILS, _RECAP = 2200, 3300


def _tc(key: str, locale: str, **values) -> str:
    return t(f"commands.backup.{key}", locale=locale, **values)


def _tick(text: Any) -> str:
    return "`" + str(text).replace("`", "'") + "`"


def _box(*texts: str, color: str = "primary") -> ui.Container:
    box = ui.Container(accent_colour=discord.Colour(COLORS[color]))
    for text in texts:
        box.add_item(ui.TextDisplay(text))
    return box


def _view(*items: ui.Item) -> BaseView:
    view = BaseView()
    for item in items:
        view.add_item(item)
    return view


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
# One backup
# --------------------------------------------------------------------------- #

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
    template = source.kind == "template"
    if created is not None:
        about = _tc("created", locale)
    else:
        parts = [discord.utils.escape_markdown(source.guild_name)]
        if source.created_at is not None:
            parts.append(discord.utils.format_dt(source.created_at, "D"))
        if source.kind == "auto":
            parts.append(_tc("list.auto", locale))
        elif source.author_id:
            parts.append(f"<@{source.author_id}>")
        about = " · ".join(parts)
    box = _box(f"### {SAVE} {discord.utils.escape_markdown(source.name)}\n-# {about}",
               contents(source.counts, source.elements, locale))
    shared = link if link and link.get("code") else None
    if source.code:
        box.add_item(ui.TextDisplay(f"```\n{codes.pretty(source.code)}\n```"))
        if shared:
            box.add_item(ui.TextDisplay(f"{LINK} {TEMPLATE_URL}{shared['code']}"))
        # On its own: right after a code block, Discord does not read ``-#``.
        box.add_item(ui.TextDisplay(f"-# {_tc('code_link_hint' if shared else 'code_hint', locale)}"))
    notes = [f"{WARNING} {_tc(f'left_out.{key}', locale, count=count)}"
             for key, count in (created or {}).items() if count]
    if link and link.get("error"):
        notes.append(f"{WARNING} {_tc('template.error_' + link['error'], locale)}")
    if not owner:
        notes.append(f"-# {_tc('owner_only', locale)}")
    if notes:
        box.add_item(ui.TextDisplay("\n".join(notes)))
    mask = el.to_mask(source.elements)
    buttons = [BackupButton("restore", source.ref, mask, label=_tc("buttons.restore", locale),
                            disabled=not owner)]
    if not template and source.guild_id == guild_id:
        buttons.append(BackupButton("delete", source.ref, mask, label=_tc("buttons.delete", locale)))
    box.add_item(ui.ActionRow(*buttons))
    return _view(box)


def build_list(rows: List[Dict[str, Any]], limit: int, locale: str) -> ui.LayoutView:
    title = f"### {HISTORY} {_tc('list.title', locale)}"
    if not rows:
        return _view(_box(title, _tc("list.empty", locale)))
    lines = []
    for row in rows:
        auto = f" · {_tc('list.auto', locale)}" if row["kind"] == "auto" else ""
        lines.append(f"**{discord.utils.escape_markdown(row['name'])}** · "
                     f"{discord.utils.format_dt(row['created_at'], 'R')}{auto}")
    used = sum(1 for row in rows if row["kind"] == "manual")
    box = _box(f"{title}\n-# {_tc('list.used', locale, used=used, max=limit)}", "\n".join(lines))
    box.add_item(ui.ActionRow(BackupPick(rows[:25], locale)))
    return _view(box)


def loading(locale: str, key: str) -> ui.LayoutView:
    return _view(_box(f"{LOADING} **{_tc(f'loading.{key}', locale)}**"))


# --------------------------------------------------------------------------- #
# Plan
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
    title = _tc("plan.title", locale, name=discord.utils.escape_markdown(source.name))
    box = _box(f"### {UNDO} {title}", summary(plan, locale) if not plan.empty
               else f"{DONE} {_tc('plan.nothing', locale)}", color="warning" if deletes else "primary")
    urgent, notes = alerts(plan, locale), remarks(plan, locale)
    if urgent:
        box.add_item(ui.TextDisplay("\n".join(urgent)))
    folded = []
    if not plan.empty:
        folded.append(CollapsibleItem(ui.TextDisplay(details(plan, locale, _DETAILS)),
                                      label=_tc("plan.details", locale)))
    if notes:
        folded.append(CollapsibleItem(
            ui.TextDisplay("\n".join(f"- {line}" for line in notes)[:1000]),
            label=_tc("plan.notes", locale)))
    if folded:
        box.add_item(Collapsible(*folded))
    if ready:
        box.add_item(ui.TextDisplay(f"-# {_tc('plan.safety', locale)}"))
    row = ui.ActionRow()
    if ready:
        row.add_item(ApplyButton(
            source.ref, el.to_mask(prepared.elements), plan.replace, plan.digest,
            label=_tc("buttons.apply", locale),
            style=discord.ButtonStyle.danger if deletes else discord.ButtonStyle.primary))
    row.add_item(BackupButton("restore", source.ref, el.to_mask(source.elements),
                              label=_tc("buttons.change", locale), icon=EDIT,
                              style=discord.ButtonStyle.secondary))
    box.add_item(row)
    return _view(box)


async def preview(interaction: discord.Interaction, ref: str, elements: List[str], replace: bool,
                  locale: str) -> bool:
    """Compute the plan and show it in place of the card. The interaction is deferred."""
    service = interaction.client.backups
    result = await run_interaction(interaction, "backups.preview", code=ref, elements=elements,
                                   replace=replace)
    if not result.ok:
        await show(interaction, refusal(result, locale))
        return False
    service.remember(interaction.guild_id, interaction.user.id, result.native)
    await show(interaction, build_plan(result.native, locale))
    return True


# --------------------------------------------------------------------------- #
# Progress and result
# --------------------------------------------------------------------------- #

def applied(report: Dict[str, Any], locale: str) -> str:
    """``3 roles · 6 channels``: everything that was done, in one line."""
    return " · ".join(amount(element, sum(kinds.values()), locale)
                      for element, kinds in (report.get("done") or {}).items() if sum(kinds.values()))


def failure_lines(report: Dict[str, Any], locale: str, limit: int = 5) -> List[str]:
    failed = report.get("failed") or []
    lines = []
    for element, name, reason in failed[:limit]:
        why = _tc(f"failures.{reason}", locale)
        if not element:
            lines.append(why)
        elif name == "order":
            lines.append(f"{_tc('plan.order', locale)} ({element_name(element, locale)}) — {why}")
        else:
            lines.append(f"{_tick(item_name(element, name, locale)[:60])} — {why}")
    left = int(report.get("failed_total") or len(failed)) - min(len(failed), limit)
    if left > 0:
        lines.append(_tc("plan.more", locale, count=left))
    return lines


_STATUS = {"done": (DONE, "success"), "partial": (WARNING, "warning"),
           "failed": (ERROR, "error"), "interrupted": (WARNING, "warning")}


def _result_texts(status: str, report: Dict[str, Any], safety_code: Optional[str],
                  locale: str) -> List[str]:
    texts = [applied(report, locale), "\n".join(failure_lines(report, locale))]
    if safety_code:
        texts.append(f"-# {_tc('result.safety', locale, code=_tick(codes.pretty(safety_code)))}")
    return [text for text in texts if text]


def build_progress(restorer: Restorer) -> ui.LayoutView:
    """The card during the restoration, then its result."""
    locale, status = restorer.locale, restorer.status
    safety = restorer.safety["code"] if restorer.safety else None
    if status == "running":
        total = max(restorer.total, 1)
        filled = min(20, 20 * restorer.count // total)
        step = _tc("step.safety", locale) if restorer.step == "safety" else element_name(
            restorer.step, locale)
        return _view(_box(
            f"### {LOADING} {_tc('step.title', locale)}\n"
            f"`{'█' * filled}{'░' * (20 - filled)}`\n{step} · {restorer.count}/{restorer.total}",
            f"-# {_tc('step.hint', locale)}"))
    icon, color = _STATUS[status]
    texts = _result_texts(status, restorer.report, safety, locale)
    return _view(_box(f"### {icon} {_tc(f'result.{status}', locale)}\n"
                      f"{_tc(f'result.{status}_text', locale)}", *texts, color=color))


def result_content(status: str, report: Dict[str, Any], safety_code: Optional[str], locale: str, *,
                   server: str):
    """The same result as a notification: ``(content, variables)``."""
    from notifications.models import NotificationContent
    icon, color = _STATUS[status]
    texts = _result_texts(status, report, safety_code, locale)
    return NotificationContent(
        title=_tc(f"result.{status}", locale), icon=icon, accent_color=COLORS[color],
        body=f"{_tc('result.server', locale, server='{server}')}\n"
             f"{_tc(f'result.{status}_text', locale)}\n\n{{details}}",
        template_id=f"backups.{status}"), {
            "server": discord.utils.escape_markdown(server), "details": "\n\n".join(texts)[:3000]}


# --------------------------------------------------------------------------- #
# Discord template of the server
# --------------------------------------------------------------------------- #

def build_template(current: Optional[Dict[str, Any]], locale: str) -> ui.LayoutView:
    if current is None:
        box = _box(f"### {LINK} {_tc('template.title', locale)}\n{_tc('template.none', locale)}",
                   f"-# {_tc('template.public', locale)}")
        box.add_item(ui.ActionRow(TemplateButton("publish", label=_tc("template.create", locale))))
        return _view(box)
    title = f"### {LINK} {discord.utils.escape_markdown(current['name'])}"
    if current.get("description"):
        title += f"\n{discord.utils.escape_markdown(current['description'])}"
    outdated = bool(current.get("is_dirty"))
    box = _box(title, f"{TEMPLATE_URL}{current['code']}\n-# "
               + _tc("template.dirty" if outdated else "template.fresh", locale)
               + f" · {_tc('template.uses', locale, count=current.get('usage_count') or 0)}",
               f"-# {_tc('template.public', locale)}")
    box.add_item(ui.ActionRow(
        # Only calls for attention when there is something to update.
        TemplateButton("publish", label=_tc("template.sync", locale), disabled=not outdated),
        TemplateButton("edit", label=_tc("template.edit", locale)),
        TemplateButton("delete", label=_tc("template.delete", locale))))
    return _view(box)


# --------------------------------------------------------------------------- #
# Modals
# --------------------------------------------------------------------------- #

def _checkboxes(elements: Iterable[str], locale: str) -> ui.CheckboxGroup:
    elements = list(elements)
    return ui.CheckboxGroup(min_values=1, max_values=len(elements), options=[
        discord.CheckboxGroupOption(label=element_name(e, locale)[:100], value=e, default=True)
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
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await run_interaction(interaction, "backups.create", name=self.name.value or None,
                                       elements=list(self.elements.values))
        view = refusal(result, locale) if not result.ok else build_card(
            result.native["source"], locale, guild_id=interaction.guild_id,
            owner=interaction.user.id == interaction.guild.owner_id,
            created=result.native["left_out"], link=result.native["template"])
        await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=_NO_PING)


class RestoreModal(BaseModal):
    """What to restore, and how."""

    def __init__(self, bot, ref: str, elements: List[str], locale: str):
        super().__init__(title=_tc("restore_modal.title", locale)[:45])
        self.bot, self.ref, self.locale = bot, ref, locale
        self.elements = _checkboxes(elements, locale)
        self.mode = ui.RadioGroup(options=[
            discord.RadioGroupOption(label=_tc("mode.add", locale)[:100], value="add", default=True,
                                     description=_tc("mode.add_hint", locale)[:100]),
            discord.RadioGroupOption(label=_tc("mode.replace", locale)[:100], value="replace",
                                     description=_tc("mode.replace_hint", locale)[:100])])
        self.add_item(ui.Label(
            text=_tc("restore_modal.elements", locale)[:45], component=self.elements,
            description=_tc("create_modal.elements_hint", locale)[:100]
            if el.MODULES in elements else None))
        self.add_item(ui.Label(text=_tc("mode.label", locale)[:45], component=self.mode))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await show(interaction, loading(self.locale, "plan"))
        await preview(interaction, self.ref, list(self.elements.values),
                      self.mode.value == "replace", self.locale)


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
        if self.name.value.strip() == interaction.guild.name.strip():
            await show(interaction, loading(locale, "check"))

        async def progress(restorer: Restorer) -> None:
            await show(interaction, build_progress(restorer))

        result = await run_interaction(
            interaction, "backups.restore", extras={"progress": progress},
            code=prepared.source.ref, elements=prepared.elements, replace=prepared.replace,
            confirm_name=self.name.value, digest=prepared.plan.digest)
        if result.ok:
            return                                   # the restoration updates the card itself
        if result.reason_code == "backup_changed":
            await preview(interaction, prepared.source.ref, prepared.elements, prepared.replace, locale)
        elif result.reason_code != "backup_wrong_name":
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

class BackupCardView(BaseView):
    """Registers every control of the backup cards (all dynamic items)."""

    __persistent__ = True

    def __init__(self):
        super().__init__()

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(BackupButton, ApplyButton, BackupPick, TemplateButton)


_ICONS = {"restore": UNDO, "delete": DELETE_ICON, "purge": DELETE_ICON}


class BackupButton(
    ui.DynamicItem[ui.Button],
    template=rf"moddy:backup:(?P<action>restore|delete|purge):(?P<ref>{codes.REF_PATTERN})"
             r":(?P<mask>[0-9]+)",
):
    """``restore`` opens the choices, ``delete`` asks, ``purge`` deletes."""

    def __init__(self, action: str, ref: str, mask: int, *, label: str = "-", disabled: bool = False,
                 style: Optional[discord.ButtonStyle] = None, icon: Optional[str] = None):
        styles = {"restore": discord.ButtonStyle.primary, "delete": discord.ButtonStyle.secondary,
                  "purge": discord.ButtonStyle.danger}
        super().__init__(ui.Button(
            label=label, disabled=disabled, style=style or styles[action],
            emoji=discord.PartialEmoji.from_str(icon or _ICONS[action]),
            custom_id=f"moddy:backup:{action}:{ref}:{mask}"))
        self.action, self.ref, self.mask = action, ref, mask

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], match["ref"], int(match["mask"]))

    async def callback(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        if self.action == "restore":
            if interaction.user.id != interaction.guild.owner_id:
                await interaction.response.send_message(ephemeral=True, view=build_error_card(
                    _tc("refused", locale), t("actions.reasons.backup_owner_only", locale=locale),
                    severity="warning"))
                return
            await interaction.response.send_modal(RestoreModal(
                interaction.client, self.ref, el.from_mask(self.mask), locale))
            return
        await interaction.response.defer()
        if self.action == "delete":
            await show(interaction, build_delete(self.ref, self.mask, locale))
            return
        result = await run_interaction(interaction, "backups.delete", code=self.ref)
        await show(interaction, deleted(result.native, locale) if result.ok
                   else refusal(result, locale))


def build_delete(ref: str, mask: int, locale: str, name: Optional[str] = None) -> ui.LayoutView:
    box = _box(f"### {DELETE_ICON} {_tc('delete.title', locale)}"
               + (f"\n**{discord.utils.escape_markdown(name)}**" if name else ""),
               _tc("delete.text", locale), color="error")
    box.add_item(ui.ActionRow(BackupButton("purge", ref, mask, label=_tc("buttons.purge", locale))))
    return _view(box)


def deleted(row: Dict[str, Any], locale: str) -> ui.LayoutView:
    return _view(_box(f"### {DONE} {_tc('delete.done', locale)}\n"
                      + _tc("delete.done_text", locale, name=_tick(row["name"])), color="success"))


class ApplyButton(
    ui.DynamicItem[ui.Button],
    template=rf"moddy:backup:apply:(?P<ref>{codes.REF_PATTERN}):(?P<mask>[0-9]+)"
             r":(?P<replace>[01]):(?P<digest>[0-9a-f]{16})",
):
    def __init__(self, ref: str, mask: int, replace: bool, digest: str, *, label: str = "-",
                 style: discord.ButtonStyle = discord.ButtonStyle.danger):
        super().__init__(ui.Button(
            label=label, style=style, emoji=discord.PartialEmoji.from_str(UNDO),
            custom_id=f"moddy:backup:apply:{ref}:{mask}:{int(replace)}:{digest}"))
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
        # An old card (or a restart): show today's plan first, then confirm that one.
        await interaction.response.defer()
        if await preview(interaction, self.ref, el.from_mask(self.mask), self.replace, locale):
            await interaction.followup.send(ephemeral=True, view=build_error_card(
                _tc("refreshed", locale), _tc("refreshed_text", locale), severity="info"))


class BackupPick(ui.DynamicItem[ui.Select], template=r"moddy:backup:pick"):
    """The list's menu: opens one backup."""

    def __init__(self, rows: Iterable[Dict[str, Any]] = (), locale: str = "en-US"):
        options = [discord.SelectOption(
            label=row["name"][:100], value=ref_of(row),
            description=f"{row['created_at']:%Y-%m-%d %H:%M} UTC")
            for row in rows] or [discord.SelectOption(label="-")]
        super().__init__(ui.Select(custom_id="moddy:backup:pick", options=options,
                                   placeholder=_tc("list.pick", locale)[:150]))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await send_card(interaction, self.item.values[0], locale)


class TemplateButton(ui.DynamicItem[ui.Button],
                     template=r"moddy:backup:template:(?P<action>publish|edit|delete)"):
    """The Discord template of the server: create / synchronise, describe, delete it."""

    def __init__(self, action: str, *, label: str = "-", disabled: bool = False):
        publish = action == "publish"
        super().__init__(ui.Button(
            label=label, disabled=disabled, custom_id=f"moddy:backup:template:{action}",
            emoji=discord.PartialEmoji.from_str(
                {"publish": SYNC, "edit": EDIT, "delete": DELETE_ICON}[action]),
            style=discord.ButtonStyle.primary if publish else discord.ButtonStyle.secondary))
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
            except BackupError:
                why = _tc("template.error_permission", locale)
            except (discord.HTTPException, asyncio.TimeoutError):
                why = t("actions.reasons.backup_unavailable", locale=locale)
            if current is None:
                await interaction.response.send_message(view=build_error_card(
                    _tc("refused", locale), why, severity="warning"), ephemeral=True)
                return
            await interaction.response.send_modal(
                TemplateModal(interaction.client, locale, current))
            return
        await interaction.response.defer()
        result = await run_interaction(interaction, f"backups.template_{self.action}")
        if not result.ok:
            await refuse(interaction, result, locale)
        elif self.action == "delete":
            await show(interaction, build_template(None, locale))
        else:
            await show(interaction, build_template(result.native, locale))


async def send_card(interaction: discord.Interaction, text: str, locale: str) -> None:
    """Answer a deferred interaction with the card of the backup ``text`` names."""
    result = await run_interaction(interaction, "backups.show", code=text)
    view = refusal(result, locale) if not result.ok else build_card(
        result.native, locale, guild_id=interaction.guild_id,
        owner=interaction.user.id == interaction.guild.owner_id)
    await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=_NO_PING)
