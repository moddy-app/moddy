"""
Module Manager pour Moddy
Gère le chargement, la configuration et le fonctionnement des modules de serveur
"""

import asyncio
import copy
import functools
import logging
from typing import Dict, Any, Optional, List, Type
from abc import ABC, abstractmethod
import discord
from pathlib import Path
import importlib
import inspect

from minibots.ownership import (
    APP_KEY, MODDY_APP, config_app, is_foreign, is_owned_by, stamp,
)

logger = logging.getLogger('moddy.modules')

# Modules whose MODULE_ID changed: the stored config key is migrated in place the
# first time a guild is loaded, so a rename never orphans an existing setup.
# old module id -> new module id
LEGACY_MODULE_IDS: Dict[str, str] = {
    # The AI automod became "automod_ai" when a classic (rule-based) automod
    # module was planned under the "automod" name.
    'automod': 'automod_ai',
}

# What a configuration change pushed from outside the bot did to the config.
# The dashboard writes straight to the DB, so the bot only learns about it from
# a Redis notification and has to re-derive everything else itself.
EXTERNAL_UPDATED = "updated"
EXTERNAL_DELETED = "deleted"

# Modules temporarily pulled from registration — never shown in /config,
# never loaded/enabled for any guild. A disabled module's stored config is
# left untouched in the DB: ModuleManager.load_guild_modules() skips ids it
# does not recognize (the same path an old renamed module takes, see
# LEGACY_MODULE_IDS), so re-enabling one just means removing its id here.
DISABLED_MODULES: set = {
    # Inter-Server relay — temporarily disabled 2026-09-17, see
    # docs/sessions/2026-09-17_disable-interserver-module.md.
    "interserver",
}

# Modules forced into pause under one application (``ModuleManager.app``),
# whatever each guild stored: the module stays registered and shows in
# /config, but every instance runs ``enabled = False`` and the stored state is
# left untouched, so lifting the pause restores each guild exactly as it was.
# The other apps keep running the module. Example: ``{MODDY_APP: {"altguard"}}``
# (AltGuard, 2026-12-15 to 2026-12-22, see
# docs/sessions/2026-12-22_reenable-altguard-module.md).
FORCED_PAUSE_BY_APP: dict = {}


def is_module_disabled(module_id: str) -> bool:
    """True when ``module_id`` is pulled from registration (DISABLED_MODULES)."""
    return module_id in DISABLED_MODULES


def is_force_paused(module_id: str, app: Optional[str] = MODDY_APP) -> bool:
    """True when ``module_id`` is forced into pause under ``app``."""
    return module_id in FORCED_PAUSE_BY_APP.get(app or MODDY_APP, ())


def app_of(client: Any) -> str:
    """The application a client (bot / mini-bot) runs as; Moddy by default."""
    manager = getattr(client, "module_manager", None)
    return getattr(manager, "app", None) or MODDY_APP

# --------------------------------------------------------------------------- #
# Generic module state (play / pause / simulation)
#
# Stored in the module's own config dict: ``guilds.data.modules.<id>.state``.
# Absent (or unknown) means ``"active"``, so every config written before this
# key existed keeps running. The dashboard/backend may read and write it.
# --------------------------------------------------------------------------- #
STATE_KEY = "state"
STATE_ACTIVE = "active"
STATE_PAUSED = "paused"
STATE_SIMULATION = "simulation"
ALL_STATES = (STATE_ACTIVE, STATE_PAUSED, STATE_SIMULATION)

# Status of a module on the /config main screen: its state, or this when the
# guild never saved a config for it.
STATUS_NOT_CONFIGURED = "not_configured"
# ...or this when the stored config belongs to another Discord application (a
# mini-bot, see minibots/ownership.py): it runs there, not here.
STATUS_EXTERNAL = "external"


def normalize_state(raw: Any, supports_simulation: bool = False) -> str:
    """Map a stored value to a usable state. Never raises.

    Unknown values fall back to ``active`` (a typo must not silently switch a
    moderation module off), and ``simulation`` is only honoured by modules that
    declare ``SUPPORTS_SIMULATION``.
    """
    if raw == STATE_PAUSED:
        return STATE_PAUSED
    if raw == STATE_SIMULATION and supports_simulation:
        return STATE_SIMULATION
    return STATE_ACTIVE


