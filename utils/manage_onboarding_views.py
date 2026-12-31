"""Cards of what follows a move from Manage (``services/manage_onboarding_service.py``).

Confidential until 2027-01-01. The arrival message, quick setup ("Configuration
rapide"), "Voir mes modules", the recaps and the proposals.

Every button and select is a ``DynamicItem`` carrying the server id, so it
works from the DM as well as on the server, weeks later and after a restart.
Manage Server is checked again on every click, against that server.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord import ui

import config
from cogs.error_handler import BaseView
from config import COLORS
from core.managemigration import onboarding as rules
from notifications.models import NotificationContent
from utils.emojis import (
    BACK, DONE, MODDY_SQUARE_MIN, REFRESH, SAVE, SETTINGS, WARNING,
)
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.manage_onboarding.views")

ACCENT = 0x3661FF
_CID = "moddy:manageonb"


def tr(key: str, locale: str, **values) -> str:
    return t(f"manage_onboarding.{key}", locale=locale, **values)


def manage_name(key: str, locale: str) -> str:
    """Display name of a Manage module (locales owned by the migration)."""
    path = f"manage_migration.modules.{key}"
    name = t(path, locale=locale)
    return key if name == f"[{path}]" else name


def module_name(module_id: str, locale: str) -> str:
    return t(f"modules.{module_id}.name", locale=locale)


def module_emoji(module_id: str) -> str:
    from modules.configs._common import _static_module_class
    return getattr(_static_module_class(module_id), "MODULE_EMOJI", "") or ""


def server_link(guild_id: int, name: str) -> str:
    """A server named in a text: bold, and a link that opens it."""
    label = discord.utils.escape_markdown(name).replace("[", "\\[").replace("]", "\\]")
    return f"[**{label}**](https://discord.com/channels/{guild_id})"


def _title(text: str, icon: str = "") -> ui.TextDisplay:
    return ui.TextDisplay(f"### {icon} {text}" if icon else f"### {text}")


def _short(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "\u2026"


def card(title: str, *texts: str, icon: str = "", color: int = ACCENT,
         rows: Tuple[List[ui.Item], ...] = ()) -> BaseView:
    """One container, then the button / select rows under it."""
    view = BaseView()
    box = ui.Container(_title(title, icon), accent_colour=discord.Colour(color))
    for text in texts:
        if text:
            box.add_item(ui.TextDisplay(text))
    view.add_item(box)
    for items in rows:
        if items:
            view.add_item(ui.ActionRow(*items))
    return view


def _link(label: str, url: str) -> ui.Button:
    return ui.Button(label=_short(label), style=discord.ButtonStyle.link, url=url)


# --------------------------------------------------------------------------- #
# The arrival message
# --------------------------------------------------------------------------- #

def arrival_content(plan: rules.Arrival, locale: str, *, guild_id: int, server: str,
                    name: str, badge: str, recovered: bool = False,
                    note: str = "") -> Tuple[NotificationContent, Dict[str, str]]:
    """``(uniform content, variables)``; names and values stay out of the template.
    ``recovered``: an earlier attempt had failed. ``note``: a few words of the team."""
    variables = {"server": server_link(guild_id, server), "name": name,
                 "badge": badge, "config": config.command_label("config")}
    keep = {key: "{%s}" % key for key in variables}
    failed = plan.variant == rules.FAILURE

    def line(key: str, **values) -> str:
        return tr(f"arrival.{key}", locale, **keep, **values)

    def names(keys: List[str]) -> str:
        return ", ".join(manage_name(k, locale) for k in keys)

    blocks = [line("hello")]
    if recovered and not failed:
        blocks.append(line("recovered"))
    if note:
        variables["note"] = note
        blocks.append("{note}")
    if failed:
        blocks += [line("failed_body"), line("failed_help")]
    elif plan.variant == rules.WITHOUT:
        blocks += [line("without_intro"), line("without_choose"), line("closing")]
    elif plan.variant == rules.WITH:
        blocks += [line("with_intro") + "\n" + "\n".join(
            f"* {manage_name(k, locale)}" for k in plan.done),
            line("with_config"), line("with_more"), line("closing")]
    else:
        blocks += [line("thanks_only"), line("without_choose"), line("closing")]
    if not failed:
        # The conditional lines, right before "L'équipe".
        if plan.later:
            blocks.append(line("later", modules=names(plan.later)))
        if plan.not_taken:
            blocks.append(line("not_taken", modules=names(plan.not_taken)))
        if plan.set_up:
            blocks.append(line("set_up", modules=names(plan.set_up)))
        if plan.kept:
            blocks.append(line("to_choose", modules=names(plan.kept)))
        if plan.failed:
            blocks.append(line("to_retry", modules=names(plan.failed)))
    blocks.append(line("signature"))

    support = {"label": t("support.links.support", locale=locale), "url": config.SUPPORT_URL}
    content = NotificationContent(
        title=tr("arrival.title_failed" if failed else "arrival.title", locale),
        body="\n\n".join(blocks),
        icon=WARNING if failed else MODDY_SQUARE_MIN,
        accent_color=COLORS["warning"] if failed else ACCENT,
        links=[support],
        template_id=f"manage_onboarding.arrival.{plan.variant}",
    )
    return content, variables


def arrival_view(plan: rules.Arrival, content: NotificationContent,
                 variables: Dict[str, str], guild_id: int, locale: str) -> BaseView:
    from utils.support_request_views import ConfigHelpButton

    rendered = content.render(variables)
    support = _link(t("support.links.support", locale=locale), config.SUPPORT_URL)
    if plan.variant == rules.FAILURE:
        rows: Tuple[List[ui.Item], ...] = ([RetryButton(guild_id, locale=locale), support],)
    else:
        # The buttons of the usual welcome (utils/install_welcome.py), "Configure it
        # for me" included: no second setup button next to it.
        actions: List[ui.Item] = [ConfigHelpButton(guild_id=guild_id, locale=locale)]
        if plan.variant == rules.WITH:
            actions.append(ModulesButton(guild_id, locale=locale))
        if plan.failed:
            actions.append(RetryButton(guild_id, locale=locale))
        links: List[ui.Item] = [
            _link(t("support.links.dashboard", locale=locale), config.DASHBOARD_URL), support,
            _link(t("support.links.docs", locale=locale), config.DOCS_URL)]
        # Five buttons at most per row.
        rows = (actions + links,) if len(actions) + len(links) <= 5 else (actions, links)
    return card(rendered.title, rendered.body, icon=content.icon,
                color=content.accent_color, rows=rows)


# --------------------------------------------------------------------------- #
# Recap and proposals
# --------------------------------------------------------------------------- #

def recap_content(days: int, numbers: Dict[str, int], locale: str, *,
                  guild_id: int, server: str) -> Tuple[NotificationContent, Dict[str, str]]:
    variables = {"server": server_link(guild_id, server), "days": str(days)}
    variables.update({key: str(value) for key, value in numbers.items()})
    lines = [tr(f"recap.{key}", locale, count="{%s}" % key)
             for key, value in numbers.items() if value]
    body = tr("recap.intro", locale, server="{server}", days="{days}") + "\n" + "\n".join(lines)
    return NotificationContent(
        title=tr("recap.title", locale, days="{days}"), body=body,
        accent_color=ACCENT, template_id="manage_onboarding.recap"), variables


def recap_view(content: NotificationContent, variables: Dict[str, str], guild_id: int,
               locale: str) -> BaseView:
    rendered = content.render(variables)
    return card(rendered.title, rendered.body, icon=content.icon,
                rows=([ModulesButton(guild_id, locale=locale)],))


def proposal_content(module_id: str, locale: str, *,
                     guild_id: int, server: str) -> Tuple[NotificationContent, Dict[str, str]]:
    return NotificationContent(
        title=tr(f"proposal.{module_id}.title", locale),
        body=tr(f"proposal.{module_id}.body", locale, server="{server}"),
        icon=module_emoji(module_id), accent_color=ACCENT,
        template_id=f"manage_onboarding.proposal.{module_id}",
    ), {"server": server_link(guild_id, server)}


def proposal_view(module_id: str, content: NotificationContent,
                  variables: Dict[str, str], guild_id: int, locale: str) -> BaseView:
    rendered = content.render(variables)
    return card(rendered.title, rendered.body, icon=content.icon,
                rows=([StepButton(guild_id, rules.SINGLE + module_id, 0, locale=locale,
                                  label="see", style=discord.ButtonStyle.primary),
                       RefuseButton(guild_id, module_id, locale=locale)],))


# --------------------------------------------------------------------------- #
# Quick setup screens (pure: they only draw what they are given)
# --------------------------------------------------------------------------- #

def backup_screen(guild_id: int, server: str, locale: str) -> BaseView:
    return card(tr("backup.title", locale),
                tr("backup.body", locale, server=server_link(guild_id, server)),
                icon=SAVE,
                rows=([BackupButton(guild_id, locale=locale),
                       TypesButton(guild_id, locale=locale)],))


def types_screen(guild_id: int, locale: str, *, saved: Optional[str] = None) -> BaseView:
    texts = [tr("backup.done", locale, code=saved) if saved else "",
             tr("types.body", locale)]
    return card(tr("types.title", locale), *texts, icon=SETTINGS,
                rows=([TypeSelect(guild_id, locale=locale)],))


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in text.split("\n"))


def preview_text(fill: Any, locale: str, *, server: str, username: str, member: str,
                 member_count: int) -> str:
    """What the module will do, with the chosen values."""
    module_id = fill.module_id
    mention = None
    if fill.choice is not None:
        mention = f"<#{fill.choice}>" if fill.needs == "channel" else f"<@&{fill.choice}>"
    if module_id == "welcome_channel":
        if not fill.config:
            return tr("step.welcome_channel.missing", locale)
        message = fill.config["messages"][0]["message"]
        for key, value in {"{user}": member, "{server}": server, "{display_name}": username,
                           "{username}": username,
                           "{member_count}": str(member_count)}.items():
            message = message.replace(key, value)
        return (tr("step.welcome_channel.preview", locale, channel=mention)
                + "\n" + _quote(message))
    if fill.needs and fill.choice is None:
        return tr(f"step.{module_id}.missing", locale)
    values: Dict[str, Any] = {}
    if module_id in ("starboard", "logs", "automod_ai"):
        values["channel"] = mention
    elif module_id == "auto_role":
        values["role"] = mention
    elif module_id == "levels":
        sources = fill.config["sources"]
        values.update(count=len(fill.config["levels"]),
                      low=sources["message"]["min"], high=sources["message"]["max"])
    elif module_id == "economy":
        from core.economy.money import ODDIES_DAILY_GIFT
        values["gift"] = ODDIES_DAILY_GIFT
    return tr(f"step.{module_id}.preview", locale, **values)


def step_screen(guild_id: int, pack: str, index: int, fill: Any, locale: str,
                *, preview: str, has_next: bool) -> BaseView:
    """One module of a pack: what it does, what it will be, Activate."""
    module_id = fill.module_id
    config_only = module_id in rules.CONFIG_ONLY
    rows: List[List[ui.Item]] = []
    if fill.needs and fill.options:
        rows.append([ChoiceSelect(guild_id, pack, index, locale=locale, needs=fill.needs,
                                  options=fill.options, chosen=fill.choice)])
    buttons: List[ui.Item] = []
    if config_only:
        buttons.append(OpenConfigButton(guild_id, module_id, locale=locale))
    else:
        buttons.append(ActivateButton(guild_id, pack, index, fill.choice or 0, locale=locale,
                                      disabled=fill.config is None))
    if has_next:
        buttons.append(StepButton(guild_id, pack, index + 1, locale=locale, label="skip"))
    rows.append(buttons)
    texts = [tr(f"step.{module_id}.about", locale)]
    if config_only:
        texts.append(tr("step.config_only", locale, config=config.command_label("config")))
    else:
        texts.append(preview)
        if fill.needs and not fill.options:
            texts.append(tr(f"step.no_{fill.needs}", locale))
    return card(module_name(module_id, locale), *texts, icon=module_emoji(module_id),
                rows=tuple(rows))


def activated_screen(guild_id: int, pack: str, index: int, module_id: str, locale: str, *,
                     has_next: bool) -> BaseView:
    simulation = module_id == "automod_ai"
    buttons: List[ui.Item] = []
    if has_next:
        buttons.append(StepButton(guild_id, pack, index + 1, locale=locale, label="next",
                                  style=discord.ButtonStyle.primary))
    buttons.append(ModulesButton(guild_id, locale=locale))
    return card(tr("activated.title", locale),
                tr("activated.simulation" if simulation else "activated.body", locale,
                   module=module_name(module_id, locale),
                   config=config.command_label("config")),
                icon=DONE, color=COLORS["success"], rows=(buttons,))


def finished_screen(guild_id: int, locale: str) -> BaseView:
    return card(tr("finished.title", locale),
                tr("finished.body", locale, config=config.command_label("config")),
                icon=DONE, color=COLORS["success"],
                rows=([ModulesButton(guild_id, locale=locale)],))


def modules_screen(guild_id: int, server: str, statuses: Dict[str, str],
                   locale: str) -> BaseView:
    from modules.configs._common import state_label
    from modules.module_manager import STATUS_NOT_CONFIGURED

    lines = [f"* **{module_name(mid, locale)}** : {state_label(status, locale)}"
             for mid, status in statuses.items() if status != STATUS_NOT_CONFIGURED]
    body = "\n".join(lines) if lines else tr("modules.none", locale)
    return card(tr("modules.title", locale, server=server_link(guild_id, server)),
                body, tr("modules.hint", locale, config=config.command_label("config")),
                icon=SETTINGS,
                rows=([QuickSetupButton(guild_id, locale=locale),
                       _link(tr("buttons.open_server", locale),
                             f"https://discord.com/channels/{guild_id}")],))


def retry_screen(state: str, locale: str) -> BaseView:
    """After "Try again": the transfer ran, or is still running."""
    if state == "failed":
        return problem_screen(tr("retry.title_failed", locale), tr("retry.failed", locale))
    done = state == "done"
    return card(tr("retry.title", locale), tr("retry.done" if done else "retry.running", locale),
                icon=DONE if done else REFRESH,
                color=COLORS["success"] if done else ACCENT)


def problem_screen(title: str, body: str, *, rows: Tuple[List[ui.Item], ...] = ()) -> BaseView:
    return card(title, body, icon=WARNING, color=COLORS["warning"], rows=rows)


def gaps_screen(guild_id: int, pack: str, index: int, module_id: str, gaps: Any,
                bot_id: int, locale: str) -> BaseView:
    from utils.bot_permissions import format_gaps, invite_permissions_for

    buttons: List[ui.Item] = []
    if gaps.invite_keys():
        perms = invite_permissions_for(gaps.invite_keys())
        buttons.append(_link(
            t("modules.config.errors.missing_bot_perms.button", locale=locale),
            f"https://discord.com/oauth2/authorize?client_id={bot_id}"
            f"&scope=bot&permissions={perms.value}&guild_id={guild_id}"))
    buttons.append(StepButton(guild_id, pack, index, locale=locale, label="back"))
    return problem_screen(
        t("modules.config.errors.missing_bot_perms.title", locale=locale),
        t("modules.config.errors.missing_bot_perms.description", locale=locale,
          module=module_name(module_id, locale), permissions=format_gaps(gaps, locale)),
        rows=(buttons,))


# --------------------------------------------------------------------------- #
# Clicks
# --------------------------------------------------------------------------- #

def _guarded(callback):
    """Errors of a dynamic item go to the central handler."""
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as exc:  # noqa: BLE001
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, exc, self.__class__.__name__)
    return wrapper


def _in_flow(interaction: discord.Interaction) -> bool:
    """True on a quick setup screen (ephemeral): it is edited. A click on a DM
    that was sent (arrival, recap, proposal) answers beside it."""
    flags = getattr(interaction.message, "flags", None)
    return bool(getattr(flags, "ephemeral", False))


async def _show(interaction: discord.Interaction, view: ui.LayoutView) -> None:
    if _in_flow(interaction):
        await interaction.edit_original_response(view=view)
    else:
        await interaction.followup.send(view=view, ephemeral=True)


async def _refuse(interaction: discord.Interaction, key: str, locale: str) -> None:
    await interaction.followup.send(
        view=problem_screen(tr("errors.title", locale), tr(f"errors.{key}", locale)),
        ephemeral=True)


async def _gate(interaction: discord.Interaction, guild_id: int):
    """``(service, guild, member, locale)`` or None, after acknowledging."""
    from utils.members import get_or_fetch_member

    locale = i18n.get_user_locale(interaction)
    if _in_flow(interaction):
        await interaction.response.defer()
    else:
        await interaction.response.defer(ephemeral=True, thinking=True)
    service = getattr(interaction.client, "manage_onboarding", None)
    if service is None or not service.enabled:
        await _refuse(interaction, "unavailable", locale)
        return None
    guild = interaction.client.get_guild(guild_id)
    if guild is None:
        await _refuse(interaction, "not_in_server", locale)
        return None
    member = await get_or_fetch_member(guild, interaction.user.id)
    if member is None or not member.guild_permissions.manage_guild:
        await _refuse(interaction, "manage_server", locale)
        return None
    return service, guild, member, locale


async def _show_step(interaction, service, guild, member, locale, pack: str, start: int,
                     choice: Optional[int] = None) -> None:
    taken = await service.taken(guild.id)
    index = rules.next_step(pack, start, taken)
    if index is None:
        await _show(interaction, finished_screen(guild.id, locale))
        return
    module_id = rules.pack_of(pack)[index]
    fill = await service.prefill(guild, member, module_id, choice if index == start else None)
    preview = "" if module_id in rules.CONFIG_ONLY else preview_text(
        fill, locale, server=discord.utils.escape_markdown(guild.name),
        username=discord.utils.escape_markdown(member.display_name), member=member.mention,
        member_count=guild.member_count or 0)
    await _show(interaction, step_screen(
        guild.id, pack, index, fill, locale, preview=preview,
        has_next=rules.next_step(pack, index + 1, taken) is not None))


class _Button(ui.DynamicItem[ui.Button], template=r"moddy:manageonb:base:(?P<guild>\d+)"):
    """Base of the buttons; never registered itself."""

    def __init__(self, custom_id: str, label: str, *,
                 style=discord.ButtonStyle.secondary, emoji: Optional[str] = None,
                 disabled: bool = False):
        super().__init__(ui.Button(
            label=_short(label), style=style, custom_id=custom_id, disabled=disabled,
            emoji=discord.PartialEmoji.from_str(emoji) if emoji else None))


class QuickSetupButton(_Button, template=r"moddy:manageonb:quick:(?P<guild>\d+)"):
    def __init__(self, guild_id: int, *, locale: str = "en-US"):
        super().__init__(f"{_CID}:quick:{guild_id}", tr("buttons.quick", locale),
                         style=discord.ButtonStyle.primary)
        self.guild_id = guild_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["guild"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        gate = await _gate(interaction, self.guild_id)
        if gate is None:
            return
        service, guild, member, locale = gate
        # A server with nothing set up is offered a backup first (/backup is
        # for administrators).
        if (member.guild_permissions.administrator
                and not await service.has_backup(guild.id)
                and all(s == "not_configured"
                        for s in (await service.statuses(guild.id)).values())):
            await _show(interaction, backup_screen(guild.id, guild.name, locale))
            return
        await _show(interaction, types_screen(guild.id, locale))


class TypesButton(_Button, template=r"moddy:manageonb:types:(?P<guild>\d+)"):
    def __init__(self, guild_id: int, *, locale: str = "en-US"):
        super().__init__(f"{_CID}:types:{guild_id}", tr("buttons.without_backup", locale))
        self.guild_id = guild_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["guild"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        gate = await _gate(interaction, self.guild_id)
        if gate is not None:
            await _show(interaction, types_screen(self.guild_id, gate[3]))


class BackupButton(_Button, template=r"moddy:manageonb:backup:(?P<guild>\d+)"):
    def __init__(self, guild_id: int, *, locale: str = "en-US"):
        super().__init__(f"{_CID}:backup:{guild_id}", tr("buttons.backup", locale),
                         style=discord.ButtonStyle.primary, emoji=SAVE)
        self.guild_id = guild_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["guild"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        from actions import runner
        from actions.spec import ActionContext, Actor
        from core.serverbackup import code as codes

        gate = await _gate(interaction, self.guild_id)
        if gate is None:
            return
        _, guild, member, locale = gate
        ctx = ActionContext(bot=interaction.client, guild=guild, channel=None, locale=locale,
                            actor=Actor(surface="human", member=member, user_id=member.id))
        result = await runner.run("backups.create", ctx, {})
        if not result.ok:
            await _show(interaction, problem_screen(
                tr("errors.title", locale), tr("errors.backup", locale),
                rows=([TypesButton(guild.id, locale=locale)],)))
            return
        source = result.native["source"]
        await _show(interaction, types_screen(
            guild.id, locale, saved=codes.pretty(source.code)))


class TypeSelect(ui.DynamicItem[ui.Select], template=r"moddy:manageonb:type:(?P<guild>\d+)"):
    def __init__(self, guild_id: int, *, locale: str = "en-US"):
        super().__init__(ui.Select(
            custom_id=f"{_CID}:type:{guild_id}", placeholder=tr("types.placeholder", locale),
            options=[discord.SelectOption(label=tr(f"types.{kind}", locale), value=kind)
                     for kind in rules.SERVER_TYPES]))
        self.guild_id = guild_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        self = cls(int(match["guild"]))
        self.item = item        # carries the values chosen
        return self

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        kind = self.item.values[0]
        gate = await _gate(interaction, self.guild_id)
        if gate is not None:
            await _show_step(interaction, *gate, kind, 0)


class ChoiceSelect(ui.DynamicItem[ui.Select],
                   template=r"moddy:manageonb:pick:(?P<guild>\d+):(?P<pack>[a-z_-]+):(?P<index>\d+)"):
    """A channel or a role of the server, as a text select: entity selects show
    nothing of a server in a DM."""

    def __init__(self, guild_id: int, pack: str, index: int, *, locale: str = "en-US",
                 needs: str = "channel", options: Optional[List[Tuple[int, str]]] = None,
                 chosen: Optional[int] = None):
        prefix = "#" if needs == "channel" else "@"
        choices = [discord.SelectOption(label=_short(f"{prefix}{name}", 100), value=str(value),
                                        default=value == chosen)
                   for value, name in (options or [])]
        super().__init__(ui.Select(
            custom_id=f"{_CID}:pick:{guild_id}:{pack}:{index}",
            placeholder=tr(f"step.pick_{needs}", locale),
            options=choices or [discord.SelectOption(label="-", value="0")]))
        self.guild_id, self.pack, self.index = guild_id, pack, index

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        self = cls(int(match["guild"]), match["pack"], int(match["index"]))
        self.item = item
        return self

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        choice = int(self.item.values[0])
        gate = await _gate(interaction, self.guild_id)
        if gate is not None:
            await _show_step(interaction, *gate, self.pack, self.index, choice)


class StepButton(_Button,
                 template=r"moddy:manageonb:step:(?P<guild>\d+):(?P<pack>[a-z_-]+):"
                          r"(?P<index>\d+):(?P<label>[a-z]+)"):
    """Show the module at ``index`` of a pack (skip, next, back, see)."""

    def __init__(self, guild_id: int, pack: str, index: int, *, locale: str = "en-US",
                 label: str = "next", style=discord.ButtonStyle.secondary):
        super().__init__(f"{_CID}:step:{guild_id}:{pack}:{index}:{label}",
                         tr(f"buttons.{label}", locale), style=style,
                         emoji=BACK if label == "back" else None)
        self.guild_id, self.pack, self.index = guild_id, pack, index

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["guild"]), match["pack"], int(match["index"]),
                   label=match["label"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        gate = await _gate(interaction, self.guild_id)
        if gate is not None:
            await _show_step(interaction, *gate, self.pack, self.index)


class ActivateButton(_Button,
                     template=r"moddy:manageonb:on:(?P<guild>\d+):(?P<pack>[a-z_-]+):"
                              r"(?P<index>\d+):(?P<choice>\d+)"):
    def __init__(self, guild_id: int, pack: str, index: int, choice: int, *,
                 locale: str = "en-US", disabled: bool = False):
        super().__init__(f"{_CID}:on:{guild_id}:{pack}:{index}:{choice}",
                         tr("buttons.activate", locale), style=discord.ButtonStyle.primary,
                         disabled=disabled)
        self.guild_id, self.pack, self.index, self.choice = guild_id, pack, index, choice

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["guild"]), match["pack"], int(match["index"]),
                   int(match["choice"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        gate = await _gate(interaction, self.guild_id)
        if gate is None:
            return
        service, guild, member, locale = gate
        modules = rules.pack_of(self.pack)
        if self.index >= len(modules):
            await _refuse(interaction, "unavailable", locale)
            return
        module_id = modules[self.index]
        done = await service.activate(guild, member, module_id, self.choice or None, locale)
        if done.status == "ok":
            taken = await service.taken(guild.id)
            await _show(interaction, activated_screen(
                guild.id, self.pack, self.index, module_id, locale,
                has_next=rules.next_step(self.pack, self.index + 1, taken) is not None))
        elif done.status == "perms":
            await _show(interaction, gaps_screen(
                guild.id, self.pack, self.index, module_id, done.gaps,
                interaction.client.user.id, locale))
        elif done.status == "rejected":
            await _show(interaction, problem_screen(
                tr("errors.title", locale), done.error or tr("errors.unavailable", locale),
                rows=([StepButton(guild.id, self.pack, self.index, locale=locale,
                                  label="back")],)))
        else:
            # Set up meanwhile, or the channel / role is gone: draw it again.
            await _show_step(interaction, service, guild, member, locale, self.pack,
                             self.index)


class OpenConfigButton(_Button,
                       template=r"moddy:manageonb:config:(?P<guild>\d+):(?P<module>[a-z_]+)"):
    """The module's own /config screen; only reachable on the server itself."""

    def __init__(self, guild_id: int, module_id: str, *, locale: str = "en-US"):
        super().__init__(f"{_CID}:config:{guild_id}:{module_id}",
                         tr("buttons.open_config", locale),
                         style=discord.ButtonStyle.primary, emoji=SETTINGS)
        self.guild_id, self.module_id = guild_id, module_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["guild"]), match["module"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if interaction.guild_id == self.guild_id:
            from cogs.config import open_module_config
            await open_module_config(interaction, self.module_id)
            return
        gate = await _gate(interaction, self.guild_id)
        if gate is None:
            return
        locale = gate[3]
        await _show(interaction, card(
            module_name(self.module_id, locale),
            tr("step.on_server", locale, config=config.command_label("config"),
               module=module_name(self.module_id, locale)),
            icon=module_emoji(self.module_id),
            rows=([_link(tr("buttons.open_server", locale),
                         f"https://discord.com/channels/{self.guild_id}")],)))


class ModulesButton(_Button, template=r"moddy:manageonb:modules:(?P<guild>\d+)"):
    def __init__(self, guild_id: int, *, locale: str = "en-US"):
        super().__init__(f"{_CID}:modules:{guild_id}", tr("buttons.modules", locale))
        self.guild_id = guild_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["guild"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        gate = await _gate(interaction, self.guild_id)
        if gate is None:
            return
        service, guild, _, locale = gate
        await _show(interaction, modules_screen(
            guild.id, guild.name, await service.statuses(guild.id), locale))


class RetryButton(_Button, template=r"moddy:manageonb:retry:(?P<guild>\d+)"):
    def __init__(self, guild_id: int, *, locale: str = "en-US"):
        super().__init__(f"{_CID}:retry:{guild_id}", tr("buttons.retry", locale),
                         style=discord.ButtonStyle.primary, emoji=REFRESH)
        self.guild_id = guild_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["guild"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        gate = await _gate(interaction, self.guild_id)
        if gate is None:
            return
        service, guild, member, locale = gate
        state = await service.retry(guild.id, member.id)
        if state is None:
            await _refuse(interaction, "retry", locale)
            return
        await _show(interaction, retry_screen(state, locale))


class RefuseButton(_Button,
                   template=r"moddy:manageonb:no:(?P<guild>\d+):(?P<module>[a-z_]+)"):
    def __init__(self, guild_id: int, module_id: str, *, locale: str = "en-US"):
        super().__init__(f"{_CID}:no:{guild_id}:{module_id}", tr("buttons.no_thanks", locale))
        self.guild_id, self.module_id = guild_id, module_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["guild"]), match["module"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        gate = await _gate(interaction, self.guild_id)
        if gate is None:
            return
        service, _, _, locale = gate
        await service.refuse(self.guild_id, self.module_id)
        await interaction.followup.send(tr("proposal.refused", locale), ephemeral=True)


ITEMS = (QuickSetupButton, TypesButton, BackupButton, TypeSelect, ChoiceSelect, StepButton,
         ActivateButton, OpenConfigButton, ModulesButton, RetryButton, RefuseButton)


class ManageOnboardingPersistence(BaseView):
    """Registers the buttons above at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(*ITEMS)
