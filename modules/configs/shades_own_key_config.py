"""``/config`` → Shades → Member quotas → Own API key (PLAN §14.3, §12 ``own_key``, P2-18).

One screen:

- what a server key changes, and the mention that the conversation data then
  goes to the server's provider;
- the stored key's state: provider, **last four characters only**, valid /
  switched off (why), last check — never the key itself;
- "Enter a key" (Modal V2, one empty field, never pre-filled), "Remove the
  key", use it on / off, what happens when it fails (fallback / pause).

Only the server **owner** can change anything here (``shades/own_key.py``);
Manage Server is enough to look. Without ``GUILD_AI_KEYS_MASTER_KEY`` the
screen says the feature is unavailable and every control is disabled.

Persistent (rule 8): stable ``moddy:shades:ownkey:<item>`` custom ids on a
``timeout=None`` view registered in ``utils/persistent_views.py``; the view
shows no secret, so it needs no exclusion. The Modal is a documented exclusion
(never persistent) and never echoes what was typed.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from modules.configs._common import ack, check_guild_perms, crumb, show
from utils.emojis import BACK, INFO, MODDY_SQUARE_MIN, WARNING
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.shades_own_key_config")

_MODULE_ID = "shades"
_PREFIX = "moddy:shades:ownkey"
CID = {name: f"{_PREFIX}:{name}" for name in ("enter", "remove", "enabled", "on_failure",
                                               "back")}
ON_FAILURE_VALUES = ("fallback", "pause")


def _tk(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.own_key.{key}", locale=locale, **kwargs)


def status_text(state: Dict[str, Any], config: Dict[str, Any], locale: str) -> str:
    """The stored state in words (pure, tested): never more than 4 characters of the key."""
    from shades.own_key import settings_of

    if not state.get("available"):
        return f"{WARNING} {_tk('unavailable', locale)}"
    if state.get("error"):
        return f"{WARNING} {_tk('read_error', locale)}"
    enabled, on_failure = settings_of(config)
    lines = []
    row = state.get("row")
    if not row:
        lines.append(_tk("status.none", locale))
    else:
        lines.append(_tk("status.key", locale, provider=row.get("provider") or "?",
                         last4=row.get("last4") or "????"))
        if row.get("status") == "valid":
            lines.append(_tk("status.valid", locale))
        else:
            kind = row.get("failure_kind") or "auth"
            lines.append(f"{WARNING} " + _tk(f"status.invalid_{kind}"
                                             if kind in ("auth", "credit")
                                             else "status.invalid_auth", locale))
        when = row.get("last_validated_at")
        if when is not None and hasattr(when, "timestamp"):
            lines.append(_tk("status.checked", locale, when=f"<t:{int(when.timestamp())}:R>"))
    lines.append(_tk("status.in_use_on" if enabled and row else "status.in_use_off", locale))
    lines.append(_tk(f"status.on_failure_{on_failure}", locale))
    return "\n".join(lines)


async def _refresh(interaction: discord.Interaction, note: Optional[str]) -> None:
    await show(interaction, await ShadesOwnKeyView.build(
        interaction.client, interaction.guild_id, i18n.get_user_locale(interaction), note=note))


def _note(code: str, locale: str) -> str:
    return _tk(f"results.{code}", locale)


class OwnKeyModal(BaseModal):
    """One field: the key. Never pre-filled, never echoed, never logged."""

    def __init__(self, locale: str):
        super().__init__(title=_tk("modal.title", locale)[:45], timeout=None)
        self.key = ui.TextInput(style=discord.TextStyle.short, min_length=20, max_length=300,
                                required=True, placeholder="sk-…")
        self.add_item(ui.TextDisplay(f"-# {_tk('data_notice', locale)}"))
        self.add_item(ui.Label(text=_tk("modal.field", locale)[:45],
                               description=_tk("modal.field_description", locale)[:100],
                               component=self.key))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from shades import own_key

        value = self.key.value or ""
        self.key.default = None
        code = await own_key.save_key(interaction.client, interaction.guild,
                                      interaction.user.id, value)
        value = ""
        await _refresh(interaction, _note(code, i18n.get_user_locale(interaction)))


class ShadesOwnKeyView(BaseView):
    """Own API key. Persistent; auth: Manage Server to see, owner to change."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *,
                 config: Optional[Dict[str, Any]] = None,
                 state: Optional[Dict[str, Any]] = None, note: Optional[str] = None):
        super().__init__()  # timeout=None
        from shades.own_key import settings_of

        self.bot = bot
        self.locale = locale
        config = config or {}
        state = state if state is not None else {"available": bot is None}
        off = bot is not None and not state.get("available")
        enabled, on_failure = settings_of(config)
        container = ui.Container()
        container.add_item(crumb(locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_tk('title', locale)}"))
        container.add_item(ui.TextDisplay(_tk("description", locale)))
        container.add_item(ui.TextDisplay(f"-# {INFO} {_tk('data_notice', locale)}"))
        container.add_item(ui.TextDisplay(f"-# {_tk('owner_only', locale)}"))
        if note:
            container.add_item(ui.TextDisplay(f"-# {INFO} {note}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(status_text(state, config, locale)))
        enter = ui.Button(label=_tk("enter.button", locale)[:80],
                          style=discord.ButtonStyle.primary, custom_id=CID["enter"],
                          disabled=off)
        enter.callback = self.on_enter
        remove = ui.Button(label=_tk("remove.button", locale)[:80],
                           style=discord.ButtonStyle.danger, custom_id=CID["remove"],
                           disabled=off or (bot is not None and not state.get("row")))
        remove.callback = self.on_remove
        container.add_item(ui.ActionRow(enter, remove))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        self._section(container, "enabled")
        use = ui.Select(custom_id=CID["enabled"], min_values=1, max_values=1, disabled=off,
                        options=[discord.SelectOption(
                            label=_tk(f"enabled.values.{v}", locale)[:100], value=v,
                            default=(v == "on") == enabled) for v in ("on", "off")])
        use.callback = self.on_enabled
        container.add_item(ui.ActionRow(use))
        self._section(container, "on_failure")
        fail = ui.Select(custom_id=CID["on_failure"], min_values=1, max_values=1, disabled=off,
                         options=[discord.SelectOption(
                             label=_tk(f"on_failure.values.{v}.label", locale)[:100],
                             description=_tk(f"on_failure.values.{v}.description",
                                             locale)[:100],
                             value=v, default=v == on_failure) for v in ON_FAILURE_VALUES])
        fail.callback = self.on_failure
        container.add_item(ui.ActionRow(fail))
        self.add_item(container)

        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=CID["back"])
        back.callback = self.on_back
        self.add_item(ui.ActionRow(back))

    def _section(self, container, name: str) -> None:
        container.add_item(ui.TextDisplay(
            f"**{_tk(f'{name}.section_title', self.locale)}**\n"
            f"-# {_tk(f'{name}.section_description', self.locale)}"))

    @classmethod
    async def build(cls, bot, guild_id: int, locale: str, *,
                    note: Optional[str] = None) -> "ShadesOwnKeyView":
        from shades import own_key

        config = await bot.module_manager.get_module_config(guild_id, _MODULE_ID) or {}
        state = await own_key.status(bot, guild_id)
        return cls(bot, locale, config=config, state=state, note=note)

    # ----------------------------------------------------------------- #
    # Callbacks (state re-read from the interaction, never from self)
    # ----------------------------------------------------------------- #

    async def _owner(self, interaction: discord.Interaction) -> bool:
        from shades.own_key import is_owner

        if is_owner(interaction.guild, interaction.user.id):
            return True
        await interaction.response.send_message(
            _note("owner_only", i18n.get_user_locale(interaction)), ephemeral=True)
        return False

    async def on_enter(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction) or not await self._owner(interaction):
            return
        await interaction.response.send_modal(OwnKeyModal(i18n.get_user_locale(interaction)))

    async def on_remove(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction) or not await self._owner(interaction):
            return
        await ack(interaction)
        from shades import own_key

        code = await own_key.remove_key(interaction.client, interaction.guild,
                                        interaction.user.id)
        await _refresh(interaction, _note(code, i18n.get_user_locale(interaction)))

    @staticmethod
    def _value(interaction: discord.Interaction) -> Optional[str]:
        values = list((interaction.data or {}).get("values") or [])
        return values[0] if values else None

    async def on_enabled(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction) or not await self._owner(interaction):
            return
        await ack(interaction)
        from shades import own_key

        value = self._value(interaction)
        code = await own_key.set_options(interaction.client, interaction.guild,
                                         interaction.user.id, enabled=value == "on")
        await _refresh(interaction, _note(code, i18n.get_user_locale(interaction)))

    async def on_failure(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction) or not await self._owner(interaction):
            return
        await ack(interaction)
        from shades import own_key

        code = await own_key.set_options(interaction.client, interaction.guild,
                                         interaction.user.id,
                                         on_failure=self._value(interaction))
        await _refresh(interaction, _note(code, i18n.get_user_locale(interaction)))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_quotas_config import ShadesQuotasView

        await show(interaction, await ShadesQuotasView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction)))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())