class ModuleBase(ABC):
    """
    Classe de base pour tous les modules de serveur
    Chaque module doit hériter de cette classe
    """

    # Métadonnées du module (à définir dans chaque sous-classe)
    MODULE_ID: str = "base"  # Identifiant unique du module
    MODULE_NAME: str = "Base Module"  # Nom affiché du module
    MODULE_DESCRIPTION: str = "Base module description"  # Description du module
    MODULE_EMOJI: str = "⚙️"  # Emoji représentant le module
    # Position dans le menu déroulant /config, du plus important (0) au moins
    # important. Fixe et explicite — ne dépend ni de l'ordre de découverte
    # des fichiers (non déterministe) ni du nom affiché (qui varie par
    # module mais ne reflète pas son importance).
    MODULE_ORDER: int = 100

    #: /config entry this module is listed under (None = its own line in the
    #: main menu). Display only: the module keeps its id, config and state.
    #: A group needs ``modules.config.groups.<group>.*`` in every locale and
    #: an icon in ``cogs/config.py::GROUP_EMOJIS``.
    CONFIG_GROUP: Optional[str] = None

    #: Module id whose /config entry and screen also cover this module (None =
    #: its own). Display only, like CONFIG_GROUP: id, stored config and state
    #: stay separate, but /config lists one line, and its state / delete
    #: actions apply to every module of the entry that has a config
    #: (``modules/configs/_common.py::config_family``).
    CONFIG_PARENT: Optional[str] = None
    # True when the module keeps *messages* written in the server language
    # (a verification panel, a ticket panel). Changing the server language in
    # /config → Server settings has to re-post them, exactly like a dashboard
    # push does — see ModuleManager.apply_language_change() and
    # utils/guild_language.py.
    LANGUAGE_DEPENDENT_MESSAGES: bool = False
    # discord.Permissions flag names (e.g. "manage_roles", "ban_members") the
    # BOT itself needs in this guild to run this module's Discord-side
    # actions. Moddy never asks for Administrator (CLAUDE.md #12) — /config
    # checks this list against guild.me.guild_permissions before opening the
    # module's config screen (see modules/configs/_common.py::check_bot_perms).
    # List ONLY what is specific to this module: the baseline (see
    # utils/bot_permissions.BASELINE_BOT_PERMISSIONS) is merged in by
    # required_permissions() for every module that posts messages.
    REQUIRED_BOT_PERMISSIONS: List[str] = []
    # True when the module posts messages in channels (Components V2 + custom
    # emojis): view/send/history/external emojis are then required too. Set to
    # False for modules that never write in a channel (roles, nickname, ...).
    SENDS_MESSAGES: bool = True
    # Baseline permissions this module can live without (degrades, never
    # breaks); they are dropped from the blocking list.
    BASELINE_OPTIONAL: List[str] = []
    # Opt-in third state. A module that sets this True is "running but not
    # acting" in simulation: it keeps ``enabled`` True (so its commands stay
    # visible) and must itself read ``self.is_simulation`` to skip side effects
    # (Automod maps it onto its ``dry_run`` behaviour).
    SUPPORTS_SIMULATION: bool = False
    # True when /config -> Manage offers "Delete configuration" for this
    # module. Off for modules whose config owns things outside the stored row
    # (posted panels, feed subscriptions, scheduled reminders) unless
    # ``before_config_delete`` cleans them up.
    CONFIG_DELETABLE: bool = False
    # True when the module runs in every guild that never saved a config for
    # it, with ``get_default_config()`` (opt-out instead of opt-in). The guild
    # can still pause it (generic state) or narrow it down in /config. An
    # absent or empty stored config then means "defaults, active" everywhere:
    # loading, /config statuses, the Manage panel and dashboard pushes. See
    # docs/guides/MODULE_SYSTEM.md -> "3 quinquies. Modules actifs par défaut".
    DEFAULT_ENABLED: bool = False
    # Machine-readable description of the stored config (a Pydantic model,
    # PLAN §6.4, P2-03). Set it and a shade can read and change the module
    # through `<module>.get_config` / `configure` / `set_state`
    # (services/module_config_actions.py, which must also list the module).
    # None = read-only for the shades. The schema describes the same JSON as
    # the database; `validate_config` stays the final authority. See
    # modules/config_schema.py and docs/guides/MODULE_SYSTEM.md.
    CONFIG_SCHEMA: Optional[Type[Any]] = None

    def __init_subclass__(cls, **kwargs):
        """Wrap every subclass ``load_config`` so the generic state is applied
        however a module reloads itself (manager, or its own bookkeeping write):
        a paused module can never be switched back on by a stray reload."""
        super().__init_subclass__(**kwargs)
        original = cls.__dict__.get("load_config")
        if original is None or getattr(original, "_applies_state", False):
            return

        @functools.wraps(original)
        async def load_config(self, config_data):
            ok = await original(self, config_data)
            self.apply_state(config_data)
            return ok

        load_config._applies_state = True
        cls.load_config = load_config

    @classmethod
    def supported_states(cls) -> List[str]:
        """States an admin may pick for this module, in display order."""
        states = [STATE_ACTIVE]
        if cls.SUPPORTS_SIMULATION:
            states.append(STATE_SIMULATION)
        states.append(STATE_PAUSED)
        return states

    @classmethod
    def required_permissions(cls) -> List[str]:
        """Every permission the module needs: baseline + module list.

        The full list is what an invite link asks for. /config does NOT check it
        all server-wide: ``check_bot_perms`` splits it with
        ``utils.bot_permissions.split_by_scope`` and verifies channel-scoped keys
        (send, webhooks, reactions, pins, threads, slowmode...) in the configured
        channels, guild-scoped keys (manage_roles, kick, ban...) server-wide.
        """
        from utils.bot_permissions import BASELINE_BOT_PERMISSIONS, merge_permissions
        baseline = ([k for k in BASELINE_BOT_PERMISSIONS if k not in cls.BASELINE_OPTIONAL]
                    if cls.SENDS_MESSAGES else [])
        return merge_permissions(baseline, cls.REQUIRED_BOT_PERMISSIONS)

    @classmethod
    def available_in(cls, guild_id: int, app: str = MODDY_APP) -> bool:
        """Whether this module exists at all in ``guild_id`` when run by ``app``.

        True by default. A module restricted to some servers (a feature in
        test, enabled on a list of guild ids) overrides it. When
        False the module is invisible there: absent from /config, never
        loaded, and saves, state changes and dashboard pushes are refused —
        all through :meth:`ModuleManager.is_available`, never an ad-hoc ``if``.
        Must be cheap and pure (no I/O): it runs on every /config render.
        """
        return True

    @classmethod
    def channel_requirements(cls, config: Dict[str, Any]) -> Dict[int, List[str]]:
        """``{channel_id: [permissions]}`` the bot needs in the channels this
        stored config points at. Checked next to the guild-level list so channel
        overwrites that deny the bot are reported up front too. Pure: read the
        config dict only, never the network."""
        return {}

    def __init__(self, bot, guild_id: int):
        """
        Initialise le module pour un serveur spécifique

        Args:
            bot: Instance du bot Moddy
            guild_id: ID du serveur Discord
        """
        self.bot = bot
        self.guild_id = guild_id
        self.config: Dict[str, Any] = {}
        self.enabled = False
        # Generic play/pause state, filled by apply_state() after load_config.
        self.state: str = STATE_ACTIVE

    @property
    def is_paused(self) -> bool:
        return self.state == STATE_PAUSED

    @property
    def is_simulation(self) -> bool:
        return self.state == STATE_SIMULATION

    @classmethod
    async def before_config_delete(cls, bot, guild_id: int) -> None:
        """Run by /config -> Manage right before the stored config is deleted
        (take down what the config owns outside the database). No-op by default."""

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """The stored config as ``CONFIG_SCHEMA`` describes it: defaults filled
        in, legacy shapes migrated, the generic keys (``state``, ``app``) left
        out. Modules with a ``normalize_config`` override it to use it. Pure."""
        config = dict(self.get_default_config())
        config.update({k: v for k, v in (stored or {}).items()
                       if k not in (STATE_KEY, APP_KEY)})
        return config

    async def after_config_change(self, previous: Optional[Dict[str, Any]]) -> None:
        """Hook: a shade's ``<module>.configure`` (or its undo) just saved.

        ``self`` holds the new config; ``previous`` is what was stored before.
        For a module whose config is *visible* in Discord (panel messages),
        do here what its ``/config`` save handler does. No-op by default."""

    @classmethod
    def stored_state(cls, config_data: Optional[Dict[str, Any]]) -> str:
        """State a stored config is in. Override to migrate legacy on/off flags."""
        return normalize_state((config_data or {}).get(STATE_KEY), cls.SUPPORTS_SIMULATION)

    def apply_state(self, config_data: Optional[Dict[str, Any]]) -> None:
        """Read the stored ``state`` and let a paused module stay off.

        Called by the manager right after ``load_config`` (which decides
        ``enabled`` from the config's validity). A paused module keeps its
        loaded config but is forced to ``enabled = False``; resuming simply
        reloads, so validity decides again.
        """
        self.state = self.stored_state(config_data)
        if self.state == STATE_PAUSED or self.is_force_paused:
            self.enabled = False

    @property
    def is_force_paused(self) -> bool:
        """Paused for every guild under this app (FORCED_PAUSE_BY_APP),
        whatever the stored state says."""
        return is_force_paused(self.MODULE_ID, app_of(self.bot))

    async def on_state_change(self, old: str, new: str) -> None:
        """Hook: the state changed (``/config`` button or a dashboard push).

        Not called at boot. ``enable()``/``disable()`` already cover pausing and
        resuming; use this for active <-> simulation or to tidy a panel.
        """

    def count(self, action: str, value: int = 1) -> None:
        """Record that this module actually *did* something.

        Being enabled and being used are different questions, and only the
        second one says whether a feature earns its place. Synchronous and
        unfailing, like every statistic (see docs/infra/STATS.md).
        """
        stats = getattr(self.bot, "stats", None)
        if stats is None:
            return
        stats.incr(
            "module.action", guild_id=self.guild_id, value=value,
            dims={"module": self.MODULE_ID, "action": action},
        )

    @abstractmethod
    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        """
        Charge la configuration du module depuis les données de la DB

        Args:
            config_data: Données de configuration depuis la DB

        Returns:
            True si la configuration est valide, False sinon
        """
        pass

    @abstractmethod
    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        """
        Valide une configuration avant de l'enregistrer

        Args:
            config_data: Données de configuration à valider

        Returns:
            (is_valid, error_message) - True si valide avec None, False avec message d'erreur
        """
        pass

    @abstractmethod
    def get_default_config(self) -> Dict[str, Any]:
        """
        Retourne la configuration par défaut du module

        Returns:
            Dictionnaire de configuration par défaut
        """
        pass

    def get_required_fields(self) -> List[str]:
        """
        Retourne la liste des champs obligatoires du module
        Par défaut, aucun champ n'est obligatoire
        Les sous-classes peuvent override cette méthode

        Returns:
            Liste des clés de configuration obligatoires
        """
        return []

    def get_field_label(self, field_name: str, locale: str = 'en-US') -> str:
        """
        Retourne le label traduit d'un champ pour les messages d'erreur
        Les sous-classes peuvent override cette méthode pour personnaliser les labels

        Args:
            field_name: Nom du champ
            locale: Langue pour la traduction

        Returns:
            Label du champ traduit
        """
        from utils.i18n import t
        # Config keys usually carry an `_id` suffix (`unverified_role_id`)
        # while the panel's i18n section is named after the thing itself
        # (`unverified_role`): try the exact key first, then the bare name.
        # `t()` never raises on a missing key, it returns `[key]`.
        candidates = [field_name]
        if field_name.endswith('_id'):
            candidates.append(field_name[:-3])
        for name in candidates:
            key = f'modules.{self.MODULE_ID}.config.{name}.section_title'
            try:
                label = t(key, locale=locale)
            except Exception:
                continue
            if label and label != f'[{key}]':
                return label
        # Fallback sur le nom brut du champ
        return field_name.replace('_', ' ').title()

    async def enable(self):
        """Active le module"""
        self.enabled = True
        await self.on_enable()
        logger.info(f"Module {self.MODULE_ID} enabled for guild {self.guild_id}")

    async def disable(self):
        """Désactive le module"""
        self.enabled = False
        await self.on_disable()
        logger.info(f"Module {self.MODULE_ID} disabled for guild {self.guild_id}")

    async def on_enable(self):
        """Hook appelé quand le module est activé"""
        pass

    async def on_config_deleted(self) -> None:
        """Hook: the stored config is being deleted from /config
        (:meth:`ModuleManager.delete_module_config`), before the instance is
        disabled. Default: nothing. A failure is logged, never blocks the deletion."""
        pass

    async def on_disable(self):
        """Hook appelé quand le module est désactivé"""
        pass

    def command_hosts(self) -> set:
        """Other servers that need this module's slash commands because of this
        one's configuration (staff answering this server's modmail elsewhere)."""
        return set()

    async def authorize_change(self, previous: Dict[str, Any], new: Dict[str, Any],
                               actor_id: Optional[int], locale: str) -> Optional[str]:
        """Why ``actor_id`` may not save ``new``, in their language, or ``None``.

        For what Manage Server on this guild does not cover (the settings of a
        modmail that live on another server). Runs on every save that goes
        through Moddy, whatever the surface.
        """
        return None

    async def on_external_config_change(self, action: str) -> Dict[str, Any]:
        """Apply the Discord-side consequences of a config change made outside the bot.

        The dashboard and the backend write module configurations straight into
        ``guilds.data.modules.<id>`` and then notify the bot over Redis. Reloading
        the config is not enough for a module whose configuration is *visible* in
        Discord: a panel message to re-post, channel overwrites to re-apply, an
        external service to notify. ``/config`` does that work in its save handler;
        without this hook the same change coming from the dashboard would update
        the database and leave Discord showing the previous setup.

        Called by :meth:`ModuleManager.reload_module` after the new configuration
        has been loaded (``action`` is :data:`EXTERNAL_UPDATED`), or on the outgoing
        instance just before it is dropped (:data:`EXTERNAL_DELETED`) — in that case
        the stored config is already gone, so the hook must only clean up Discord
        and never write anything back.

        Returns a small JSON-serialisable recap relayed to the dashboard.
        """
        return {}

    async def on_config_replaced(self, previous: Dict[str, Any]) -> None:
        """Take down what ``previous`` had in Discord and the new config forgot.

        Called by :meth:`ModuleManager.reload_module` once the pushed config is
        loaded, before :meth:`on_external_config_change`. ``previous`` is the
        config the live instance held: the only trace of a panel that was
        removed, or moved to another channel, from the dashboard.
        """

    async def on_transfer_out(self, to_app: str) -> Dict[str, Any]:
        """This app is handing the module over to ``to_app`` (mini-bots).

        Take down everything this app posted for the module in Discord — a
        panel's buttons only ever reach the application that sent the message,
        so a panel left behind would be dead for the new owner. The stored
        config is NOT gone (the new owner keeps it), so never write anything
        back. Default: the same clean-up as an external deletion.
        """
        return await self.on_external_config_change(EXTERNAL_DELETED)

    async def on_transfer_in(self, from_app: str) -> Dict[str, Any]:
        """This app has just taken the module over from ``from_app``.

        Re-apply the visible half of the configuration under this app: re-post
        the panel, re-apply permissions, resync external services. Default: the
        same work as a dashboard push. A module with more Discord state than a
        panel (messages with buttons in open tickets, ...) overrides it.
        """
        return await self.on_external_config_change(EXTERNAL_UPDATED)


