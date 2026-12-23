"""What people see of the mass actions (docs/features/MASS_ACTIONS.md).

A private preview (who is concerned, who is left out, one button that says what
it will do), then one public message in the channel: the live checklist of
docs/guides/STEP_CHECKLIST.md with a Stop button, which becomes the result.
Everything about an action is drawn from its row, so the message is the same
before and after a restart.
"""

from __future__ import annotations

import logging
import re
import time
from typing import List, Optional, Tuple

import discord
from discord import ui

from actions.adapters.slash import result_view, run_interaction
from cogs.error_handler import BaseModal, BaseView
from config import COLORS
from massactions.core import ADD_ROLE, BAN, KICK, KINDS, LIST, ROLE_KINDS, UNBAN_ALL
from utils import step_icons
from utils.emojis import DONE, INFO, LEGAL, LOGOUT, ROLE, WARNING
from utils.i18n import i18n, t
from utils.tool_card import format_number, heading, inline

logger = logging.getLogger("moddy.utils.mass_action_views")

NO_PING = discord.AllowedMentions.none()
ICONS = {"add_role": ROLE, "remove_role": ROLE, "unban_all": LEGAL, "ban": LEGAL, "kick": LOGOUT}

#: A long action is shown in this many equal parts, so there is always a step
#: that gets done. Below :data:`SPLIT_FROM` one step is enough.
PARTS = 5
SPLIT_FROM = 100

#: Permissions that make a role worth a second look before giving it to many.
SENSITIVE = ("administrator", "manage_guild", "manage_roles", "manage_channels",
             "manage_webhooks", "manage_messages", "ban_members", "kick_members",
             "moderate_members", "mention_everyone")


def _tm(key: str, locale: str, **values) -> str:
    return t(f"commands.mass.{key}", locale=locale, **values)


def _count(key: str, count: int, locale: str, **values) -> str:
    return _tm(f"{key}.{'one' if count == 1 else 'other'}", locale,
               count=format_number(count, locale), **values)


def _box(*texts: str, color: Optional[str] = "primary") -> ui.Container:
    box = ui.Container(accent_colour=discord.Colour(COLORS[color]) if color else None)
    for text in texts:
        if text:
            box.add_item(ui.TextDisplay(text))
    return box


def _view(box: ui.Container, *buttons: ui.Item) -> BaseView:
    view = MassActionView()
    view.add_item(box)
    if buttons:
        view.add_item(ui.ActionRow(*buttons))
    return view


def build_loading(locale: str, seen: int = 0, total: int = 0) -> ui.LayoutView:
    """While the targets are worked out: a few seconds, more on a huge server."""
    label = _tm("loading", locale)
    if seen:
        label += f" · {format_number(seen, locale)}"
        if total:
            label += f"/{format_number(max(seen, total), locale)}"
    return _view(_box(step_icons.step_line("active", label), color=None))


# --------------------------------------------------------------------------- #
# Preview
# --------------------------------------------------------------------------- #

def _target_line(target: Optional[str], filter_role_id: Optional[int], locale: str) -> str:
    if target is None:
        return ""
    return _tm(f"targets.{target}", locale, role=f"<@&{filter_role_id}>")


