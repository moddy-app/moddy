"""``/config`` → Shades → Member quotas (PLAN §5.4, §12 ``member_quotas``, P2-17).

One screen, every change saved at once:

- the combination rules, in plain words, and the stored values (edited
  through Modals, so printed — rule 9) with this period's usage (server total
  and every shared pool);
- the period (day / hour) and the exempted roles (none = the commanders);
- "Default limit and time zone" (Modal: a number, empty = no limit; the IANA
  time zone of the reset) and "Role rule" (Modal: a role, the kind — own
  limit, restriction cap, shared pool — and a number; empty removes it).

Persistent (rule 8): stable ``moddy:shades:quotacfg:<item>`` custom ids on a
``timeout=None`` view registered in ``utils/persistent_views.py``; Manage
Server is re-checked on every click (``check_guild_perms``). Modals are a
documented exclusion (never persistent).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from modules.configs._common import ack, check_guild_perms, crumb, show
from utils.emojis import BACK, INFO, MODDY_SQUARE_MIN
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.shades_quotas_config")

_MODULE_ID = "shades"
_PREFIX = "moddy:shades:quotacfg"
CID = {name: f"{_PREFIX}:{name}" for name in ("period", "exempt", "default", "role", "back",
                                               "own_key", "credits")}

PERIOD_VALUES = ("day", "hour")
RULE_KINDS = {"individual": "per_member_by_role", "cap": "role_caps", "pool": "role_pools"}


def _tq(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.quotas.{key}", locale=locale, **kwargs)


# --------------------------------------------------------------------------- #
# Pure config edits (tested)
# --------------------------------------------------------------------------- #

def _credits_shown() -> bool:
    import os

    return os.environ.get("SHADES_CREDITS_ENABLED", "").strip().lower() in (
        "1", "true", "yes", "on")


def _quotas(config: Dict[str, Any]) -> Dict[str, Any]:
    from shades.quotas import DEFAULTS

    raw = config.get("member_quotas")
    merged = {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}
    for key in RULE_KINDS.values():
        merged[key] = dict(merged.get(key) or {})
    merged["exempt_roles"] = list(merged.get("exempt_roles") or [])
    return merged


def parse_count(text: str) -> Optional[int]:
    """Empty → None; a whole number 0..MAX_LIMIT; anything else → ValueError."""
    from shades.quotas import MAX_LIMIT

    text = (text or "").strip()
    if not text:
        return None
    if not text.isdigit() or int(text) > MAX_LIMIT:
        raise ValueError(text)
    return int(text)


def apply_period(config: Dict[str, Any], value: str) -> Dict[str, Any]:
    if value in PERIOD_VALUES:
        q = _quotas(config)
        q["period"] = value
        config["member_quotas"] = q
    return config


def apply_exempt(config: Dict[str, Any], values: List[str]) -> Dict[str, Any]:
    q = _quotas(config)
    q["exempt_roles"] = [str(v) for v in values if str(v).isdigit()][:25]
    config["member_quotas"] = q
    return config


def apply_default(config: Dict[str, Any], limit_text: str, tz: str) -> Dict[str, Any]:
    q = _quotas(config)
    q["default_per_member"] = parse_count(limit_text)
    q["timezone"] = (tz or "").strip() or "UTC"
    config["member_quotas"] = q
    return config


def apply_role_rule(config: Dict[str, Any], role_id: str, kind: str,
                    limit_text: str) -> Dict[str, Any]:
    """Set (or, empty number, remove) one role's rule of ``kind``."""
    if kind not in RULE_KINDS or not str(role_id).isdigit():
        raise ValueError(kind)
    q = _quotas(config)
    value = parse_count(limit_text)
    table = q[RULE_KINDS[kind]]
    if value is None:
        table.pop(str(role_id), None)
    else:
        table[str(role_id)] = value
    config["member_quotas"] = q
    return config


def _roles_line(table: Dict[str, Any], locale: str) -> str:
    if not table:
        return _tq("current.none", locale)
    return ", ".join(f"<@&{r}> `{n}`" for r, n in list(table.items())[:25])


def current_text(config: Dict[str, Any], locale: str,
                 usage: Optional[Dict[str, Any]] = None) -> str:
    q = _quotas(config or {})
    default = q.get("default_per_member")
    lines = [
        _tq("current.default", locale, value=_tq("current.unlimited", locale)
            if default is None else str(default)),
        _tq("current.timezone", locale, value=str(q.get("timezone") or "UTC")),
        _tq("current.individual", locale, roles=_roles_line(q["per_member_by_role"], locale)),
        _tq("current.caps", locale, roles=_roles_line(q["role_caps"], locale)),
        _tq("current.pools", locale, roles=_roles_line(q["role_pools"], locale)),
    ]
    if usage is None:
        lines.append(_tq("usage.unavailable", locale))
    else:
        lines.append(_tq("usage.total", locale, count=str(usage.get("total", 0))))
        for role_id, used in (usage.get("pools") or {}).items():
            limit = q["role_pools"].get(str(role_id))
            lines.append(_tq("usage.pool", locale, role=f"<@&{role_id}>", used=str(used),
                             limit=str(limit)))
    return "\n".join(lines)