class ModuleManager:
    """
    Gestionnaire central de tous les modules de serveur
    Charge, configure et gère les modules
    """

    def __init__(self, bot, app: str = MODDY_APP):
        """
        Initialise le gestionnaire de modules

        Args:
            bot: Instance du bot Moddy (ou d'un mini-bot)
            app: application qui exécute les modules gérés ici. Moddy et les
                mini-bots partagent la même base : une config stockée n'est
                chargée que par l'application qui la possède (clé ``app``,
                voir minibots/ownership.py).
        """
        self.bot = bot
        self.app = app
        self.registered_modules: Dict[str, Type[ModuleBase]] = {}  # module_id -> Module class
        self.active_modules: Dict[int, Dict[str, ModuleBase]] = {}  # guild_id -> {module_id -> Module instance}
        # Optional async gate deciding whether a DEFAULT_ENABLED module may run
        # its defaults in a guild (mini-bots: not where Moddy already does).
        # Signature: (guild_id, module_class) -> bool. None = always.
        self.default_gate = None
        # (guild_id, module_id) -> monotonic deadline: modules just released to
        # another app, kept unloaded while the ownership write lands (a lazy
        # reload in between would otherwise start them again).
        self._suspended: Dict[tuple, float] = {}
        # module_id -> the other servers its commands were last published on.
        self._command_hosts: Dict[str, set] = {}

    def command_hosts(self, module_id: str) -> set:
        """Every server that needs this module's commands for another one."""
        hosts = set()
        for modules in list(self.active_modules.values()):
            module = modules.get(module_id)
            if module is not None and module.enabled:
                hosts |= module.command_hosts()
        return hosts

    def suspend(self, guild_id: int, module_id: str, seconds: float = 60.0) -> None:
        import time
        self._suspended[(guild_id, module_id)] = time.monotonic() + seconds

    def is_suspended(self, guild_id: int, module_id: str) -> bool:
        import time
        deadline = self._suspended.get((guild_id, module_id))
        if deadline is None:
            return False
        if time.monotonic() >= deadline:
            self._suspended.pop((guild_id, module_id), None)
            return False
        return True

    def is_available(self, module_id: str, guild_id: Optional[int]) -> bool:
        """True when ``module_id`` is registered and exists in ``guild_id``
        (see :meth:`ModuleBase.available_in`). A failing check means "not
        available": a restricted module must never leak in by accident."""
        module_class = self.registered_modules.get(module_id)
        if module_class is None:
            return False
        if guild_id is None:
            return True
        try:
            return bool(module_class.available_in(guild_id, self.app))
        except Exception as e:
            logger.error(f"[FAIL] available_in of {module_id} failed for guild {guild_id}: {e}")
            return False

    def owns(self, config: Optional[Dict[str, Any]]) -> bool:
        """True when this app runs ``config`` (an empty config belongs to nobody)."""
        return not is_foreign(config, self.app)

    def effective_config(self, module_id: str,
                         config: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """The config a module runs with: the stored one, or — for a
        ``DEFAULT_ENABLED`` module never configured (absent or ``{}``) — its
        defaults. None when the module is unknown, simply not configured, or
        owned by another application (it runs there, not here)."""
        if config:
            return config if self.owns(config) else None
        module_class = self.registered_modules.get(module_id)
        if module_class is not None and module_class.DEFAULT_ENABLED:
            return module_class(self.bot, 0).get_default_config()
        return config

    async def _load_default_modules(self, guild_id: int,
                                    stored: Optional[Dict[str, Any]] = None) -> None:
        """Instantiate every DEFAULT_ENABLED module the guild has no config for.

        ``stored`` is the guild's ``data.modules`` when the caller already has
        it: a module whose config belongs to another app is not "unconfigured"
        here — that app runs it, and running the defaults too would double it.
        """
        loaded = self.active_modules.setdefault(guild_id, {})
        if stored is None:
            try:
                guild_data = await self.bot.db.get_guild(guild_id)
                stored = self.stored_modules(guild_data, guild_id)
            except Exception as e:
                logger.error(f"[FAIL] Could not read modules of guild {guild_id}: {e}")
                return
        for module_id, module_class in self.registered_modules.items():
            if not module_class.DEFAULT_ENABLED or module_id in loaded:
                continue
            if not self.is_available(module_id, guild_id):
                continue
            try:
                if is_foreign(stored.get(module_id), self.app):
                    continue
                if self.default_gate is not None:
                    try:
                        if not await self.default_gate(guild_id, module_class):
                            continue
                    except Exception as e:
                        logger.error(f"[FAIL] Default gate failed for {module_id} in {guild_id}: {e}")
                        continue
                module_instance = module_class(self.bot, guild_id)
                if await self._load_instance(module_instance, module_instance.get_default_config()):
                    loaded[module_id] = module_instance
                    if module_instance.enabled:
                        await module_instance.enable()
            except Exception as e:  # one module never stops the others
                logger.error(f"[FAIL] Default module {module_id} failed to start in guild "
                             f"{guild_id}: {e}", exc_info=True)
                loaded.pop(module_id, None)

    async def _load_instance(self, module: ModuleBase, config: Dict[str, Any]) -> bool:
        """``load_config`` + the generic state, the only way configs get loaded."""
        ok = await module.load_config(config)
        module.apply_state(config)
        return ok

    @staticmethod
    def stored_modules(guild_data: Any, guild_id: Any = None) -> Dict[str, Any]:
        """``data.modules`` of a guild row, whatever shape the row has.

        A missing row, ``data`` / ``modules`` that are not objects, or one module
        config that is not an object (hand-edited JSON, a bad dashboard push)
        must never explode a load or a /config screen: the offending entry is
        dropped with ONE warning and the module simply loads from its defaults.
        """
        data = guild_data.get('data') if isinstance(guild_data, dict) else None
        modules = data.get('modules') if isinstance(data, dict) else None
        if not isinstance(modules, dict):
            if modules not in (None, {}):
                logger.warning(f"[Modules] guild {guild_id}: stored 'modules' is "
                               f"{type(modules).__name__}, ignored")
            return {}
        clean: Dict[str, Any] = {}
        for module_id, config in modules.items():
            if config is None or isinstance(config, dict):
                clean[module_id] = config
            else:
                logger.warning(f"[Modules] guild {guild_id}: stored config of {module_id} is "
                               f"{type(config).__name__}, loaded as defaults")
        return clean

    def register_module(self, module_class: Type[ModuleBase]):
        """
        Enregistre un nouveau type de module

        Args:
            module_class: Classe du module à enregistrer
        """
        if not issubclass(module_class, ModuleBase):
            raise ValueError(f"{module_class} must inherit from ModuleBase")

        module_id = module_class.MODULE_ID
        if is_module_disabled(module_id):
            logger.info(f"Module {module_id} is temporarily disabled — skipping registration")
            return

        if module_id in self.registered_modules:
            logger.warning(f"[WARN] Module {module_id} already registered, overwriting")

        self.registered_modules[module_id] = module_class
        logger.info(f"Module registered: {module_id} ({module_class.MODULE_NAME})")

    def get_available_modules(self, guild_id: Optional[int] = None) -> List[Dict[str, str]]:
        """
        Retourne la liste de tous les modules disponibles

        Args:
            guild_id: when given, only the modules that exist in this guild
                (:meth:`is_available`) — what /config lists.

        Returns:
            Liste de dictionnaires avec les informations des modules
        """
        # Sort by MODULE_ORDER (most important first) so the /config module
        # picker has a fixed position per module — not the display name
        # (which doesn't reflect importance) nor the filesystem discovery
        # order (which is not deterministic across restarts).
        return [
            {
                'id': module_class.MODULE_ID,
                'name': module_class.MODULE_NAME,
                'description': module_class.MODULE_DESCRIPTION,
                'emoji': module_class.MODULE_EMOJI,
                'group': module_class.CONFIG_GROUP,
                'parent': module_class.CONFIG_PARENT,
            }
            for module_class in sorted(
                self.registered_modules.values(),
                key=lambda m: (m.MODULE_ORDER, m.MODULE_NAME.lower()),
            )
            if guild_id is None or self.is_available(module_class.MODULE_ID, guild_id)
        ]

    async def get_module_instance(self, guild_id: int, module_id: str) -> Optional[ModuleBase]:
        """
        Récupère l'instance d'un module pour un serveur

        Args:
            guild_id: ID du serveur
            module_id: ID du module

        Returns:
            Instance du module ou None si non trouvé
        """
        if guild_id not in self.active_modules:
            # Cache vidé (ex. event Pub/Sub "module_updated" du dashboard) :
            # on relit la config depuis la DB au lieu de rester aveugle.
            await self.load_guild_modules(guild_id)

        return self.active_modules.get(guild_id, {}).get(module_id)

    async def _hold_force_paused(self, guild_id: int, module_id: str,
                                 stored: Any) -> tuple:
        """Refuse a config change made elsewhere while ``module_id`` is
        force-paused here (FORCED_PAUSE_BY_APP). Returns ``(config, reverted)``.

        The dashboard writes straight to the database, so the bot cannot stop
        the write; it puts back the config it first saw in this process (the
        startup load) instead. Only changes to a config this app runs are
        refused: another app's config (the AltGuard mini-bot keeps running the
        module) moves freely, and the snapshot follows it.
        """
        if not is_force_paused(module_id, self.app):
            return stored, False
        snapshots = self.__dict__.setdefault("_force_paused_configs", {})
        key = (guild_id, module_id)
        current = copy.deepcopy(stored) if stored else {}
        if key not in snapshots:
            snapshots[key] = current
            return stored, False
        snapshot = snapshots[key]
        if current == snapshot:
            return stored, False
        ours_now = bool(current) and self.owns(current)
        ours_before = bool(snapshot) and self.owns(snapshot)
        if not ours_now and not (ours_before and not current):
            snapshots[key] = current  # another app's config: not ours to hold
            return stored, False
        try:
            await self.bot.db.update_guild_data(
                guild_id, f"modules.{module_id}", copy.deepcopy(snapshot))
        except Exception as e:  # the instance stays paused whatever the DB holds
            logger.error(f"[FAIL] Could not restore force-paused {module_id} config "
                         f"for guild {guild_id}: {e}")
            return copy.deepcopy(snapshot), False
        logger.warning(f"[Modules] {module_id} is force-paused on {self.app}: change "
                       f"refused and config restored for guild {guild_id}")
        return copy.deepcopy(snapshot), True

    async def load_guild_modules(self, guild_id: int):
        """
        Charge tous les modules configurés pour un serveur depuis la DB

        Args:
            guild_id: ID du serveur
        """
        if not self.bot.db:
            logger.warning("[WARN] No database connection, cannot load modules")
            return

        try:
            # Récupère les données du serveur
            guild_data = await self.bot.db.get_guild(guild_id)
            modules_config = self.stored_modules(guild_data, guild_id)

            # Migre les configurations stockées sous un ancien module id
            modules_config = await self._migrate_legacy_ids(guild_id, modules_config)

            # Force-paused modules: the first load records the stored config,
            # a later one puts it back if the dashboard changed it meanwhile.
            for module_id in FORCED_PAUSE_BY_APP.get(self.app, ()):
                held, _ = await self._hold_force_paused(
                    guild_id, module_id, modules_config.get(module_id))
                if held:
                    modules_config[module_id] = held
                else:
                    modules_config.pop(module_id, None)

            # Initialise le dictionnaire pour ce serveur
            if guild_id not in self.active_modules:
                self.active_modules[guild_id] = {}

            # Charge chaque module configuré. Chaque module est isolé : un
            # load_config / enable qui lève ne doit pas empêcher les autres.
            for module_id, config_data in modules_config.items():
                try:
                    await self._load_one_stored_module(guild_id, module_id, config_data)
                except Exception as e:
                    logger.error(f"[FAIL] Module {module_id} failed to load for guild "
                                 f"{guild_id}: {e}", exc_info=True)
                    self.active_modules[guild_id].pop(module_id, None)

            # Opt-out modules run with their defaults where nothing is stored.
            await self._load_default_modules(guild_id, modules_config)

            logger.info(f"Loaded {len(self.active_modules[guild_id])} modules for guild {guild_id}")

        except Exception as e:
            logger.error(f"[FAIL] Error loading modules for guild {guild_id}: {e}", exc_info=True)

    async def _load_one_stored_module(self, guild_id: int, module_id: str,
                                      config_data: Optional[Dict[str, Any]]) -> None:
        """Load (and enable) ONE stored module config; raises on failure so the
        caller can isolate it."""
        if module_id not in self.registered_modules:
            # Ignore silently old/obsolete module configurations
            # This can happen when modules are renamed or removed
            logger.debug(f"Skipping module {module_id} (configured but not registered - likely obsolete)")
            return
        if (not self.owns(config_data) or self.is_suspended(guild_id, module_id)
                or not self.is_available(module_id, guild_id)):
            # Another application (a mini-bot) runs this one here, or the
            # module does not exist in this guild (available_in).
            stale = self.active_modules[guild_id].pop(module_id, None)
            if stale is not None:
                try:
                    await stale.disable()
                except Exception:
                    pass
            return

        # Crée une instance du module
        module_class = self.registered_modules[module_id]
        module_instance = module_class(self.bot, guild_id)

        # Charge la configuration (absent / vide = valeurs par défaut)
        if await self._load_instance(module_instance, config_data or {}):
            self.active_modules[guild_id][module_id] = module_instance
            # Active le module si la config est valide (enabled est déterminé dans load_config)
            if module_instance.enabled:
                await module_instance.enable()
            logger.info(f"Module loaded: {module_id} (guild: {guild_id}, enabled: {module_instance.enabled})")
        else:
            logger.error(f"[FAIL] Failed to load module {module_id} for guild {guild_id}")

    async def _migrate_legacy_ids(self, guild_id: int,
                                  modules_config: Dict[str, Any]) -> Dict[str, Any]:
        """Rewrite configs stored under a renamed module id (in DB and in memory).

        A renamed module would otherwise silently lose its stored configuration
        (the old key is no longer a registered module, so it is skipped). The
        migration runs once per guild: the old key is copied to the new id and
        then emptied. An existing config under the new id always wins.
        """
        migrated = dict(modules_config)
        for old_id, new_id in LEGACY_MODULE_IDS.items():
            legacy = migrated.get(old_id)
            if not legacy or migrated.get(new_id):
                continue
            try:
                await self.bot.db.update_guild_data(guild_id, f"modules.{new_id}", legacy)
                await self.bot.db.update_guild_data(guild_id, f"modules.{old_id}", {})
            except Exception as e:
                logger.error(f"[FAIL] Could not migrate module {old_id} -> {new_id} "
                             f"for guild {guild_id}: {e}")
                continue
            migrated[new_id] = legacy
            migrated.pop(old_id, None)
            logger.info(f"Migrated module config {old_id} -> {new_id} for guild {guild_id}")
        return migrated

    async def reload_module(self, guild, module_id: str, *,
                           action: str = EXTERNAL_UPDATED) -> Dict[str, Any]:
        """Re-read one module's config from the DB and apply the change in Discord.

        This is the entry point for a configuration pushed by the backend or the
        dashboard (Redis ``module_updated`` event, or the ``update_panel`` task on
        the ``moddy:tasks`` stream). Dropping the guild cache is not enough on its
        own: the cache only makes the bot *read* the new values, while the visible
        half of a configuration — a verification panel, channel overwrites — has to
        be re-applied, which is what the module's ``on_external_config_change``
        hook does.

        Args:
            guild: guild id, or a ``discord.Guild``
            module_id: module to reload
            action: :data:`EXTERNAL_UPDATED` or :data:`EXTERNAL_DELETED`

        Returns:
            ``{"ok": bool, ...}`` — the recap relayed back to the dashboard.
        """
        guild_id = getattr(guild, 'id', guild)
        try:
            guild_id = int(guild_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid_guild"}

        if module_id not in self.registered_modules:
            return {"ok": False, "error": "unknown_module"}
        if not self.is_available(module_id, guild_id):
            stale = self.active_modules.get(guild_id, {}).pop(module_id, None)
            if stale is not None:
                try:
                    await stale.disable()
                except Exception as e:
                    logger.error(f"[FAIL] Error disabling {module_id} for guild {guild_id}: {e}")
            return {"ok": False, "error": "unavailable"}
        if not self.bot.db:
            return {"ok": False, "error": "no_database"}

        try:
            config = await self.get_module_config(guild_id, module_id) or {}
        except Exception as e:
            logger.error(f"[FAIL] Could not read {module_id} config for guild {guild_id}: {e}")
            return {"ok": False, "error": "config_unreadable"}

        # Force-paused here: a dashboard change is put back, and refused.
        config, reverted = await self._hold_force_paused(guild_id, module_id, config)
        config = config or {}
        if reverted:
            return {"ok": False, "error": "force_paused", "reverted": True}

        # Owned by another application: it is not ours to apply. Drop whatever
        # instance we still hold (without touching Discord — the owner's
        # panel is the owner's) and tell the caller who runs it.
        if not self.owns(config):
            stale = self.active_modules.get(guild_id, {}).pop(module_id, None)
            if stale is not None:
                try:
                    await stale.disable()
                except Exception as e:
                    logger.error(f"[FAIL] Error disabling {module_id} for guild {guild_id}: {e}")
                await self._sync_module_commands(guild_id, module_id)
            return {"ok": False, "error": "foreign_app", "app": config_app(config)}

        # ``delete_module_config`` stores an empty object rather than removing the
        # key, so an empty config *is* a deletion however the event labelled it —
        # except for a default-enabled module, which goes back to its defaults.
        if not config and self.registered_modules[module_id].DEFAULT_ENABLED:
            config = self.effective_config(module_id, config)
            action = EXTERNAL_UPDATED
        if not config:
            action = EXTERNAL_DELETED

        # The outgoing instance still holds what the new config no longer carries
        # — the id of the panel message to take down. Rebuild one from the stored
        # config when the cache is cold (a restart between the two events), so a
        # deletion right after a restart still cleans up Discord.
        #
        # A guild whose modules were never loaded (bot restarted, or
        # unload_guild_modules ran and nothing repopulated it yet) is not the
        # same as one genuinely holding no instance for this module: warm it
        # the same way get_module_instance() does before deciding there is
        # nothing to clean up.
        if guild_id not in self.active_modules:
            await self.load_guild_modules(guild_id)
        module = self.active_modules.get(guild_id, {}).get(module_id)
        cached = module is not None
        if module is None and (config or action == EXTERNAL_UPDATED):
            module = self.registered_modules[module_id](self.bot, guild_id)
            if config:
                await self._load_instance(module, config)

        if action == EXTERNAL_DELETED:
            if module is None:
                logger.warning(
                    f"[Modules] {module_id} deleted for guild {guild_id} but no instance "
                    f"was cached: anything it left in Discord stays there"
                )
                return {"ok": True, "action": action, "cleaned": False}
            recap = await self._run_external_hook(module, action, guild_id, module_id)
            try:
                await module.disable()
            except Exception as e:
                logger.error(f"[FAIL] Error disabling {module_id} for guild {guild_id}: {e}")
            self.active_modules.get(guild_id, {}).pop(module_id, None)
            # AFTER the instance is dropped: the command sync asks the cache
            # whether the module is still enabled, and the outgoing instance
            # would still answer yes.
            await self._sync_module_commands(guild_id, module_id)
            logger.info(f"Module {module_id} unloaded for guild {guild_id} (external delete)")
            return {"ok": True, "action": action, "cleaned": True, **recap}

        old_state = module.state if cached else None
        previous = copy.deepcopy(module.config) if cached else None
        if not await self._load_instance(module, config):
            logger.error(f"[FAIL] Could not load pushed {module_id} config for guild {guild_id}")
            return {"ok": False, "error": "invalid_config"}

        self.active_modules.setdefault(guild_id, {})[module_id] = module
        if module.enabled:
            await module.enable()
        else:
            await module.disable()

        if old_state is not None and old_state != module.state:
            await self._notify_state_change(module, old_state, module.state)

        if previous:
            try:
                await module.on_config_replaced(previous)
            except Exception as e:
                logger.error(f"[FAIL] {module_id}.on_config_replaced failed for guild "
                             f"{guild_id}: {e}", exc_info=True)
        recap = await self._run_external_hook(module, action, guild_id, module_id)
        await self._sync_module_commands(guild_id, module_id)
        logger.info(
            f"Module {module_id} reloaded from a pushed config for guild {guild_id} "
            f"(enabled: {module.enabled})"
        )
        return {"ok": True, "action": action, "enabled": module.enabled,
                "state": module.state, **recap}

    async def apply_language_change(self, guild_id: int) -> Dict[str, Any]:
        """Re-apply what the server language is *baked into* after it changed.

        Most of the bot reads the language when it writes a message, so a new
        language simply takes effect. A panel is different: it is a message
        already sitting in a channel, written in the previous language, and
        only a re-post brings it in line. Those modules declare themselves
        with ``LANGUAGE_DEPENDENT_MESSAGES`` and are reloaded here through the
        same path a dashboard push uses.

        Returns ``{module_id: recap}`` for the modules that were refreshed.
        """
        recaps: Dict[str, Any] = {}
        for module_id, module_class in self.registered_modules.items():
            if not getattr(module_class, 'LANGUAGE_DEPENDENT_MESSAGES', False):
                continue
            try:
                config = await self.get_module_config(guild_id, module_id)
            except Exception as e:
                logger.error(f"[FAIL] Could not read {module_id} config for guild "
                             f"{guild_id} on a language change: {e}")
                continue
            if not config:
                continue  # nothing posted in Discord, nothing to re-post
            recaps[module_id] = await self.reload_module(
                guild_id, module_id, action=EXTERNAL_UPDATED)
        return recaps

    async def _sync_module_commands(self, guild_id: int, module_id: str) -> None:
        """Publish/unpublish a module's slash commands after a config change.

        A module can own guild commands that must only exist where it is
        enabled (``/ticket``). Enabling or disabling it therefore changes the
        guild's command tree, and nothing else in the save path would notice.
        The bot skips the sync itself when the enabled set did not change, so
        this is safe to call after every save.
        """
        if module_id not in getattr(self.bot, 'module_slash_commands', {}):
            return
        try:
            await self.bot.resync_module_commands(guild_id)
            hosts = self.command_hosts(module_id)
            changed = hosts ^ self._command_hosts.get(module_id, set())
            self._command_hosts[module_id] = hosts
            for host_id in changed - {guild_id}:
                if self.bot.get_guild(host_id) is not None:
                    await self.bot.resync_module_commands(host_id)
        except Exception as e:
            logger.error(f"[FAIL] Could not re-sync {module_id} commands for guild "
                         f"{guild_id}: {e}")

    async def _run_external_hook(self, module: ModuleBase, action: str,
                                 guild_id: int, module_id: str) -> Dict[str, Any]:
        """Run ``on_external_config_change`` without letting it break the reload.

        The config is already stored and loaded by the time the hook runs, so a
        failure to re-post a panel must be reported, not turned into a failed
        reload that would leave the bot reading stale values.
        """
        try:
            return await module.on_external_config_change(action) or {}
        except Exception as e:
            logger.error(
                f"[FAIL] {module_id}.on_external_config_change failed for guild "
                f"{guild_id}: {e}", exc_info=True,
            )
            return {"hook_error": str(e)}

    async def unload_guild_modules(self, guild_id: int):
        """Remove guild module cache so next access reloads from DB."""
        if guild_id in self.active_modules:
            for module in self.active_modules[guild_id].values():
                try:
                    await module.disable()
                except Exception:
                    pass
            del self.active_modules[guild_id]

    async def _blocked_as_new_module(self, guild_id: int, module_id: str,
                                     actor_id: Optional[int] = None) -> Optional[str]:
        """Return an error message when a *new* module may not be configured.

        A global ``limited`` sanction (Moddy-team) leaves the modules a server
        already configured running, but forbids setting up any module that was
        never configured before. A ``suspended`` subject is blocked outright by
        the interaction gate, so it never reaches this point — but the check
        covers it anyway for the dashboard-driven paths.
        """
        from utils import global_sanctions
        from utils.i18n import t

        try:
            level = await global_sanctions.get_context_level(
                self.bot, user_id=actor_id, guild_id=guild_id)
        except Exception as e:
            logger.error(f"Global sanction check failed for guild {guild_id}: {e}")
            return None  # fail open — a lookup error must not break /config

        if not global_sanctions.at_least(level, global_sanctions.GlobalLevel.LIMITED):
            return None

        # A default-enabled module already runs here: tuning it is not new.
        module_class = self.registered_modules.get(module_id)
        if module_class is not None and module_class.DEFAULT_ENABLED:
            return None

        # Already configured? Then it is not a new module — let it through.
        # A deleted config is stored as ``{}``, which counts as "never set up".
        existing = await self.get_module_config(guild_id, module_id)
        if existing:
            return None

        from utils.guild_language import guild_locale
        locale = await guild_locale(self.bot, guild_id)
        return t('global_sanctions.limited.no_new_modules', locale=locale)

    async def save_module_config(self, guild_id: int, module_id: str,
                                 config_data: Dict[str, Any],
                                 actor_id: Optional[int] = None,
                                 locale: Optional[str] = None) -> tuple[bool, Optional[str]]:
        """
        Sauvegarde la configuration d'un module dans la DB

        Args:
            guild_id: ID du serveur
            module_id: ID du module
            config_data: Configuration à sauvegarder
            actor_id: ID de l'utilisateur à l'origine du changement (optionnel) —
                une limitation globale le concernant bloque les nouveaux modules
                comme si le serveur était limité
            locale: langue de la personne qui enregistre (optionnel) — le
                message "champs obligatoires" lui est adressé en privé ; sans
                elle, la langue du serveur est utilisée

        Returns:
            (success, error_message)
        """
        if not self.bot.db:
            return False, await self._save_failed_message(guild_id)

        # Vérifie que le module existe
        if module_id not in self.registered_modules:
            return False, f"Module {module_id} not found"
        if not self.is_available(module_id, guild_id):
            from utils.i18n import t
            return False, t('modules.config.errors.module_unavailable', locale=locale or 'en-US')

        # Sanction globale "limité" : le serveur (ou l'auteur) garde ses modules
        # déjà configurés mais ne peut plus en configurer de NOUVEAUX.
        blocked = await self._blocked_as_new_module(guild_id, module_id, actor_id)
        if blocked:
            return False, blocked

        try:
            # Crée une instance temporaire du module
            module_class = self.registered_modules[module_id]
            temp_instance = module_class(self.bot, guild_id)

            # The generic state is not part of any module's own schema: carry
            # the stored one over (a config view rebuilt from defaults would
            # otherwise silently resume a paused module) and keep it out of
            # validation.
            config_data = dict(config_data)
            previous = await self.get_module_config(
                guild_id, module_id, raise_errors=True) or {}
            # A config another application runs is not editable from here:
            # it has to be transferred first (manual handoff, never a silent
            # takeover — see minibots/ownership.py).
            if not self.owns(previous):
                from utils.guild_language import guild_locale
                from utils.i18n import t
                from minibots.spec import app_display_name
                locale = locale or await guild_locale(self.bot, guild_id)
                owner = app_display_name(config_app(previous))
                if self.app == MODDY_APP:
                    return False, t('modules.config.external.save_refused', locale=locale,
                                    app=owner)
                # A mini-bot: the `minibots.*` key keeps "Moddy" as a name.
                from config import command_label
                return False, t('minibots.transfer.save_refused', locale=locale, app=owner,
                                bot=app_display_name(self.app),
                                module=module_class.MODULE_NAME,
                                config=command_label('config'))
            if STATE_KEY not in config_data and STATE_KEY in previous:
                config_data[STATE_KEY] = previous[STATE_KEY]
            state_value = config_data.pop(STATE_KEY, None)
            # Ownership is not part of any module's schema either.
            config_data.pop(APP_KEY, None)

            # Vérifie que tous les champs obligatoires sont remplis
            required_fields = temp_instance.get_required_fields()
            missing_fields = []

            for field in required_fields:
                # Vérifie si le champ est présent et non vide
                if field not in config_data or config_data[field] is None:
                    missing_fields.append(field)

            if missing_fields:
                # Read privately by whoever pressed Save: their language when
                # the caller passed it, else the server language.
                if not locale:
                    from utils.guild_language import guild_locale
                    locale = await guild_locale(self.bot, guild_id)

                # Construit le message d'erreur avec les labels traduits
                from utils.i18n import t
                field_labels = [temp_instance.get_field_label(field, locale) for field in missing_fields]
                fields_str = "\n• ".join(field_labels)

                error_msg = t('modules.config.errors.required_fields', locale=locale, fields=fields_str)
                return False, error_msg

            # Valide la configuration (permissions, existence des ressources, etc.)
            refusal = await temp_instance.authorize_change(
                previous, config_data, actor_id, locale or 'en-US')
            if refusal:
                return False, refusal

            is_valid, error_msg = await temp_instance.validate_config(config_data)

            if not is_valid:
                return False, error_msg

            if state_value is not None:
                config_data[STATE_KEY] = state_value
            config_data = stamp(config_data, self.app)

            # S'assure que le serveur existe dans la DB
            await self.bot.db.get_guild(guild_id)

            # Sauvegarde dans la DB
            await self.bot.db.update_guild_data(
                guild_id,
                f"modules.{module_id}",
                config_data
            )

            logger.info(f"Config saved to DB for module {module_id} in guild {guild_id}: {config_data}")

            # Met à jour ou crée l'instance active
            if guild_id not in self.active_modules:
                self.active_modules[guild_id] = {}

            # Crée ou met à jour l'instance
            if module_id in self.active_modules[guild_id]:
                # Met à jour l'instance existante
                module_instance = self.active_modules[guild_id][module_id]
                await self._load_instance(module_instance, config_data)
            else:
                # Crée une nouvelle instance
                module_instance = module_class(self.bot, guild_id)
                await self._load_instance(module_instance, config_data)
                self.active_modules[guild_id][module_id] = module_instance

            # Active/désactive selon la validité de la config (enabled est déterminé dans load_config)
            if module_instance.enabled:
                await module_instance.enable()
            else:
                await module_instance.disable()

            logger.info(f"Configuration saved for module {module_id} in guild {guild_id} (enabled: {module_instance.enabled})")

            # A module that owns slash commands has just appeared in (or
            # vanished from) this guild's command tree.
            await self._sync_module_commands(guild_id, module_id)
            return True, None

        except Exception as e:
            # Database outage, malformed input, a module bug: the panel gets a
            # clean localized sentence (never the raw exception) and stays usable.
            logger.error(f"[FAIL] Error saving module config: {e}", exc_info=True)
            return False, await self._save_failed_message(guild_id)

    async def _save_failed_message(self, guild_id: int) -> str:
        """Localized "could not save, nothing changed" (never raises)."""
        from utils.i18n import t
        locale = "en-US"
        try:
            from utils.guild_language import guild_locale
            locale = await asyncio.wait_for(guild_locale(self.bot, guild_id), timeout=1.5)
        except Exception:  # noqa: BLE001 - the outage that broke the save may break this too
            pass
        return t('modules.config.errors.save_failed', locale=locale)

    async def delete_module_config(self, guild_id: int, module_id: str) -> bool:
        """
        Supprime la configuration d'un module

        Args:
            guild_id: ID du serveur
            module_id: ID du module

        Returns:
            True si succès, False sinon
        """
        if not self.bot.db:
            return False

        try:
            # Never delete another application's configuration.
            if not self.owns(await self.get_module_config(guild_id, module_id)):
                logger.warning(f"Refusing to delete {module_id} of guild {guild_id}: "
                               f"owned by another app")
                return False

            # Désactive le module s'il est actif
            if guild_id in self.active_modules and module_id in self.active_modules[guild_id]:
                module_instance = self.active_modules[guild_id][module_id]
                try:
                    await module_instance.on_config_deleted()
                except Exception as hook_error:
                    logger.warning(f"on_config_deleted failed for {module_id} in guild "
                                   f"{guild_id}: {hook_error}")
                await module_instance.disable()
                del self.active_modules[guild_id][module_id]

            # Supprime de la DB en mettant un objet vide
            await self.bot.db.update_guild_data(
                guild_id,
                f"modules.{module_id}",
                {}
            )

            logger.info(f"Configuration deleted for module {module_id} in guild {guild_id}")

            # A default-enabled module is not gone, it is back to its defaults.
            if guild_id in self.active_modules:
                await self._load_default_modules(guild_id)

            # Its commands must disappear from the guild along with it.
            await self._sync_module_commands(guild_id, module_id)
            return True

        except Exception as e:
            logger.error(f"[FAIL] Error deleting module config: {e}", exc_info=True)
            return False

    # ----------------------------------------------------------------- #
    # Generic state API (play / pause / simulation)
    # ----------------------------------------------------------------- #

    async def _notify_state_change(self, module: ModuleBase, old: str, new: str) -> None:
        try:
            await module.on_state_change(old, new)
        except Exception as e:
            logger.error(f"[FAIL] {module.MODULE_ID}.on_state_change failed for guild "
                         f"{module.guild_id}: {e}", exc_info=True)

    async def get_module_state(self, guild_id: int, module_id: str) -> Optional[str]:
        """``active`` / ``paused`` / ``simulation``, or None if never configured.

        Reads the stored config (the source of truth, also written by the
        dashboard), so it is right even when the instance cache is cold.
        """
        module_class = self.registered_modules.get(module_id)
        if module_class is None:
            return None
        stored = await self.get_module_config(guild_id, module_id)
        if not self.owns(stored):
            return STATUS_EXTERNAL
        config = self.effective_config(module_id, stored)
        if not config:
            return None
        return module_class.stored_state(config)

    async def get_module_statuses(self, guild_id: int) -> Dict[str, str]:
        """``{module_id: state or STATUS_NOT_CONFIGURED}`` for every module, one DB read."""
        statuses = {mid: STATUS_NOT_CONFIGURED for mid in self.registered_modules}
        if not self.bot.db:
            return statuses
        try:
            guild_data = await self.bot.db.get_guild(guild_id)
            stored = self.stored_modules(guild_data, guild_id)
        except Exception as e:
            logger.error(f"[FAIL] Could not read module states for guild {guild_id}: {e}")
            return statuses
        for module_id, module_class in self.registered_modules.items():
            try:
                config = stored.get(module_id)
                for old_id, new_id in LEGACY_MODULE_IDS.items():
                    if not config and new_id == module_id:
                        config = stored.get(old_id)
                if not self.owns(config):
                    statuses[module_id] = STATUS_EXTERNAL
                    continue
                config = self.effective_config(module_id, config)
                if config:
                    statuses[module_id] = module_class.stored_state(config)
            except Exception as e:  # one bad stored config never hides the others
                logger.warning(f"[Modules] status of {module_id} unreadable in guild "
                               f"{guild_id}: {e}")
        return statuses

    async def get_foreign_modules(self, guild_id: int) -> Dict[str, str]:
        """``{module_id: owning app}`` for the registered modules another
        application runs in this guild (one DB read)."""
        if not self.bot.db:
            return {}
        try:
            guild_data = await self.bot.db.get_guild(guild_id)
            stored = self.stored_modules(guild_data, guild_id)
        except Exception as e:
            logger.error(f"[FAIL] Could not read module owners for guild {guild_id}: {e}")
            return {}
        return {
            module_id: config_app(config)
            for module_id, config in stored.items()
            if module_id in self.registered_modules and is_foreign(config, self.app)
        }

    # ----------------------------------------------------------------- #
    # Ownership handoff between applications (Moddy <-> mini-bots)
    # The orchestration (locks, the other process, logs) lives in
    # services/module_transfer.py; these are the two local halves.
    # ----------------------------------------------------------------- #

    async def release_module(self, guild_id: int, module_id: str,
                             to_app: str) -> Dict[str, Any]:
        """Stop running ``module_id`` here and take its Discord side down.

        Called on the CURRENT owner right before ownership moves to ``to_app``.
        The stored config is kept as is (the new owner inherits it).
        """
        module_class = self.registered_modules.get(module_id)
        if module_class is None:
            return {"ok": False, "error": "unknown_module"}
        if guild_id not in self.active_modules:
            await self.load_guild_modules(guild_id)
        module = self.active_modules.get(guild_id, {}).get(module_id)
        if module is None:
            config = await self.get_module_config(guild_id, module_id)
            if not config:
                return {"ok": True, "released": False}
            module = module_class(self.bot, guild_id)
            await self._load_instance(module, config)
        try:
            recap = await module.on_transfer_out(to_app) or {}
        except Exception as e:
            logger.error(f"[FAIL] {module_id}.on_transfer_out failed for guild "
                         f"{guild_id}: {e}", exc_info=True)
            recap = {"hook_error": str(e)}
        try:
            await module.disable()
        except Exception as e:
            logger.error(f"[FAIL] Error disabling {module_id} for guild {guild_id}: {e}")
        self.active_modules.get(guild_id, {}).pop(module_id, None)
        self.suspend(guild_id, module_id)
        await self._sync_module_commands(guild_id, module_id)
        logger.info(f"Module {module_id} released to {to_app} in guild {guild_id}")
        return {"ok": True, "released": True, **recap}

    async def adopt_module(self, guild_id: int, module_id: str,
                           from_app: str) -> Dict[str, Any]:
        """Start running ``module_id`` here once the stored config is ours.

        Called on the NEW owner after the ``app`` key was rewritten: loads the
        inherited config and re-applies its Discord side (``on_transfer_in``).
        """
        module_class = self.registered_modules.get(module_id)
        if module_class is None:
            return {"ok": False, "error": "unknown_module"}
        config = await self.get_module_config(guild_id, module_id)
        if not config or not self.owns(config):
            return {"ok": False, "error": "not_owned"}
        self._suspended.pop((guild_id, module_id), None)
        module = module_class(self.bot, guild_id)
        if not await self._load_instance(module, config):
            return {"ok": False, "error": "invalid_config"}
        self.active_modules.setdefault(guild_id, {})[module_id] = module
        if module.enabled:
            await module.enable()
        try:
            recap = await module.on_transfer_in(from_app) or {}
        except Exception as e:
            logger.error(f"[FAIL] {module_id}.on_transfer_in failed for guild "
                         f"{guild_id}: {e}", exc_info=True)
            recap = {"hook_error": str(e)}
        await self._sync_module_commands(guild_id, module_id)
        logger.info(f"Module {module_id} adopted from {from_app} in guild {guild_id} "
                    f"(enabled: {module.enabled})")
        return {"ok": True, "enabled": module.enabled, **recap}

    async def set_module_state(self, guild_id: int, module_id: str, state: str,
                               actor_id: Optional[int] = None) -> tuple[bool, Optional[str]]:
        """Pause, resume or put a configured module in simulation.

        Persists ``state`` next to the config (the rest is untouched), reloads
        the live instance (a paused module keeps its config but stops: ``enabled``
        False, ``on_disable`` called), then re-syncs the guild's commands — they
        appear/disappear with the state. Returns ``(ok, error_code)`` where
        ``error_code`` is ``unknown_module``, ``invalid_state``,
        ``not_configured``, ``force_paused`` (FORCED_PAUSE_BY_APP), ``no_database``
        or ``internal_error``.
        """
        module_class = self.registered_modules.get(module_id)
        if module_class is None or not self.is_available(module_id, guild_id):
            return False, "unknown_module"
        if state not in module_class.supported_states():
            return False, "invalid_state"
        if is_force_paused(module_id, self.app):
            return False, "force_paused"
        if not self.bot.db:
            return False, "no_database"
        try:
            stored = await self.get_module_config(guild_id, module_id)
            if not self.owns(stored):
                return False, "foreign_app"
            config = self.effective_config(module_id, stored)
            if not config:
                return False, "not_configured"

            await self.bot.db.update_guild_data(
                guild_id, f"modules.{module_id}", {**config, STATE_KEY: state})
            new_config = {**config, STATE_KEY: state}

            if guild_id not in self.active_modules:
                await self.load_guild_modules(guild_id)
            module = self.active_modules.get(guild_id, {}).get(module_id)
            if module is None:
                module = module_class(self.bot, guild_id)
                self.active_modules.setdefault(guild_id, {})[module_id] = module

            old_state, was_enabled = module.state, module.enabled
            await self._load_instance(module, new_config)
            if module.enabled and not was_enabled:
                await module.enable()
            elif was_enabled and not module.enabled:
                await module.disable()
            if old_state != module.state:
                await self._notify_state_change(module, old_state, module.state)

            await self._sync_module_commands(guild_id, module_id)
            logger.info(f"Module {module_id} state {old_state} -> {module.state} "
                        f"for guild {guild_id} (actor: {actor_id})")
            return True, None
        except Exception as e:
            logger.error(f"[FAIL] Error setting state of {module_id}: {e}", exc_info=True)
            return False, "internal_error"

    async def get_module_config(self, guild_id: int, module_id: str, *,
                                raise_errors: bool = False) -> Optional[Dict[str, Any]]:
        """
        Récupère la configuration d'un module depuis la DB

        Args:
            guild_id: ID du serveur
            module_id: ID du module
            raise_errors: re-raise a database failure instead of answering None
                ("not configured"). Writers use it: an outage must never look
                like an empty config that is then saved over the real one.

        Returns:
            Configuration du module ou None (also for a malformed stored value)
        """
        if not self.bot.db:
            return None

        try:
            guild_data = await self.bot.db.get_guild(guild_id)
            modules_config = self.stored_modules(guild_data, guild_id)
            config = modules_config.get(module_id)
            if config:
                return config
            # Fall back to a not-yet-migrated legacy key (see LEGACY_MODULE_IDS).
            for old_id, new_id in LEGACY_MODULE_IDS.items():
                if new_id == module_id and modules_config.get(old_id):
                    return modules_config[old_id]
            return config
        except Exception as e:
            logger.error(f"[FAIL] Error getting module config: {e}", exc_info=True)
            if raise_errors:
                raise
            return None

    async def load_all_modules(self):
        """
        Charge tous les modules pour tous les serveurs
        Appelé au démarrage du bot
        """
        if not self.bot.db:
            logger.warning("[WARN] No database connection, cannot load modules")
            return

        logger.info("Loading modules for all guilds...")

        # Récupère tous les serveurs
        for guild in self.bot.guilds:
            await self.load_guild_modules(guild.id)

        # What the first command sync publishes: the starting point that lets a
        # later save notice a server that no longer needs them.
        self._command_hosts = {
            module_id: self.command_hosts(module_id)
            for module_id in getattr(self.bot, 'module_slash_commands', None) or {}}

        logger.info("All guild modules loaded")

    def discover_modules(self):
        """
        Découvre et enregistre automatiquement tous les modules disponibles
        """
        modules_dir = Path(__file__).parent

        logger.info("Discovering modules...")

        # Parcourt tous les fichiers Python dans le dossier modules
        # (trié pour un ordre de découverte déterministe)
        for file in sorted(modules_dir.glob("*.py")):
            # Ignore les fichiers spéciaux
            if file.name.startswith("_") or file.name == "module_manager.py":
                continue

            try:
                # Import le module
                module_name = f"modules.{file.stem}"
                module = importlib.import_module(module_name)

                # Cherche les classes qui héritent de ModuleBase
                for name, obj in inspect.getmembers(module, inspect.isclass):
                    if issubclass(obj, ModuleBase) and obj != ModuleBase:
                        self.register_module(obj)

            except Exception as e:
                logger.error(f"[FAIL] Error loading module {file.stem}: {e}", exc_info=True)

        logger.info(f"Discovered {len(self.registered_modules)} modules")