def build_preview(plan, locale: str, *, role=None) -> ui.LayoutView:
    kind, total, counts = plan.kind, len(plan.ids), plan.counts
    mention = f"<@&{plan.role_id}>"
    if total:
        head = _count(f"preview.{kind}", total, locale, role=mention)
    else:
        head = _tm("nothing", locale)

    facts: List[Tuple[str, str]] = []
    if plan.target:
        facts.append(("target", _target_line(plan.target, plan.filter_role_id, locale)))
    if counts.unchanged:
        facts.append(("already" if kind == ADD_ROLE else "without",
                      inline(format_number(counts.unchanged, locale))))
    for key in ("protected", "outside", "unknown"):
        if getattr(counts, key):
            facts.append((key, inline(format_number(getattr(counts, key), locale))))
    if counts.unreadable:
        shown = ", ".join(inline(text[:30]) for text in counts.unreadable[:5])
        left = len(counts.unreadable) - 5
        facts.append(("unreadable", shown + (f" {_tm('more', locale, count=left)}" if left > 0 else "")))
    if plan.reason:
        facts.append(("reason", discord.utils.escape_markdown(plan.reason)))
    quote = "\n".join(f"> **{_tm(f'facts.{key}', locale)}** {value}" for key, value in facts)

    notes: List[str] = []
    if total and kind == ADD_ROLE and role is not None and any(
            getattr(role.permissions, key, False) for key in SENSITIVE):
        notes.append(f"{WARNING} {_tm('notes.sensitive', locale)}")
    if total and kind == UNBAN_ALL:
        notes.append(f"{WARNING} {_tm('notes.unban_all', locale)}")
    if counts.protected:
        notes.append(f"-# {_tm('notes.protected_role' if kind in ROLE_KINDS else 'notes.protected', locale)}")
    if total and kind in (BAN, KICK):
        notes.append(f"-# {_tm('notes.no_dm', locale)}")
    if total >= SPLIT_FROM:
        notes.append(f"-# {_tm('notes.long', locale)}")

    icon = ICONS[kind] if total else INFO
    box = _box(f"### {icon} {_tm(f'title.{kind}', locale)}\n{head}", quote, "\n".join(notes),
               color="primary" if kind in ROLE_KINDS or not total else "error")
    if not total:
        return _view(box)
    return _view(box, StartButton(kind, plan.token,
                                  _count(f"button.{kind}", total, locale)),
                 DropButton(plan.token, _tm("cancel", locale)))


# --------------------------------------------------------------------------- #
# Progress and result
# --------------------------------------------------------------------------- #