async def _usage(bot, guild_id: int, config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    from shades import quotas

    try:
        settings = quotas.parse(config.get("member_quotas"))
    except quotas.QuotaError:
        settings = quotas.Settings()
    return await quotas.usage(getattr(bot, "redis", None), guild_id, settings)


async def _save(interaction: discord.Interaction, edit) -> Optional[str]:
    """Apply ``edit(config)`` to the stored config and save; returns the note to show."""
    bot = interaction.client
    locale = i18n.get_user_locale(interaction)
    saved = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
    if not saved:
        return _tq("save_first", locale)
    try:
        config = edit(dict(saved))
    except ValueError:
        return t("modules.shades.errors.invalid_member_quotas", locale=locale)
    config.pop("state", None)  # the Manage panel owns the state
    ok, error = await bot.module_manager.save_module_config(
        interaction.guild_id, _MODULE_ID, config, actor_id=interaction.user.id, locale=locale)
    return _tq("saved", locale) if ok else t("modules.config.save.error", locale=locale,
                                            error=error)


async def _refresh(interaction: discord.Interaction, note: Optional[str]) -> None:
    await show(interaction, await ShadesQuotasView.build(
        interaction.client, interaction.guild_id, i18n.get_user_locale(interaction), note=note))


class QuotaDefaultModal(BaseModal):
    """Default limit per member (empty = none) and the time zone of the reset."""

    def __init__(self, locale: str, config: Optional[Dict[str, Any]] = None):
        super().__init__(title=_tq("default.modal_title", locale)[:45], timeout=None)
        q = _quotas(config or {})
        default = q.get("default_per_member")
        self.limit = ui.TextInput(style=discord.TextStyle.short, max_length=6, required=False,
                                  placeholder="30",
                                  default=None if default is None else str(default))
        self.tz = ui.TextInput(style=discord.TextStyle.short, max_length=64, required=False,
                               placeholder="Europe/Paris", default=q.get("timezone") or None)
        for key, item in (("limit", self.limit), ("timezone", self.tz)):
            self.add_item(ui.Label(text=_tq(f"default.fields.{key}", locale)[:45],
                                   description=_tq(f"default.fields.{key}_description",
                                                   locale)[:100],
                                   component=item))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        note = await _save(interaction, lambda c: apply_default(c, self.limit.value,
                                                                self.tz.value))
        await _refresh(interaction, note)


class QuotaRoleModal(BaseModal):
    """One role's rule: own limit, restriction cap or shared pool; empty removes it."""

    def __init__(self, locale: str):
        super().__init__(title=_tq("role.modal_title", locale)[:45], timeout=None)
        self.role = ui.RoleSelect(min_values=1, max_values=1, required=True)
        self.kind = ui.Select(min_values=1, max_values=1, required=True, options=[
            discord.SelectOption(label=_tq(f"role.kinds.{k}.label", locale)[:100],
                                 description=_tq(f"role.kinds.{k}.description", locale)[:100],
                                 value=k) for k in RULE_KINDS])
        self.limit = ui.TextInput(style=discord.TextStyle.short, max_length=6, required=False,
                                  placeholder="100")
        for key, item in (("role", self.role), ("kind", self.kind), ("limit", self.limit)):
            self.add_item(ui.Label(text=_tq(f"role.fields.{key}", locale)[:45],
                                   description=_tq(f"role.fields.{key}_description", locale)[:100],
                                   component=item))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        roles = [str(getattr(r, "id", r)) for r in (self.role.values or [])]
        kinds = list(self.kind.values or [])
        if not roles or not kinds:
            note = t("modules.shades.errors.invalid_member_quotas",
                     locale=i18n.get_user_locale(interaction))
        else:
            note = await _save(interaction, lambda c: apply_role_rule(c, roles[0], kinds[0],
                                                                      self.limit.value))
        await _refresh(interaction, note)


class ShadesQuotasView(BaseView):
    """Member quotas. Persistent; auth: Manage Server on every click."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *, guild_id: Optional[int] = None,
                 config: Optional[Dict[str, Any]] = None, note: Optional[str] = None,
                 usage: Optional[Dict[str, Any]] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.locale = locale
        config = config or {}
        q = _quotas(config)
        container = ui.Container()
        container.add_item(crumb(locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_tq('title', locale)}"))
        container.add_item(ui.TextDisplay(_tq("description", locale)))
        if note:
            container.add_item(ui.TextDisplay(f"-# {INFO} {note}"))
        container.add_item(ui.TextDisplay(f"-# {_tq('rules', locale)}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(current_text(config, locale, usage)))
        edit_default = ui.Button(label=_tq("default.button", locale)[:80],
                                 style=discord.ButtonStyle.secondary, custom_id=CID["default"])
        edit_default.callback = self.on_default
        edit_role = ui.Button(label=_tq("role.button", locale)[:80],
                              style=discord.ButtonStyle.secondary, custom_id=CID["role"])
        edit_role.callback = self.on_role
        # P2-18: the server's own API key (owner only), one screen of its own.
        own_key_btn = ui.Button(label=_tq("own_key_button", locale)[:80],
                                style=discord.ButtonStyle.secondary, custom_id=CID["own_key"])
        own_key_btn.callback = self.on_own_key
        row = [edit_default, edit_role, own_key_btn]
        if bot is None or _credits_shown():
            # P2-19: pay-as-you-go credits (read-only screen), only when switched on.
            credits_btn = ui.Button(label=_tq("credits_button", locale)[:80],
                                    style=discord.ButtonStyle.secondary,
                                    custom_id=CID["credits"])
            credits_btn.callback = self.on_credits
            row.append(credits_btn)
        container.add_item(ui.ActionRow(*row))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        self._section(container, "period")
        period = ui.Select(custom_id=CID["period"], min_values=1, max_values=1, options=[
            discord.SelectOption(label=_tq(f"period.values.{v}", locale)[:100], value=v,
                                 default=v == q.get("period")) for v in PERIOD_VALUES])
        period.callback = self.on_period
        container.add_item(ui.ActionRow(period))

        self._section(container, "exempt")
        exempt = ui.RoleSelect(custom_id=CID["exempt"], min_values=0, max_values=25,
                               placeholder=_tq("exempt.placeholder", locale)[:150])
        ids = q.get("exempt_roles") or []
        if ids and bot is not None and guild_id and hasattr(bot, "get_guild"):
            guild = bot.get_guild(guild_id)
            found = [r for r in (guild.get_role(int(i)) for i in ids if str(i).isdigit())
                     if r] if guild is not None else []
            if found:
                exempt.default_values = found[:25]
        exempt.callback = self.on_exempt
        container.add_item(ui.ActionRow(exempt))
        self.add_item(container)

        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=CID["back"])
        back.callback = self.on_back
        self.add_item(ui.ActionRow(back))

    def _section(self, container, name: str) -> None:
        container.add_item(ui.TextDisplay(
            f"**{_tq(f'{name}.section_title', self.locale)}**\n"
            f"-# {_tq(f'{name}.section_description', self.locale)}"))

    @classmethod
    async def build(cls, bot, guild_id: int, locale: str, *,
                    note: Optional[str] = None) -> "ShadesQuotasView":
        config = await bot.module_manager.get_module_config(guild_id, _MODULE_ID) or {}
        usage = await _usage(bot, guild_id, config)
        return cls(bot, locale, guild_id=guild_id, config=config, note=note, usage=usage)

    # ----------------------------------------------------------------- #
    # Callbacks (state re-read from the interaction, never from self)
    # ----------------------------------------------------------------- #

    async def _apply(self, interaction: discord.Interaction, edit) -> None:
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        await _refresh(interaction, await _save(interaction, edit))

    @staticmethod
    def _values(interaction: discord.Interaction) -> List[str]:
        return list((interaction.data or {}).get("values") or [])

    async def on_period(self, interaction: discord.Interaction):
        values = self._values(interaction)
        await self._apply(interaction, lambda c: apply_period(c, values[0]) if values else c)

    async def on_exempt(self, interaction: discord.Interaction):
        values = self._values(interaction)
        await self._apply(interaction, lambda c: apply_exempt(c, values))

    async def _stored(self, interaction: discord.Interaction) -> Dict[str, Any]:
        return await interaction.client.module_manager.get_module_config(
            interaction.guild_id, _MODULE_ID) or {}

    async def on_default(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await interaction.response.send_modal(QuotaDefaultModal(
            i18n.get_user_locale(interaction), await self._stored(interaction)))

    async def on_role(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await interaction.response.send_modal(QuotaRoleModal(i18n.get_user_locale(interaction)))

    async def on_own_key(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_own_key_config import ShadesOwnKeyView

        await show(interaction, await ShadesOwnKeyView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction)))

    async def on_credits(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_credits_config import ShadesCreditsView
        await show(interaction, await ShadesCreditsView.build(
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
