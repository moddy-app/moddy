"""``/config`` → Shades → Shade (PLAN §2, §3.3, §7 bis, P2-09).

The server's shade (Moddy or a custom one), its identity status, the
server's stricter rules, and the clicking member's own shades: create one
from a preset, edit its sheet (Modal V2: name, aliases, backstory, traits,
example replies), upload its avatar, deploy it here, delete it. Everything
goes through ``shades/custom/manage.py`` (rights, checks, identity).

Rights: *Manage Server* re-checked on every click (``check_guild_perms``);
editing, avatar, deploying and deleting a shade also need to be its owner
(checked by ``manage`` against ``interaction.user``, never a stored id).

Persistent (rule 8): static ids ``moddy:shades:shade:<action>`` for the
screen buttons, :class:`discord.ui.DynamicItem` for everything that carries a
shade id (``moddy:shades:shade:<action>:<id>``). Modals are excluded by
design (PERSISTENT_VIEWS.md).
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from modules.configs._common import ack, check_guild_perms, crumb, load_before_modal, say, show
from utils.components_v2 import create_error_message, create_success_message
from utils.emojis import (
    ADD, BACK, DELETE, EDIT, IMAGE, INFO, MODDY_SQUARE_MIN, PREMIUM, REFRESH, ROCKET_LAUNCH,
    UNDONE, WARNING,
)
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.shades_shade_config")

_MODULE_ID = "shades"
_P = "moddy:shades:shade"
_CID_BACK = f"{_P}:back"
_CID_UNDEPLOY = f"{_P}:undeploy"
_CID_RETRY = f"{_P}:retry"
_CID_RULES = f"{_P}:rules"
_CID_SKILLS = f"{_P}:skills"
_CID_CREATE = f"{_P}:create"
_CID_PICK = f"{_P}:pick"

PRESET_IDS = ("archivist", "big_sister", "bartender", "captain")
MAX_EXAMPLE_LINES = 10


def _tc(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.shade.{key}", locale=locale, **kwargs)


def error_text(code: str, locale: str) -> str:
    text = t(f"modules.shades.shade.errors.{code}", locale=locale)
    if text == f"modules.shades.shade.errors.{code}":
        text = t("modules.shades.shade.errors.unavailable", locale=locale)
    return text


async def _report(interaction: discord.Interaction, outcome, locale: str, done_key: str,
                  **kwargs) -> None:
    if outcome.ok:
        view = create_success_message(_tc("done_title", locale), _tc(done_key, locale, **kwargs))
    else:
        view = create_error_message(_tc("error_title", locale), error_text(outcome.code, locale))
    await interaction.followup.send(view=view, ephemeral=True)


# --------------------------------------------------------------------------- #
# Sheet <-> modal fields (pure)
# --------------------------------------------------------------------------- #

def parse_aliases(text: str) -> List[str]:
    return [a.strip() for a in re.split(r"[,\n]", text or "") if a.strip()]


def parse_lines(text: str) -> List[str]:
    return [line.strip(" \t-•*") for line in (text or "").splitlines() if line.strip(" \t-•*")]


def parse_examples(text: str) -> List[Dict[str, str]]:
    """``context => reply`` per line; a line without ``=>`` is skipped."""
    out = []
    for line in parse_lines(text)[:MAX_EXAMPLE_LINES]:
        if "=>" not in line:
            continue
        context, reply = line.split("=>", 1)
        if context.strip() and reply.strip():
            out.append({"context": context.strip(), "reply": reply.strip()})
    return out


def format_examples(examples: List[Dict[str, Any]]) -> str:
    return "\n".join(f"{e.get('context', '')} => {e.get('reply', '')}" for e in examples or ())


def sheet_changes(*, name: str, aliases: str, backstory: Optional[str] = None,
                  traits: Optional[str] = None, examples: Optional[str] = None) -> Dict[str, Any]:
    """The sheet fields edited from Discord (the dashboard edits the rest)."""
    changes: Dict[str, Any] = {"identity": {"name": (name or "").strip(),
                                            "aliases": parse_aliases(aliases)}}
    if backstory is not None:
        changes["backstory"] = backstory.strip()
    if traits is not None:
        changes["traits"] = parse_lines(traits)
    if examples is not None:
        changes["examples"] = parse_examples(examples)
    return changes


# --------------------------------------------------------------------------- #
# Modals (V2) — not persistent by design
# --------------------------------------------------------------------------- #

class CreateShadeModal(BaseModal):
    """Name + aliases; everything else comes from the chosen preset."""

    def __init__(self, preset_id: str, locale: str):
        super().__init__(title=_tc("create_modal_title", locale)[:45], timeout=None)
        self.preset_id, self.locale = preset_id, locale
        self.name_input = ui.TextInput(style=discord.TextStyle.short, min_length=1,
                                       max_length=32, required=True)
        self.add_item(ui.Label(text=_tc("fields.name", locale),
                               description=_tc("fields.name_description", locale),
                               component=self.name_input))
        self.aliases_input = ui.TextInput(style=discord.TextStyle.short, max_length=150,
                                          required=False)
        self.add_item(ui.Label(text=_tc("fields.aliases", locale),
                               description=_tc("fields.aliases_description", locale),
                               component=self.aliases_input))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from shades.custom import manage

        outcome = await manage.create(
            interaction.client, owner_id=interaction.user.id, guild=interaction.guild,
            preset_id=self.preset_id,
            changes=sheet_changes(name=self.name_input.value, aliases=self.aliases_input.value))
        await _report(interaction, outcome, self.locale, "created")
        selected = (outcome.data.get("shade") or {}).get("id") if outcome.ok else None
        await _refresh(interaction, self.locale, selected=selected)


class EditShadeModal(BaseModal):
    """The sheet fields that fit a modal; checked as a whole before storing."""

    def __init__(self, shade_id: int, locale: str, sheet: Dict[str, Any]):
        super().__init__(title=_tc("edit_modal_title", locale)[:45], timeout=None)
        self.shade_id, self.locale = shade_id, locale
        identity = sheet.get("identity") or {}
        self.name_input = ui.TextInput(style=discord.TextStyle.short, min_length=1,
                                       max_length=32, default=identity.get("name") or "")
        self.aliases_input = ui.TextInput(style=discord.TextStyle.short, max_length=150,
                                          required=False,
                                          default=", ".join(identity.get("aliases") or []))
        self.backstory_input = ui.TextInput(style=discord.TextStyle.paragraph, max_length=600,
                                            required=False, default=sheet.get("backstory") or "")
        self.traits_input = ui.TextInput(style=discord.TextStyle.paragraph, max_length=400,
                                         default="\n".join(sheet.get("traits") or []))
        self.examples_input = ui.TextInput(style=discord.TextStyle.paragraph, max_length=4000,
                                           default=format_examples(sheet.get("examples") or [])[:4000])
        for key, component in (("name", self.name_input), ("aliases", self.aliases_input),
                               ("backstory", self.backstory_input),
                               ("traits", self.traits_input),
                               ("examples", self.examples_input)):
            self.add_item(ui.Label(text=_tc(f"fields.{key}", locale),
                                   description=_tc(f"fields.{key}_description", locale),
                                   component=component))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from shades.custom import manage

        outcome = await manage.edit_sheet(
            interaction.client, shade_id=self.shade_id, user_id=interaction.user.id,
            guild_id=interaction.guild_id,
            changes=sheet_changes(name=self.name_input.value, aliases=self.aliases_input.value,
                                  backstory=self.backstory_input.value,
                                  traits=self.traits_input.value,
                                  examples=self.examples_input.value))
        await _report(interaction, outcome, self.locale, "edited")
        await _refresh(interaction, self.locale, selected=self.shade_id)


class AvatarModal(BaseModal):
    def __init__(self, shade_id: int, locale: str):
        super().__init__(title=_tc("avatar_modal_title", locale)[:45], timeout=None)
        self.shade_id, self.locale = shade_id, locale
        self.file_input = ui.FileUpload(min_values=1, max_values=1, required=True)
        self.add_item(ui.Label(text=_tc("fields.avatar", locale),
                               description=_tc("fields.avatar_description", locale),
                               component=self.file_input))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from shades.custom import manage, review

        files = list(self.file_input.values or [])
        outcome = manage.Outcome.fail("invalid_image")
        if files:
            attachment = files[0]
            if attachment.size > review.MAX_AVATAR_BYTES:
                outcome = manage.Outcome.fail("image_too_large")
            else:
                data = await attachment.read()
                outcome = await manage.set_avatar(
                    interaction.client, shade_id=self.shade_id, user_id=interaction.user.id,
                    guild_id=interaction.guild_id, data=data,
                    content_type=attachment.content_type or "")
        await _report(interaction, outcome, self.locale, "avatar_set")
        await _refresh(interaction, self.locale, selected=self.shade_id)


class RulesModal(BaseModal):
    def __init__(self, locale: str, rules: List[str]):
        from shades.custom.rules import MAX_RULE_LENGTH, MAX_RULES

        super().__init__(title=_tc("rules_modal_title", locale)[:45], timeout=None)
        self.locale = locale
        self.rules_input = ui.TextInput(style=discord.TextStyle.paragraph, required=False,
                                        max_length=min(4000, MAX_RULES * (MAX_RULE_LENGTH + 1)),
                                        default="\n".join(rules))
        self.add_item(ui.Label(text=_tc("fields.rules", locale),
                               description=_tc("fields.rules_description", locale,
                                               max=MAX_RULES),
                               component=self.rules_input))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from shades.custom import manage

        outcome = await manage.set_rules(interaction.client, guild=interaction.guild,
                                         user_id=interaction.user.id,
                                         text=self.rules_input.value)
        await _report(interaction, outcome, self.locale, "rules_saved")
        await _refresh(interaction, self.locale)


async def _refresh(interaction: discord.Interaction, locale: str, *,
                   selected: Optional[int] = None) -> None:
    try:
        view = await ShadesShadeView.build(interaction.client, interaction.guild_id,
                                           interaction.user.id, locale, selected=selected)
        await interaction.edit_original_response(view=view)
    except discord.HTTPException as exc:
        logger.debug("shade panel refresh failed: %s", exc)


def _owned(rows: List[Dict[str, Any]], shade_id: int, user_id: int) -> bool:
    return any(int(r["id"]) == shade_id and int(r["owner_user_id"]) == user_id for r in rows)


# --------------------------------------------------------------------------- #
# Dynamic items (carry a shade id)
# --------------------------------------------------------------------------- #

class ShadeActionButton(ui.DynamicItem[ui.Button],
                        template=rf"{_P}:(?P<action>edit|avatar|deploy):(?P<id>[0-9]{{1,19}})"):
    """Edit the sheet, upload the avatar or deploy here (owner checked by ``manage``)."""

    ICONS = {"edit": EDIT, "avatar": IMAGE, "deploy": ROCKET_LAUNCH}

    def __init__(self, action: str, shade_id: int, locale: str = "en-US",
                 disabled: bool = False):
        super().__init__(ui.Button(
            label=_tc(f"buttons.{action}", locale)[:80], disabled=disabled,
            style=(discord.ButtonStyle.primary if action == "deploy"
                   else discord.ButtonStyle.secondary),
            emoji=discord.PartialEmoji.from_str(self.ICONS[action]),
            custom_id=f"{_P}:{action}:{shade_id}"))
        self.action, self.shade_id = action, int(shade_id)

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(match["action"], int(match["id"]), i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        repo = bot.db.custom_shades
        if self.action == "avatar":
            await interaction.response.send_modal(AvatarModal(self.shade_id, locale))
            return
        if self.action == "edit":
            ok, row = await load_before_modal(interaction, repo.get_shade(self.shade_id))
            if not ok:
                return
            if row is None or int(row["owner_user_id"]) != interaction.user.id:
                await say(interaction, view=create_error_message(
                    _tc("error_title", locale), error_text("not_owner", locale)))
                return
            await interaction.response.send_modal(
                EditShadeModal(self.shade_id, locale, row.get("personality") or {}))
            return
        await ack(interaction)
        from shades.custom import manage

        outcome = await manage.deploy(bot, shade_id=self.shade_id, user_id=interaction.user.id,
                                      guild=interaction.guild)
        await _report(interaction, outcome, locale, "deployed")
        await _refresh(interaction, locale, selected=self.shade_id)


class ShadeDeleteButton(ui.DynamicItem[ui.Button],
                        template=rf"{_P}:delete:(?P<id>[0-9]{{1,19}}):(?P<step>ask|confirm)"):
    """Delete one of my shades: ask → confirm (owner checked by ``manage``)."""

    def __init__(self, shade_id: int, step: str = "ask", locale: str = "en-US"):
        super().__init__(ui.Button(
            label=_tc(f"buttons.delete_{step}", locale)[:80], style=discord.ButtonStyle.danger,
            emoji=discord.PartialEmoji.from_str(DELETE),
            custom_id=f"{_P}:delete:{shade_id}:{step}"))
        self.shade_id, self.step = int(shade_id), step

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(int(match["id"]), match["step"], i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        bot = interaction.client
        locale = i18n.get_user_locale(interaction)
        if self.step == "ask":
            await show(interaction, await ShadesShadeView.build(
                bot, interaction.guild_id, interaction.user.id, locale,
                selected=self.shade_id, confirm_delete=True))
            return
        from shades.custom import manage

        outcome = await manage.delete(bot, shade_id=self.shade_id, user_id=interaction.user.id)
        await _report(interaction, outcome, locale, "deleted")
        await _refresh(interaction, locale)


class CreateShadeSelect(ui.DynamicItem[ui.Select], template=rf"{_P}:create"):
    """Pick a preset → the create modal."""

    def __init__(self, locale: str = "en-US", disabled: bool = False):
        super().__init__(ui.Select(
            custom_id=_CID_CREATE, min_values=1, max_values=1, disabled=disabled,
            placeholder=_tc("create_placeholder", locale)[:150],
            options=[discord.SelectOption(
                label=_tc(f"presets.{p}.label", locale)[:100],
                description=_tc(f"presets.{p}.description", locale)[:100], value=p)
                for p in PRESET_IDS]))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        values = self.item.values or []
        if not values or values[0] not in PRESET_IDS:
            await ack(interaction)
            return
        await interaction.response.send_modal(
            CreateShadeModal(values[0], i18n.get_user_locale(interaction)))


class PickShadeSelect(ui.DynamicItem[ui.Select], template=rf"{_P}:pick"):
    """Open one of my shades (its buttons)."""

    def __init__(self, rows: Optional[List[Dict[str, Any]]] = None, locale: str = "en-US",
                 selected: Optional[int] = None):
        options = [discord.SelectOption(label=str(r.get("name") or "?")[:100],
                                        value=str(r["id"]),
                                        default=(selected is not None and int(r["id"]) == selected))
                   for r in (rows or [])[:25]]
        if not options:
            options = [discord.SelectOption(label="-", value="none")]
        super().__init__(ui.Select(custom_id=_CID_PICK, min_values=1, max_values=1,
                                   placeholder=_tc("pick_placeholder", locale)[:150],
                                   options=options))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(locale=i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        value = (self.item.values or ["none"])[0]
        selected = int(value) if value.isdigit() else None
        await show(interaction, await ShadesShadeView.build(
            interaction.client, interaction.guild_id, interaction.user.id,
            i18n.get_user_locale(interaction), selected=selected))


# --------------------------------------------------------------------------- #
# The screen
# --------------------------------------------------------------------------- #

class ShadesShadeView(BaseView):
    """The server's shade + my shades. Persistent: yes (static ids + dynamic items)."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *, user_id: Optional[int] = None,
                 deployment: Optional[Dict[str, Any]] = None,
                 deployed: Optional[Dict[str, Any]] = None,
                 mine: Optional[List[Dict[str, Any]]] = None, rules: Optional[List[str]] = None,
                 rules_version: int = 0, access: bool = False, selected: Optional[int] = None,
                 confirm_delete: bool = False, failed: bool = False, shell: bool = True):
        super().__init__()  # timeout=None
        self.locale = locale
        mine = list(mine or [])
        rules = list(rules or [])
        container = ui.Container()
        container.add_item(crumb(locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_tc('title', locale)}"))
        container.add_item(ui.TextDisplay(_tc("description", locale)))
        if failed:
            container.add_item(ui.TextDisplay(f"-# {WARNING} {_tc('failed', locale)}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # The server's shade.
        active = bool(deployment and deployment.get("active") and deployed)
        if active:
            status = deployment.get("identity_status") or "pending"
            container.add_item(ui.TextDisplay(
                f"**{_tc('current_title', locale)}**\n" + _tc(
                    "current_custom", locale, name=f"`{deployed.get('name')}`",
                    owner=f"<@{deployed.get('owner_user_id')}>")
                + f"\n-# {_tc(f'identity.{status}', locale)}"))
        else:
            container.add_item(ui.TextDisplay(f"**{_tc('current_title', locale)}**\n"
                                              + _tc("current_moddy", locale)))
        if not access and not shell:
            container.add_item(ui.TextDisplay(f"-# {PREMIUM} {_tc('premium_locked', locale)}"))
        row = ui.ActionRow()
        if active or shell:
            undeploy = ui.Button(label=_tc("buttons.undeploy", locale)[:80],
                                 style=discord.ButtonStyle.secondary, custom_id=_CID_UNDEPLOY,
                                 emoji=discord.PartialEmoji.from_str(UNDONE))
            undeploy.callback = self.on_undeploy
            row.add_item(undeploy)
        if (deployment and deployment.get("identity_status") not in (None, "ok")) or shell:
            retry = ui.Button(label=_tc("buttons.retry", locale)[:80],
                              style=discord.ButtonStyle.secondary, custom_id=_CID_RETRY,
                              emoji=discord.PartialEmoji.from_str(REFRESH))
            retry.callback = self.on_retry
            row.add_item(retry)
        if row.children:
            container.add_item(row)

        # The server's stricter rules (shown here: they are edited in a modal).
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        body = f"**{_tc('rules_title', locale)}**\n-# {_tc('rules_description', locale)}"
        if rules:
            listed = "\n".join(f"- `{r.replace('`', chr(39))}`" for r in rules)
            body += f"\n{listed}\n-# " + _tc("rules_version", locale, version=rules_version)
        elif not shell:
            body += "\n" + _tc("rules_none", locale)
        container.add_item(ui.TextDisplay(body))
        rules_btn = ui.Button(label=_tc("buttons.rules", locale)[:80],
                              style=discord.ButtonStyle.secondary, custom_id=_CID_RULES,
                              emoji=discord.PartialEmoji.from_str(EDIT))
        rules_btn.callback = self.on_rules
        # P2-15: the server's skills, the other admin-written data of the prompt.
        skills_btn = ui.Button(label=_tc("buttons.skills", locale)[:80],
                               style=discord.ButtonStyle.secondary, custom_id=_CID_SKILLS,
                               emoji=discord.PartialEmoji.from_str(MODDY_SQUARE_MIN))
        skills_btn.callback = self.on_skills
        container.add_item(ui.ActionRow(rules_btn, skills_btn))

        # My shades.
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        from shades.custom import MAX_SHADES_PER_OWNER

        container.add_item(ui.TextDisplay(
            f"**{_tc('mine_title', locale)}**\n-# "
            + _tc("mine_description", locale, max=MAX_SHADES_PER_OWNER)))
        if mine or shell:
            container.add_item(ui.ActionRow(PickShadeSelect(mine, locale, selected)))
        chosen = next((r for r in mine if selected is not None and int(r["id"]) == selected),
                      None)
        if chosen is not None or shell:
            sid = int(chosen["id"]) if chosen else 0
            if chosen is not None:
                here = bool(active and int(deployed["id"]) == sid)
                container.add_item(ui.TextDisplay(
                    f"**`{chosen.get('name')}`** — "
                    + _tc("chosen_meta", locale, version=chosen.get("version") or 1)
                    + (" " + _tc("chosen_here", locale) if here else "")
                    + ("" if chosen.get("has_avatar") else f"\n-# {INFO} "
                       + _tc("no_avatar", locale))))
            else:
                here = False
            if confirm_delete and chosen is not None:
                container.add_item(ui.TextDisplay(f"{WARNING} {_tc('delete_confirm', locale)}"))
                container.add_item(ui.ActionRow(ShadeDeleteButton(sid, "confirm", locale)))
            else:
                container.add_item(ui.ActionRow(
                    ShadeActionButton("edit", sid, locale),
                    ShadeActionButton("avatar", sid, locale),
                    ShadeActionButton("deploy", sid, locale, disabled=here or not access),
                    ShadeDeleteButton(sid, "ask", locale)))
        if len(mine) < MAX_SHADES_PER_OWNER or shell:
            container.add_item(ui.TextDisplay(f"{ADD} **{_tc('create_title', locale)}**"))
            container.add_item(ui.ActionRow(CreateShadeSelect(locale, disabled=not access
                                                              and not shell)))
        self.add_item(container)

        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=_CID_BACK)
        back.callback = self.on_back
        self.add_item(ui.ActionRow(back))

    @classmethod
    async def build(cls, bot, guild_id: int, user_id: int, locale: str, *,
                    selected: Optional[int] = None,
                    confirm_delete: bool = False) -> "ShadesShadeView":
        from modules.bot_customization import has_identity_access

        repo = getattr(getattr(bot, "db", None), "custom_shades", None)
        data: Dict[str, Any] = {}
        failed = repo is None
        if repo is not None:
            try:
                deployment = await repo.deployment(guild_id)
                deployed = (await repo.get_shade(int(deployment["shade_id"]))
                            if deployment else None)
                version, rules = await repo.current_rules(guild_id)
                data = dict(deployment=deployment, deployed=deployed,
                            mine=await repo.shades_of(user_id), rules=rules,
                            rules_version=version)
            except Exception as exc:  # noqa: BLE001
                logger.warning("shade panel read failed: %s", exc)
                failed = True
        try:
            access = await has_identity_access(bot, guild_id)
        except Exception:  # noqa: BLE001
            access = False
        mine = data.get("mine") or []
        if selected is None and len(mine) == 1:
            selected = int(mine[0]["id"])
        return cls(bot, locale, user_id=user_id, access=access, selected=selected,
                   confirm_delete=confirm_delete, failed=failed, shell=False, **data)

    # ----------------------------------------------------------------- #
    # Static buttons
    # ----------------------------------------------------------------- #

    async def on_undeploy(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from shades.custom import manage

        locale = i18n.get_user_locale(interaction)
        outcome = await manage.undeploy(interaction.client, user_id=interaction.user.id,
                                        guild=interaction.guild)
        await _report(interaction, outcome, locale, "undeployed")
        await _refresh(interaction, locale)

    async def on_retry(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from shades.custom import manage

        locale = i18n.get_user_locale(interaction)
        outcome = await manage.retry_identity(interaction.client, user_id=interaction.user.id,
                                              guild=interaction.guild)
        await _report(interaction, outcome, locale, "retried")
        await _refresh(interaction, locale)

    async def on_rules(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        locale = i18n.get_user_locale(interaction)
        repo = interaction.client.db.custom_shades
        ok, loaded = await load_before_modal(interaction, repo.current_rules(interaction.guild_id))
        if not ok:
            return
        await interaction.response.send_modal(RulesModal(locale, loaded[1]))

    async def on_skills(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_skills_config import ShadesSkillsView

        await show(interaction, await ShadesSkillsView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction)))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        from modules.configs.shades_config import ShadesConfigView

        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
        await show(interaction, ShadesConfigView(bot, interaction.guild_id, interaction.user.id,
                                                 i18n.get_user_locale(interaction),
                                                 current_config=saved))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())
        bot.add_dynamic_items(ShadeActionButton, ShadeDeleteButton, CreateShadeSelect,
                              PickShadeSelect)