def _parts(total: int) -> List[Tuple[int, int]]:
    """``(start, end)`` of each step of the checklist."""
    size = total if total < SPLIT_FROM else -(-total // PARTS)
    return [(start, min(start + size, total)) for start in range(0, total, size)]


def _checklist(job, locale: str) -> str:
    unit = "bans" if job.kind == UNBAN_ALL else "members"
    number = lambda value: format_number(value, locale)  # noqa: E731
    lines = [step_icons.step_line(
        "done", f"{_tm(f'step.list_{unit}', locale)} · {number(job.total)}")]
    parts = _parts(job.total)
    for start, end in parts:
        label = (_tm(f"step.{job.kind}", locale) if len(parts) == 1 else
                 _tm(f"step.part_{unit}", locale, first=number(start + 1), last=number(end)))
        here = max(0, min(job.position, end) - start)
        if here == end - start:
            lines.append(step_icons.step_line("done", f"{label} · {number(here)}"
                                              if len(parts) == 1 else label))
        elif job.finished or here == 0 and job.position < start:
            state = "failed" if job.stop_code and job.position >= start else "todo"
            lines.append(step_icons.step_line(state, label if not here else
                                              f"{label} · {number(here)}/{number(end - start)}"))
        else:
            lines.append(step_icons.step_line(
                "active", f"{label} · {number(here)}/{number(end - start)}"))
    return "\n".join(lines)


def _leftovers(job, locale: str) -> List[str]:
    lines = []
    if job.failed:
        names = ", ".join(f"<@{member_id}>" for member_id in job.failed_ids)
        left = job.failed - len(job.failed_ids)
        if left > 0:
            names += f" {_tm('more', locale, count=format_number(left, locale))}"
        lines.append(f"-# {_tm('failed', locale)} {names}")
    if job.skipped:
        lines.append(f"-# {_count(f'skipped.{job.kind}', job.skipped, locale)}")
    return lines


def _outcome(job) -> Tuple[str, str, str]:
    """``(key, icon, colour)`` of a finished action."""
    if job.stop_code:
        return "interrupted", WARNING, "error"
    if job.position < job.total:
        return "stopped", "", "warning"     # no icon clearly fits
    if job.failed:
        return "partial", WARNING, "warning"
    return "done", DONE, "success"


def build_progress(job, locale: str) -> ui.LayoutView:
    """The checklist while it runs, then the same one with its result."""
    role = f"<@&{job.role_id}>"
    by = _tm("by", locale, moderator=f"<@{job.actor_id}>")
    if not job.finished:
        hint = [by]
        if job.cancelled_by:
            hint.append(_tm("stopping", locale))
        elif job.eta is not None:
            hint.append(_tm("eta", locale, when=discord.utils.format_dt(job.eta, "R")))
        texts = [f"### {_tm(f'running.{job.kind}', locale, role=role)}", _checklist(job, locale),
                 "\n".join([*_leftovers(job, locale), f"-# {' · '.join(hint)}"])]
        return _view(_box(*texts, color=None),
                     StopButton(job.id, _tm("stopping_button" if job.cancelled_by else "stop",
                                            locale), disabled=bool(job.cancelled_by)))

    key, icon, color = _outcome(job)
    texts = [f"{heading(icon, _tm(f'outcome.{key}', locale))}\n"
             f"{_count(f'result.{job.kind}', job.done, locale, role=role)}"]
    if key == "interrupted":
        texts[0] += f"\n{_tm(f'stopped.{job.stop_code}', locale)}"
    elif key == "stopped":
        texts[0] += f"\n{_tm('stopped_by', locale, moderator=f'<@{job.cancelled_by}>')}"
    texts += [_checklist(job, locale), "\n".join([*_leftovers(job, locale), f"-# {by}"])]
    return _view(_box(*texts, color=color))


def build_notice(job, locale: str) -> ui.LayoutView:
    """Sent under the message when a long action ends (an edit notifies nobody)."""
    key, icon, color = _outcome(job)
    return _view(_box(f"{icon} <@{job.actor_id}> **{_tm(f'outcome.{key}', locale)}** · ".lstrip() +
                      f"{_count(f'result.{job.kind}', job.done, locale, role=f'<@&{job.role_id}>')}",
                      color=color))


# --------------------------------------------------------------------------- #
# Flow
# --------------------------------------------------------------------------- #

async def prepare(interaction: discord.Interaction, kind: str, **params) -> None:
    """Work out the targets, then show the preview. The interaction is deferred."""
    locale = i18n.get_user_locale(interaction)
    await step_icons.load(interaction.client)
    await interaction.edit_original_response(view=build_loading(locale))
    shown = time.monotonic()

    async def on_progress(seen: int, total: int) -> None:
        nonlocal shown
        if time.monotonic() - shown < 4:
            return
        shown = time.monotonic()
        try:
            await interaction.edit_original_response(view=build_loading(locale, seen, total))
        except discord.HTTPException as exc:
            logger.debug("Progress not shown: %s", exc)

    result = await run_interaction(interaction, "mass.preview", kind=kind,
                                   extras={"on_progress": on_progress}, **params)
    if result.ok:
        plan = result.native
        role = interaction.guild.get_role(plan.role_id) if plan.role_id else None
        view = build_preview(plan, locale, role=role)
    else:
        view = result_view(result, locale)
    await interaction.edit_original_response(view=view, allowed_mentions=NO_PING)


class MembersModal(BaseModal):
    """The list, when it was not given in the command: picked and / or pasted."""

    def __init__(self, bot, kind: str, locale: str, *, role_id: Optional[int] = None,
                 reason: Optional[str] = None):
        super().__init__(title=_tm(f"title.{kind}", locale)[:45])
        self.bot, self.kind, self.role_id, self.reason = bot, kind, role_id, reason
        self.picked = ui.UserSelect(min_values=0, max_values=25, required=False)
        self.pasted = ui.TextInput(style=discord.TextStyle.paragraph, required=False,
                                   max_length=4000,
                                   placeholder=_tm("modal.pasted_placeholder", locale)[:100])
        self.add_item(ui.Label(text=_tm("modal.picked", locale)[:45],
                               description=_tm("modal.picked_hint", locale)[:100],
                               component=self.picked))
        self.add_item(ui.Label(text=_tm("modal.pasted", locale)[:45],
                               description=_tm("modal.pasted_hint", locale)[:100],
                               component=self.pasted))
        self.why = None
        if kind in (BAN, KICK):
            self.why = ui.TextInput(required=False, max_length=300, default=reason)
            self.add_item(ui.Label(text=_tm("modal.reason", locale)[:45],
                                   description=_tm("modal.reason_hint", locale)[:100],
                                   component=self.why))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        reason = self.why.value.strip() if self.why is not None else self.reason
        await prepare(interaction, self.kind, target=LIST, role_id=self.role_id,
                      members=self.pasted.value or None,
                      member_ids=[user.id for user in self.picked.values],
                      reason=reason or None)


class StartButton(ui.DynamicItem[ui.Button],
                  template=r"moddy:mass:start:(?P<kind>[a-z_]+):(?P<plan>[0-9a-f]{12})"):
    """Starts what the preview found. Only its author, checked by the action."""

    def __init__(self, kind: str = "ban", plan: str = "0" * 12, label: str = "…"):
        super().__init__(ui.Button(
            label=label[:80],
            style=(discord.ButtonStyle.primary if kind in ROLE_KINDS else
                   discord.ButtonStyle.danger),
            custom_id=f"moddy:mass:start:{kind}:{plan}"))
        self.kind, self.plan = kind, plan

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["kind"], match["plan"])

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        locale = i18n.get_user_locale(interaction)
        if self.kind not in KINDS:
            return
        from utils.guild_language import guild_locale
        server = await guild_locale(interaction.client, interaction.guild)
        await step_icons.load(interaction.client)

        async def post(job):
            return await interaction.channel.send(view=build_progress(job, server),
                                                  allowed_mentions=NO_PING)

        result = await run_interaction(interaction, f"mass.{self.kind}", plan=self.plan,
                                       extras={"post": post})
        if result.ok:
            await interaction.delete_original_response()    # the public message takes over
        else:
            await interaction.edit_original_response(view=result_view(result, locale))


class DropButton(ui.DynamicItem[ui.Button],
                 template=r"moddy:mass:drop:(?P<plan>[0-9a-f]{12})"):
    """Closes a preview: nothing was done."""

    def __init__(self, plan: str = "0" * 12, label: str = "…"):
        super().__init__(ui.Button(label=label, style=discord.ButtonStyle.secondary,
                                   custom_id=f"moddy:mass:drop:{plan}"))
        self.plan = plan

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["plan"])

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        interaction.client.mass_actions.plans.pop(self.plan)
        await interaction.delete_original_response()


class StopButton(ui.DynamicItem[ui.Button], template=r"moddy:mass:stop:(?P<id>[0-9]+)"):
    """Stops an action: anyone who could have started it (checked by the action)."""

    def __init__(self, action_id: int = 0, label: str = "…", *, disabled: bool = False):
        super().__init__(ui.Button(label=label, style=discord.ButtonStyle.danger,
                                   disabled=disabled, custom_id=f"moddy:mass:stop:{action_id}"))
        self.action_id = action_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        result = await run_interaction(interaction, "mass.stop", mass_action=self.action_id)
        if not result.ok:
            await interaction.followup.send(
                view=result_view(result, i18n.get_user_locale(interaction)), ephemeral=True)
            return
        if result.native.finished:
            return      # its result is already on the message
        from utils.guild_language import guild_locale
        server = await guild_locale(interaction.client, interaction.guild)
        await interaction.edit_original_response(view=build_progress(result.native, server),
                                                 allowed_mentions=NO_PING)


class MassActionView(BaseView):
    """Every message above. Persistent through its buttons."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(StartButton, DropButton, StopButton)


__all__ = ["build_loading", "build_preview", "build_progress", "build_notice", "prepare",
           "MembersModal", "MassActionView", "StartButton", "DropButton", "StopButton"]
