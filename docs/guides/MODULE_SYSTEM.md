# 📦 Système de Modules de Serveur - Moddy

## Table des matières
1. [Vue d'ensemble](#vue-densemble)
2. [Architecture](#architecture)
3. [Comment ça marche](#comment-ça-marche)
4. [Créer un nouveau module](#créer-un-nouveau-module)
5. [Exemple complet : Module Welcome](#exemple-complet--module-welcome)
6. [Commande /config](#commande-config)
7. [Internationalisation (i18n)](#internationalisation-i18n)
8. [Stockage en base de données](#stockage-en-base-de-données)

---

## Vue d'ensemble

Le système de modules de Moddy permet de créer des fonctionnalités configurables par serveur (tickets, auto-rôle, messages de bienvenue, etc.). Chaque module peut être configuré indépendamment via la commande `/config` avec une interface moderne en Composants V2.

### Principes fondamentaux

- **Séparation des préoccupations** : La logique métier (module) est séparée de la configuration (UI)
- **Configuration en JSON** : Toutes les configurations sont stockées dans la colonne `data` de la table `guilds` en JSON
- **Interface moderne** : Utilisation des Composants V2 de Discord pour une meilleure UX
- **Chargement au démarrage** : Les modules sont automatiquement chargés depuis la DB au démarrage du bot
- **Multilingue** : Support complet de l'i18n via le système de traductions

---

## Architecture

### Structure des dossiers

```
MODDY/
├── modules/                          # Modules de serveur
│   ├── __init__.py
│   ├── module_manager.py            # Gestionnaire central des modules
│   ├── welcome.py                   # Exemple : Module Welcome
│   ├── ticket.py                    # Futur : Module Ticket
│   └── configs/                     # Configurations UI
│       ├── __init__.py
│       ├── welcome_config.py        # UI de config pour Welcome
│       └── ticket_config.py         # Futur : UI de config pour Ticket
├── cogs/
│   ├── config.py                    # Commande /config (point d'entrée)
│   └── module_events.py             # Gestionnaire d'événements pour modules
└── locales/
    ├── fr.json                      # Traductions françaises
    └── en-US.json                   # Traductions anglaises
```

### Composants principaux

1. **ModuleManager** (`modules/module_manager.py`)
   - Enregistre et gère tous les modules
   - Charge les configurations depuis la DB
   - Sauvegarde et valide les configurations

2. **ModuleBase** (`modules/module_manager.py`)
   - Classe de base abstraite pour tous les modules
   - Définit l'interface commune (load_config, validate_config, etc.)

3. **Cog Config** (`cogs/config.py`)
   - Commande `/config` principale
   - Affiche le menu de sélection des modules
   - Vérifie les permissions

4. **Module Events** (`cogs/module_events.py`)
   - Écoute les événements Discord (on_member_join, etc.)
   - Transmet les événements aux modules concernés

---

## Comment ça marche

### 1. Au démarrage du bot

```python
# Dans bot.py - setup_hook()
self.module_manager = ModuleManager(self)
self.module_manager.discover_modules()  # Découvre tous les modules disponibles
```

```python
# Dans bot.py - on_ready()
await self.module_manager.load_all_modules()  # Charge les configs depuis la DB
```

### 2. Quand un utilisateur utilise `/config`

1. Vérification que c'est dans un serveur
2. Vérification des permissions (Moddy = admin, user = manage_guild)
3. Affichage du menu principal avec liste des modules
4. L'utilisateur sélectionne un module
5. Affichage de l'UI de configuration spécifique au module
6. L'utilisateur configure et enregistre
7. Sauvegarde dans la DB via `ModuleManager.save_module_config()`
8. Le module devient actif immédiatement

### 3. Quand un événement se produit

```python
# Dans cogs/module_events.py
@commands.Cog.listener()
async def on_member_join(self, member):
    welcome_module = await self.bot.module_manager.get_module_instance(
        member.guild.id, 'welcome'
    )

    if welcome_module and welcome_module.enabled:
        await welcome_module.on_member_join(member)
```

### 3 bis. Quand le backend/dashboard pousse une configuration

Le dashboard écrit directement dans `guilds.data.modules.<id>` puis notifie le
bot par Redis (`moddy:bot`, ou la tâche `update_panel` du stream `moddy:tasks`
quand la sauvegarde doit survivre à un redémarrage du bot). Si l'événement porte
un `module_id`, le bot appelle :

```python
await bot.module_manager.reload_module(guild_id, module_id, action="updated")
```

qui relit la config depuis la DB, remet l'instance à jour, puis appelle le hook
`on_external_config_change(action)` du module.

**Ce hook est à implémenter dès que la configuration d'un module est *visible*
dans Discord** : un message de panneau à republier, des permissions de salon à
réappliquer, un service externe à prévenir. Recharger la config ne suffit pas —
le bot lirait les nouvelles valeurs mais Discord continuerait d'afficher
l'ancien état. C'est exactement ce que fait le handler `on_save` de `/config` ;
une sauvegarde venant du dashboard doit aboutir au même état.

```python
async def on_external_config_change(self, action: str) -> Dict[str, Any]:
    from modules.module_manager import EXTERNAL_DELETED

    if action == EXTERNAL_DELETED:
        # La config est déjà supprimée en DB : on nettoie Discord et on
        # n'écrit RIEN (sinon le module ressuscite à moitié configuré).
        await self.delete_panel(persist=False)
        return {"panel": "deleted"}

    message = await self.refresh_panel()
    return {"panel": "posted" if message else "failed"}
```

Le dict retourné est relayé au dashboard sur `moddy:dashboard`
(`module_config_applied`) : y mettre ce qui a pu échouer sans lever d'exception
(permission manquante pour poster le panneau, salons non verrouillés…), sinon
l'admin n'a aucun moyen de savoir que sa sauvegarde n'est pas complète. Les
snowflakes y passent en **string** (JSON arrondit un entier 64 bits).

Une exception dans le hook n'annule pas le rechargement : la config est déjà
stockée et chargée, l'erreur est renvoyée dans `hook_error`.

Voir l'implémentation de référence : `modules/altguard.py` et
[ALTGUARD_INTEGRATION.md §5](../integration/ALTGUARD_INTEGRATION.md).

### 3 ter. Commandes slash réservées aux serveurs qui utilisent le module

Un module peut posséder ses propres commandes slash, publiées **uniquement dans
les serveurs où il est activé** (`/ticket` pour le module Tickets). Un serveur
qui n'utilise pas le module ne voit jamais ces commandes.

Trois choses à faire :

1. **Déclarer le groupe au niveau du module**, jamais comme attribut de Cog —
   un attribut de Cog est ajouté à l'arbre global par discord.py, ce qui est
   exactement ce qu'on veut éviter. Les callbacks récupèrent le bot via
   `interaction.client`.

   ```python
   # cogs/mon_module.py
   mon_groupe = app_commands.Group(name="…", description="…", guild_only=True)
   ```

2. **L'enregistrer dans `setup()`** :

   ```python
   async def setup(bot):
       await bot.add_cog(MonCog(bot))
       bot.register_module_commands(MODULE_ID, [mon_groupe])
   ```

3. **S'assurer que `module.enabled`** reflète bien « ce serveur utilise la
   fonctionnalité » : c'est la seule condition qui décide de la publication.

Le reste est automatique :
`ModdyBot._register_guild_command_set()` ajoute le groupe à l'arbre d'un serveur
quand `get_enabled_module_ids(guild_id)` contient le module, et `ModuleManager`
appelle `bot.resync_module_commands(guild_id)` après **chaque** sauvegarde,
suppression ou rechargement poussé par le dashboard. Le bot saute le sync quand
l'ensemble des modules activés n'a pas changé : les syncs de commandes par
serveur sont rate-limités, et une sauvegarde qui ne change qu'une couleur ne
doit pas en consommer un.

Voir l'implémentation de référence : `cogs/tickets.py` et
[TICKETS.md](../features/TICKETS.md#slash-commands-published-per-guild).

#### Commandes d'un Cog appartenant à un module

Une commande déclarée **dans un Cog** (`/altguard`, `/clear-saved-roles`…) est
ajoutée à l'arbre global par `add_cog()`. `bot.register_module_commands()` la
**retire de l'arbre global** puis la publie par serveur, donc il suffit de :

```python
async def setup(bot):
    cog = MonCog(bot)
    await bot.add_cog(cog)
    bot.register_module_commands(MODULE_ID, list(cog.get_app_commands()))
```

Enregistrés ainsi : `/altguard` (altguard), `/clear-saved-roles` et
`/view-saved-roles` (auto_restore_roles), les commandes d'interserver
(module désactivé) et `/ticket` (tickets). Restent **globales** volontairement
les commandes utilisables en DM / installation utilisateur, même liées à un
module : le menu contextuel *Transcribe* (voice_transcription).
Les syncs d'un même serveur sont sérialisés par un verrou
(`ModdyBot._module_sync_locks`) et sautés si l'ensemble des modules actifs n'a
pas changé. La traduction des noms/descriptions (`CommandTranslator`) s'applique
à l'arbre d'un serveur comme à l'arbre global.

### 3 quater. État d'un module : actif / en pause / simulation

Tout module peut être **mis en pause sans perdre sa configuration**.

**Clé stockée** : `guilds.data.modules.<module_id>.state`, au sein de la
configuration du module (le dashboard/backend peut la lire et l'écrire) :

| Valeur | Sens |
|---|---|
| `"active"` ou clé absente | Le module tourne (valeur par défaut, rétrocompatible) |
| `"paused"` | Config conservée, module arrêté (`enabled=False`, `on_disable` appelé), commandes masquées |
| `"simulation"` | Opt-in : le module tourne mais n'agit pas ; commandes visibles. Ignoré (= `active`) si le module ne déclare pas `SUPPORTS_SIMULATION = True` |

Une valeur inconnue vaut `active` (une faute de frappe n'éteint jamais la
modération). `save_module_config` conserve la clé existante quand la config
sauvegardée ne la contient pas : un écran de config reconstruit depuis les
valeurs par défaut ne reprend donc pas un module en pause. La clé n'est pas
validée par `validate_config`, ne fait pas partie du schéma du module.

**API `ModuleBase`** : `SUPPORTS_SIMULATION` (classe), `supported_states()`,
`self.state`, `is_paused`, `is_simulation`, `apply_state(config)` (appelé
automatiquement après **tout** `load_config`, y compris un rechargement interne
du module), hook `async on_state_change(old, new)` (pas appelé au boot).

**API `ModuleManager`** :

- `await set_module_state(guild_id, module_id, state, actor_id=None) -> (ok, error)`
  : persiste, recharge l'instance, appelle `enable()`/`disable()`, notifie
  `on_state_change`, resynchronise les commandes. Erreurs : `unknown_module`,
  `invalid_state`, `not_configured`, `no_database`, `internal_error`.
- `await get_module_state(guild_id, module_id)` -> `active|paused|simulation|None`
  (None = jamais configuré) ; `await get_module_statuses(guild_id)` -> dict de
  tous les modules (`STATUS_NOT_CONFIGURED` si jamais configuré), une seule
  lecture DB (écran principal de `/config`).
- Chemin externe (dashboard) : `reload_module()` relit le config, applique
  l'état, notifie `on_state_change`, resynchronise les commandes ; la réponse
  contient `state`. Un push sans `module_id` resynchronise aussi les commandes.

**Visibilité des commandes** : seules les instances `enabled` publient leurs
commandes. `paused` => masquées ; `simulation` et `active` => visibles.

**Mapper la simulation** (fait pour Automod) : `SUPPORTS_SIMULATION = True`, et le module lit `self.is_simulation` (Automod : propriété `dry_run`). Les anciens drapeaux racine sont migrés à la lecture par le module (`effective_state` : `enabled: false` -> `paused`, `dry_run: true` -> `simulation`, la pause l'emporte) et supprimés au prochain enregistrement du panneau.

**UI `/config`** (`modules/configs/_common.py`) :

```python
from modules.configs._common import (
    config_state, state_accent, module_manage_button, breadcrumb, open_main_config)

state = config_state(saved_config, supports_simulation=ModuleCls.SUPPORTS_SIMULATION)
container = ui.Container(accent_colour=state_accent(state))   # primary / gris / jaune
...
self.add_item(container)
# Rangée de boutons HORS du container : Retour, ..., puis le menu « … » Gérer
if state is not None and not self.has_changes:   # config sauvegardée, rien en attente
    button_row.add_item(module_manage_button("auto_role", locale, state=state))
```

L'état ne s'affiche **pas** dans le container de l'écran d'accueil.
`module_manage_button()` renvoie un **menu « … » (Overflow Menu,
[NEXT_COMPONENTS.md](NEXT_COMPONENTS.md))** : un groupe « État du module »
(Actif / Simulation si le module la supporte / En pause, l'état courant grisé
quand `state=` est passé) et, si `CONFIG_DELETABLE = True`, « Supprimer la
configuration » (style danger) qui ouvre l'écran de confirmation. Chaque action
est un `ModuleManageMenuAction` (DynamicItem
`moddy:config:managemenu:<module>:<active|simulation|paused|delete>`) : un clic
sur un état l'applique et redessine l'écran d'accueil. Le menu occupe une place
de la rangée (jamais à côté d'un select) et compte 1 + ses actions dans la
limite des 40 composants.

Le panneau générique `ModuleManageView` reste utilisé pour la confirmation de
suppression ; son ancien bouton **Gérer** (`ModuleManageButton`,
`moddy:config:manage:<module>:open`) reste enregistré pour que les messages
déjà envoyés fonctionnent. Le panneau contient la ligne d'état, un select Actif / Simulation / En pause
(une phrase par option, `ModuleStateSelect`, `moddy:config:manage:<module>:state`)
et, si le module déclare `CONFIG_DELETABLE = True`, « Supprimer la
configuration » avec confirmation sur le même écran (`:delete` -> `:confirm` /
`:cancel`). Tout est enregistré par `ModuleStatePersistence` et re-vérifie Gérer
le serveur à chaque clic. Avant la suppression, le panneau appelle le hook de
classe `before_config_delete(bot, guild_id)` (AltGuard retire son panneau,
Automod vide ses brouillons) puis `delete_module_config`. « Retour » et la fin
de la suppression reconstruisent l'écran d'accueil via
`cogs.config.build_module_config_view` : un écran d'accueil de module doit donc
être constructible depuis ce builder. `CONFIG_DELETABLE` reste `False` pour les
modules dont la config possède des choses hors de la ligne en base (panneaux
postés, abonnements de flux, rappels planifiés) tant qu'aucun hook ne les nettoie. Le bouton « Retour » doit utiliser
`await open_main_config(interaction)` (l'écran principal affiche l'état de
chaque module dans la description de l'entrée du menu).

Sous-vues de `/config` : `breadcrumb(locale, MODULE_NAME, "Sanctions", name)`
en **premier** item du container (voir DESIGN.md).

### 3 quinquies. Modules actifs par défaut (`DEFAULT_ENABLED`)

Par défaut un module n'existe dans un serveur que lorsqu'une config y est
sauvegardée (opt-in). Un module qui déclare `DEFAULT_ENABLED = True` tourne au
contraire **dans tous les serveurs**, avec `get_default_config()`, tant que le
serveur n'a rien sauvegardé (opt-out). Premier module concerné :
`ai_detector` (voir [docs/features/AI_DETECTOR.md](../features/AI_DETECTOR.md)).

Règle unique : **config absente ou vide (`{}`) = valeurs par défaut, état
`active`**. Le `ModuleManager` l'applique partout :

| Chemin | Comportement pour un module `DEFAULT_ENABLED` sans config |
|---|---|
| `load_guild_modules` | instance créée avec les défauts (`_load_default_modules`) |
| `get_module_statuses` / `get_module_state` | `active` (jamais `not_configured`) |
| `set_module_state` | écrit `{**défauts, "state": ...}` en base (la pause survit au redémarrage) |
| `reload_module` (push dashboard d'une config vide) | retour aux défauts (`action: "updated"`), pas de déchargement |
| `delete_module_config` | l'instance est recréée avec les défauts |
| `_blocked_as_new_module` (sanction « limité ») | jamais bloqué : le module tourne déjà |
| Panneau **Gérer** (`build_manage_view`) | disponible avant toute sauvegarde |

`ModuleManager.effective_config(module_id, config)` renvoie la config avec
laquelle le module tourne réellement (stockée, ou défauts). L'écran de config
d'un tel module affiche toujours le bouton **Gérer** (il a toujours un état) ;
« désactiver » le module = le mettre en pause. `CONFIG_DELETABLE` n'a de sens
que comme « réinitialiser » : il reste `False` pour `ai_detector`.

**Dashboard/backend** : traiter une clé `modules.<id>` absente ou vide comme
« actif avec les valeurs par défaut » pour ces modules ; écrire
`{"state": "paused", ...}` pour les éteindre.

### 3 sexies. Propriétaire d'une config : Moddy ou un mini-bot (`app`)

Moddy et les mini-bots partagent `guilds.data.modules.<id>`. La clé `app` dit
quelle application exécute le module sur ce serveur ; **absente = Moddy**.
Le `ModuleManager` d'une application ignore les configs d'une autre (pas de
chargement, pas de valeurs par défaut, `save`/`delete`/état/push refusés),
et `get_module_statuses` les marque `external`. Un module avec un côté
Discord (panneau…) hérite de deux hooks pour le transfert vers Moddy :
`on_transfer_out(to_app)` et `on_transfer_in(from_app)` — par défaut les
mêmes que `on_external_config_change(deleted/updated)`. Détails →
[MINIBOTS.md](../features/MINIBOTS.md).

### 3 septies. Module réservé à certains serveurs (`available_in`)

Un module qui ne doit exister que sur certains serveurs (une fonctionnalité en
test) surcharge la méthode de classe
`ModuleBase.available_in(guild_id, app) -> bool` (vrai par défaut ; pure et
sans I/O, elle tourne à chaque affichage de `/config`). Le `ModuleManager`
n'utilise qu'une seule porte, `is_available(module_id, guild_id)` — jamais un
`if` ad hoc ailleurs :

- `get_available_modules(guild_id)` ne liste pas le module (menu `/config`) ;
  `cogs/config.py` refuse aussi une sélection venue d'un ancien menu ;
- il n'est jamais chargé (`load_guild_modules`, valeurs par défaut) ;
- `save_module_config`, `set_module_state` et `reload_module` (push du
  dashboard) sont refusés (`modules.config.errors.module_unavailable`,
  `unknown_module`, `{"error": "unavailable"}`).

Une erreur dans `available_in` vaut « indisponible » : un module restreint ne
doit jamais apparaître par accident.

### 3 octies. Schéma de configuration (`CONFIG_SCHEMA`)

Un module décrit sa configuration stockée par un modèle Pydantic :
`CONFIG_SCHEMA = MaConfig` sur la classe. C'est ce qui permet de la lire et de
la modifier **sans passer par `/config`** : actions génériques
`<module>.get_config` / `configure` / `set_state` (voir
[ACTIONS.md § Module configuration](ACTIONS.md#module-configuration)), utilisées
plus tard par le dashboard et par Shades. Sans schéma, le module n'a aucune
action d'écriture.

Règles :

- le schéma **décrit le JSON existant** de `guilds.data.modules.<id>` (mêmes
  clés, mêmes types ; `model_config = {"extra": "allow"}` pour ne rien
  perdre). Il ne remplace pas `validate_config`, qui reste l'autorité finale
  au moment de `save_module_config` ;
- `config_for_schema(stored)` (méthode de `ModuleBase`) donne la config telle
  que le schéma la décrit : valeurs par défaut complétées, ancienne forme
  migrée, clés génériques `state` / `app` retirées. Un module qui a un
  `normalize_config` la surcharge pour l'utiliser ;
- marqueurs de champ (`modules/config_schema.py`) : `READ_ONLY` (jamais dans
  un patch : `version`, un consentement comme `ai_detector.openai_check`),
  `FREE_TEXT` (texte lu par les membres : une shade ne peut l'écrire qu'après
  la modération de sortie, sinon refus `config_text_refused`), `AUTO_ACTOR` /
  `AUTO_NOW` (rempli pour une nouvelle entrée, comme `/config`) ;
- une liste d'entrées avec un champ `id` est fusionnée par id (y compris une
  liste imbriquée dans une entrée : les catégories d'un panneau de tickets),
  un `Dict[clé, Modèle]` par clé, un objet imbriqué (`tickets.settings`) champ
  par champ ; tout le reste est remplacé ;
- les limites (`max_length`, `ge`, `le`, `Literal`) sont celles du module, et
  chaque champ a une `description` en anglais (elle est lue par le dashboard
  et par le modèle) ;
- pour activer les actions, ajouter le module à
  `services/module_config_actions.py::CONFIGURABLE` (mots-clés multilingues,
  risque : `MEDIUM` au minimum, `HIGH` si la config donne des rôles ou touche
  des permissions) et les clés `actions.<module>.<verbe>.description` dans
  les 5 langues. Le test `test_the_schema_describes_the_stored_config`
  (`tests/actions/test_module_config_actions.py`) doit couvrir le module ;
- un module dont la config est **visible dans Discord** (messages de panneau)
  surcharge `ModuleBase.after_config_change(previous)` : appelé après une
  sauvegarde par action (et après son annulation), il fait ce que le handler
  de sauvegarde de `/config` fait (Tickets : retire les panneaux disparus,
  republie les autres) ;
- `ModuleBase.authorize_change(previous, new, actor_id, locale)` refuse une sauvegarde
  que « Gérer le serveur » ici ne suffit pas à autoriser (Tickets : les réglages du
  modmail situés sur un autre serveur) ; `None` = autorisé ;
- `ModuleBase.command_hosts()` donne les **autres** serveurs où publier les commandes
  du module (Tickets : le serveur du staff) ;
- `ModuleBase.on_config_deleted()` est appelé quand `/config` supprime la
  config, avant la désactivation (ne bloque jamais la suppression).

Modules avec schéma : `welcome_channel`, `welcome_dm`, `auto_role`,
`starboard`, `levels`, `economy`, `adaptive_slowmode`, `music_links`, `translate_button`,
`ai_detector`, `tickets`. Sans schéma pour l'instant : `automod_ai`, `logs`,
et les autres modules (à ajouter quand on les touche).

### 3 nonies. Les fonctionnalités d'un module sont des actions

Ce qu'un membre peut **faire** avec un module (ouvrir un ticket, créer un
rappel, traduire…) se déclare **une fois** comme action (`@action`, voir
[ACTIONS.md](ACTIONS.md)) dans `services/<module>_actions.py`. La commande
slash, le bouton, plus tard le dashboard et Shades appellent tous la même
action par `actions.runner.run` (ou l'adaptateur `run_interaction` /
`run_from_interaction`), jamais le service directement : permissions,
hiérarchie, état du module et audit (`action_runs`) sont vérifiés au même
endroit.

### 4. Stockage en base de données

Les configurations sont stockées dans PostgreSQL :

```sql
-- Table guilds
{
  "guild_id": 123456789,
  "data": {
    "modules": {
      "welcome": {
        "enabled": true,
        "channel_id": 987654321,
        "message_template": "Bienvenue {user} !",
        "embed_enabled": true
      },
      "ticket": {
        "enabled": false,
        ...
      }
    }
  }
}
```

---

## Créer un nouveau module

### Étape 1 : Créer la classe du module

Créez un fichier dans `/modules/` (exemple : `ticket.py`)

```python
"""
Module Ticket - Système de tickets pour le support
"""

import discord
from typing import Dict, Any, Optional
import logging

from modules.module_manager import ModuleBase

logger = logging.getLogger('moddy.modules.ticket')


class TicketModule(ModuleBase):
    """
    Module de gestion des tickets
    """

    # Métadonnées du module
    MODULE_ID = "ticket"
    MODULE_NAME = "Tickets"
    MODULE_DESCRIPTION = "Système de tickets pour le support utilisateur"
    MODULE_EMOJI = "🎫"
    # Position dans le menu déroulant /config (voir MODULE_ORDER ci-dessous)
    MODULE_ORDER = 130
    # Permissions Discord que LE BOT doit avoir dans le serveur pour que ce
    # module fonctionne (création de salons, gestion des rôles...). Moddy ne
    # demande jamais Administrateur (CLAUDE.md #12) : /config vérifie cette
    # liste contre guild.me.guild_permissions avant d'ouvrir l'écran de
    # configuration du module, et affiche un message "permissions
    # manquantes" avec un lien de réinvitation ciblé si besoin.
    # Ne lister QUE le spécifique au module : la base (view_channel,
    # send_messages, read_message_history, use_external_emojis) est ajoutée par
    # ModuleBase.required_permissions() sauf SENDS_MESSAGES = False.
    REQUIRED_BOT_PERMISSIONS = ["manage_channels", "manage_roles"]
    SENDS_MESSAGES = True                 # False : le module n'écrit jamais dans un salon
    BASELINE_OPTIONAL = []                # éléments de la base qui ne bloquent pas
    # Permissions requises dans les salons déjà configurés (overwrites inclus) :
    # @classmethod
    # def channel_requirements(cls, config): return channel_map((config.get("channel_id"), ["view_channel", "send_messages"]))

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        # Vos variables de configuration ici
        self.category_id: Optional[int] = None
        self.support_role_id: Optional[int] = None

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        """Charge la configuration depuis la DB"""
        try:
            self.config = config_data
            self.enabled = config_data.get('enabled', False)
            self.category_id = config_data.get('category_id')
            self.support_role_id = config_data.get('support_role_id')
            return True
        except Exception as e:
            logger.error(f"Error loading ticket config: {e}")
            return False

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        """Valide la configuration avant enregistrement"""
        # Vérifiez que la catégorie existe
        if 'category_id' in config_data and config_data['category_id']:
            guild = self.bot.get_guild(self.guild_id)
            category = guild.get_channel(config_data['category_id'])

            if not category:
                return False, "Catégorie introuvable"

            if not isinstance(category, discord.CategoryChannel):
                return False, "Ce n'est pas une catégorie"

        return True, None

    def get_default_config(self) -> Dict[str, Any]:
        """Configuration par défaut"""
        return {
            'enabled': False,
            'category_id': None,
            'support_role_id': None
        }

    async def create_ticket(self, user: discord.Member):
        """Logique métier : créer un ticket"""
        if not self.enabled or not self.category_id:
            return

        # Votre logique de création de ticket ici
        pass
```

### Bouton « Envoyer un test » (modules qui envoient un message)

Un module dont le but principal est d'envoyer un message (welcome channel,
welcome DM, bump reminder, notifications sociales) **doit** proposer un bouton
*Envoyer un test* :

- sur le message de confirmation après la création d'une entrée
  (`confirmation_view(module_id, entry_id, locale, text)` ou
  `test_button_row(...)` ajouté à une vue existante) ;
- sur l'écran de gestion d'une entrée existante
  (`TestSendButton(module_id, entry_id, locale=...)`).

Tout est dans `modules/configs/_test_send.py` : un seul `DynamicItem`
persistant (`moddy:cfg:test:<module>:<entry_id>`, enregistré par
`TestSendPersistence`, chez Moddy et chez les mini-bots). Pour brancher un
nouveau module :

1. écrire `async def send_test(bot, guild, member, ref, locale) -> TestResult`
   dans le fichier du module, en réutilisant **le même rendu** que l'envoi réel
   et `add_test_marker(view, member, locale)` (ligne « message de test envoyé
   par … ») ;
2. l'ajouter à `_SENDERS` dans `_test_send.py` ;
3. l'id de l'entrée doit tenir dans `[A-Za-z0-9_-]{1,40}`.

Garde-fous communs : Manage Server re-vérifié à chaque clic, 10 s de cooldown
par entrée, l'entrée est relue en base à chaque clic, et un test ne notifie
**jamais** un rôle ni `@everyone` (les mentions de rôle sont affichées mais
retirées des `allowed_mentions`) ; seul le testeur peut être mentionné.

### Étape 2 : Créer l'UI de configuration

Créez un fichier dans `/modules/configs/` (exemple : `ticket_config.py`)

```python
"""
Configuration UI pour le module Ticket
"""

import discord
from discord import ui
from typing import Optional, Dict, Any

from utils.i18n import t


class TicketConfigView(ui.LayoutView):
    """Interface de configuration du module Ticket"""

    def __init__(self, bot, guild_id: int, user_id: int, locale: str, current_config: Optional[Dict[str, Any]] = None):
        super().__init__(timeout=300)
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.locale = locale

        # Configuration actuelle ou par défaut
        if current_config and current_config.get('enabled') is not None:
            self.current_config = current_config.copy()
            self.has_existing_config = True
        else:
            from modules.ticket import TicketModule
            self.current_config = TicketModule(bot, guild_id).get_default_config()
            self.has_existing_config = False

        self.working_config = self.current_config.copy()
        self.has_changes = False

        self._build_view()

    def _build_view(self):
        """Construit l'interface"""
        self.clear_items()

        container = ui.Container()

        # Titre
        container.add_item(ui.TextDisplay(
            f"## {t('modules.ticket.config.title', locale=self.locale)}"
        ))

        # Description
        container.add_item(ui.TextDisplay(
            t('modules.ticket.config.description', locale=self.locale)
        ))

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        # Affichage de la config actuelle
        # ... (comme dans welcome_config.py)

        # Sélecteur de catégorie
        category_row = ui.ActionRow()
        category_select = ui.CategorySelect(
            placeholder=t('modules.ticket.config.category.placeholder', locale=self.locale),
            min_values=0,
            max_values=1
        )
        category_select.callback = self.on_category_select
        category_row.add_item(category_select)
        container.add_item(category_row)

        self.add_item(container)
        self._add_action_buttons()

    def _add_action_buttons(self):
        """Ajoute les boutons Back/Save/Cancel/Delete"""
        # Même logique que welcome_config.py
        pass

    async def on_category_select(self, interaction: discord.Interaction):
        """Callback quand une catégorie est sélectionnée"""
        if not await self.check_user(interaction):
            return

        if interaction.data['values']:
            category_id = int(interaction.data['values'][0])
            self.working_config['category_id'] = category_id
        else:
            self.working_config['category_id'] = None

        self.has_changes = True
        self._build_view()
        await interaction.response.edit_message(view=self)

    async def on_save(self, interaction: discord.Interaction):
        """Sauvegarde la configuration"""
        await interaction.response.defer()

        module_manager = self.bot.module_manager
        success, error_msg = await module_manager.save_module_config(
            self.guild_id, 'ticket', self.working_config
        )

        if success:
            self.current_config = self.working_config.copy()
            self.has_changes = False
            self.has_existing_config = True
            self._build_view()
            await interaction.followup.send(
                t('modules.config.save.success', locale=self.locale),
                ephemeral=True
            )
            await interaction.edit_original_response(view=self)
        else:
            await interaction.followup.send(
                t('modules.config.save.error', locale=self.locale, error=error_msg),
                ephemeral=True
            )

    # Autres callbacks : on_back, on_cancel, on_delete (identiques à welcome_config.py)

    async def check_user(self, interaction: discord.Interaction) -> bool:
        """Vérifie que c'est le bon utilisateur"""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                t('modules.config.errors.wrong_user', locale=self.locale),
                ephemeral=True
            )
            return False
        return True
```

### Étape 3 : Enregistrer le module dans le cog config

Dans `/cogs/config.py`, ajoutez votre module dans le callback `on_module_select` :

```python
async def on_module_select(self, interaction: discord.Interaction):
    module_id = interaction.data['values'][0]
    module_config = await self.bot.module_manager.get_module_config(self.guild_id, module_id)

    if module_id == 'welcome':
        from modules.configs.welcome_config import WelcomeConfigView
        config_view = WelcomeConfigView(...)
    elif module_id == 'ticket':  # AJOUTER ICI
        from modules.configs.ticket_config import TicketConfigView
        config_view = TicketConfigView(
            self.bot, self.guild_id, self.user_id, self.locale, module_config
        )

    if config_view:
        await interaction.edit_original_response(view=config_view)
```

### Étape 4 : Ajouter les traductions

Dans `/locales/fr.json` et `/locales/en-US.json`, ajoutez :

```json
{
  "modules": {
    "ticket": {
      "config": {
        "title": "Configuration du module Tickets",
        "description": "Configurez le système de tickets de support",
        "category": {
          "label": "Catégorie des tickets",
          "placeholder": "Sélectionnez une catégorie"
        }
      }
    }
  }
}
```

### Étape 5 : Ajouter les événements (optionnel)

Si votre module nécessite des événements Discord, ajoutez-les dans `/cogs/module_events.py`.

---

## Exemple complet : Module Welcome Channel

Le module Welcome Channel est un exemple complet incluant :

### Fichiers

- `/modules/welcome_channel.py` - Logique métier (`MODULE_ID = "welcome_channel"`)
- `/modules/configs/welcome_config.py` - Interface de configuration (partagée avec `welcome_dm`)
- `/cogs/module_events.py` - Event listener `on_member_join`

### Fonctionnalités

- Jusqu'à **5 messages de bienvenue** par serveur, chacun dans son propre salon
- Rendu en **Composants V2** (container + liseré de couleur) — pas d'embed
- Message personnalisé via un **Modal V2** (texte + couleur d'accent)
- Variables dynamiques : `{server}`, `{user}`, `{display_name}`, `{username}`,
  `{member_count}`, `{timestamp}`
- Validation du salon et des permissions à chaque sauvegarde
- Migration automatique de l'ancienne configuration (v1) à la lecture

### Flux d'utilisation

1. Admin utilise `/config`
2. Sélectionne "Welcome Channel"
3. Clique sur « Ajouter », choisit un salon via le ChannelSelect
4. Personnalise le message dans le modal (texte + couleur)
5. Confirme → le message est enregistré et validé immédiatement
6. Quand un membre rejoint → chaque message actif est envoyé dans son salon

> Schéma DB complet et contrat backend/dashboard :
> [WELCOME_MESSAGES.md](../features/WELCOME_MESSAGES.md)

---

## Commande /config

### Permissions requises

- **Bot** : jamais Administrateur. Avant d'ouvrir l'écran d'un module, `check_bot_perms`
  (`modules/configs/_common.py`) vérifie en UN seul message TOUTES les permissions
  manquantes, **là où Discord les vérifie** (`utils/bot_permissions.analyze_requirements`,
  voir [DISCORD_PERMISSIONS.md](DISCORD_PERMISSIONS.md)) : les permissions « serveur »
  (`GUILD_SCOPED_PERMISSIONS` : rôles, kick, ban, timeout, pseudos, audit log…) au
  niveau serveur ; les permissions « salon » (`CHANNEL_SCOPED_PERMISSIONS` : envoyer,
  webhooks, réactions, threads, épingles, gérer les messages/salons…) dans les salons
  de `ModuleBase.channel_requirements(config)` — une permission donnée sur ce seul
  salon suffit. Sans salon configuré, une permission « salon » ne bloque que si Moddy
  ne l'a nulle part. Un salon supprimé, caché (obfusqué) ou incomplet n'est qu'un
  avertissement : le panneau s'ouvre pour qu'on en choisisse un autre. Un overwrite
  qui refuse la permission est signalé comme tel (« modifiez les permissions du
  salon »). Un module doit donc déclarer TOUTES ses permissions de salon dans
  `channel_requirements`. Le lien de réinvitation couvre tout. Les
  `validate_config` utilisent `utils/bot_permissions.channel_validation_error`
  (liste toutes les lacunes d'un salon d'un coup, jamais de court-circuit).
  Helpers purs, sans réseau : `utils/bot_permissions.py`.
- **Utilisateur** : Permission "Gérer le serveur"

### Interface

L'interface utilise les **Composants V2** pour une expérience moderne :

1. **Page principale**
   - Titre avec emoji settings
   - Description de bienvenue
   - Menu déroulant avec tous les modules disponibles
   - Chaque option affiche : emoji + nom + description
   - L'ordre des options est fixe : `ModuleManager.get_available_modules()`
     trie par `MODULE_ORDER` (du plus important au moins important), pas par
     nom ni par ordre de découverte des fichiers. Un nouveau module doit
     définir `MODULE_ORDER` (voir Étape 1) en le comparant aux autres
     modules dans `modules/*.py` pour se placer au bon rang.
   - **Groupes** : un petit module déclare `CONFIG_GROUP = "utilities"`. Les
     modules d'un même groupe partagent une seule ligne du menu (à la place du
     premier d'entre eux) qui ouvre `ConfigGroupView` : la liste des modules,
     leur état et un menu déroulant. C'est **uniquement de l'affichage** : id,
     config stockée, état et actions du module ne changent pas. Le bouton
     « Retour » d'un module groupé appelle
     `open_parent_config(interaction, _MODULE_ID)` (`_common.py`), jamais
     `open_main_config`, et `crumb()` ajoute le groupe au fil d'Ariane.
     Aujourd'hui : `voice_transcription`, `ai_detector`, `translate_button`,
     `music_links`. Nouveau groupe = textes
     `modules.config.groups.<groupe>.{title,short_description,description}`
     dans les 5 langues + icône dans `cogs/config.py::GROUP_EMOJIS`.
     Discord limite un menu à 25 options : un nouvel utilitaire va dans le
     groupe plutôt que dans le menu principal.
   - **Modules fusionnés** : `CONFIG_PARENT = "<module_id>"` range un module
     sous l'entrée d'un autre, avec **un seul écran** pour les deux (à la
     différence d'un groupe, qui liste des écrans séparés). Le module enfant
     n'a plus de ligne dans le menu ; l'état affiché est celui des deux
     (`merged_state`), et le menu « … » (pause, suppression) s'applique à toute
     la famille (`config_family`, `_common.py`). La config stockée, les actions
     et le contrat dashboard de chaque module ne changent pas. Aujourd'hui :
     `welcome_dm` sous `welcome_channel`.

2. **Page de configuration d'un module**
   - Titre et description du module
   - Affichage de la configuration actuelle
   - Selects/inputs pour modifier la config
   - Boutons d'action en bas

### États des boutons

| État | Back | Save | Cancel | Delete |
|------|------|------|--------|--------|
| **Aucune modification** | ✅ Actif | ❌ Caché | ❌ Caché | ✅ Actif (si config existe) |
| **Modifications en cours** | ❌ Désactivé | ✅ Actif | ✅ Actif | ❌ Caché |
| **Première configuration** | ✅ Actif | ❌ Caché | ❌ Caché | ❌ Désactivé |

### Workflow

```
/config → Menu principal
  ↓
Sélection module → Page de config du module
  ↓
Modification → Boutons Save/Cancel apparaissent, Back désactivé
  ↓
Save → Validation → Sauvegarde DB → Rechargement instance → Feedback
  ↓
Cancel → Restauration config originale → Rechargement UI
  ↓
Delete → Suppression DB → Config par défaut → Rechargement UI
  ↓
Back → Retour au menu principal (ou à l'écran du groupe, ex. Utilitaires)
```

---

## Internationalisation (i18n)

### Structure des traductions

Toutes les traductions se trouvent dans `/locales/[langue].json` :

```json
{
  "modules": {
    "config": {
      "main": { ... },
      "status": { ... },
      "buttons": { ... }
    },
    "welcome": {
      "config": { ... }
    },
    "ticket": {
      "config": { ... }
    }
  }
}
```

### Utilisation dans le code

```python
from utils.i18n import t

# Traduction simple
title = t('modules.config.main.title', locale=locale)

# Avec variables
message = t('modules.config.save.error', locale=locale, error=error_msg)

# Avec interaction (détecte la langue automatiquement)
title = t('modules.config.main.title', interaction=interaction)
```

### Langues supportées

- `fr` - Français
- `en-US` - Anglais (US)
- `es-ES` - Espagnol
- `pt-BR` - Portugais (BR)
- `de` - Allemand
- Autres langues : ajouter un fichier JSON correspondant

### Quelle langue un module doit-il parler ?

**Un module n'a jamais son propre sélecteur de langue.** Tout ce qui s'adresse
au serveur (message de bienvenue, panneau, log, DM de sanction) est écrit dans
la **langue du serveur**, réglée une seule fois dans `/config` → *Paramètres du
serveur* :

```python
from utils.guild_language import guild_locale

locale = await guild_locale(self.bot, self.guild_id)
```

Ce qui s'adresse à **une personne** (réponse éphémère, écran `/config`,
erreur) garde la langue Discord de cette personne
(`i18n.get_user_locale(interaction)`).

Si le module possède un **message déjà posté** dans cette langue (un panneau),
il déclare `LANGUAGE_DEPENDENT_MESSAGES = True` : un changement de langue le
recharge via `ModuleManager.apply_language_change()`, ce qui re-poste le
message. Voir [SERVER_LANGUAGE.md](SERVER_LANGUAGE.md).

---

## Stockage en base de données

### Schéma

```sql
CREATE TABLE guilds (
    guild_id BIGINT PRIMARY KEY,
    attributes JSONB DEFAULT '{}'::jsonb,
    data JSONB DEFAULT '{}'::jsonb,  -- ← Les configs modules sont ici
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
```

### Format de stockage

```json
{
  "data": {
    "modules": {
      "welcome": {
        "enabled": true,
        "channel_id": 123456789,
        "message_template": "Bienvenue {user} sur {server} !",
        "embed_enabled": true,
        "embed_color": 5865242,
        "embed_title": "Bienvenue !",
        "mention_user": true
      },
      "ticket": {
        "enabled": false,
        "category_id": null
      }
    }
  }
}
```

### Fonctions DB utilisées

```python
# Récupérer la config d'un module
guild_data = await bot.db.get_guild(guild_id)
config = guild_data['data'].get('modules', {}).get('welcome')

# Sauvegarder une config
await bot.db.update_guild_data(
    guild_id,
    "modules.welcome",  # Chemin JSON
    config_data          # Nouvelles données
)
```

### ⚠️ Pièges courants et solutions

#### 1. PostgreSQL JSONB peut retourner dict OU string

**Problème :** `asyncpg` peut retourner les champs JSONB soit comme `dict` soit comme `str` JSON selon la configuration.

**Symptôme :**
```python
# Peut échouer avec: AttributeError: 'str' object has no attribute 'get'
config = guild_data['data'].get('modules')
```

**Solution :** Utiliser `_parse_jsonb()` partout dans `database.py`
```python
def _parse_jsonb(self, value: Any) -> dict:
    """Parse JSONB value that can be either a dict or a JSON string"""
    if not value:
        return {}
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return {}
    return {}

# Utilisation dans get_guild()
return {
    'guild_id': row['guild_id'],
    'attributes': self._parse_jsonb(row['attributes']),
    'data': self._parse_jsonb(row['data']),  # ← Toujours un dict
}
```

#### 2. jsonb_set ne peut pas créer les chemins imbriqués

**Problème :** `jsonb_set` de PostgreSQL échoue silencieusement si les clés parentes n'existent pas.

**Exemple d'échec :**
```sql
-- Si data = '{}', cette requête NE MARCHE PAS
UPDATE guilds
SET data = jsonb_set(data, '{modules,welcome}', '{"enabled": true}', true)
WHERE guild_id = 123;
-- Résultat: data reste '{}'
```

**Solution :** Construire la structure en Python avant de sauvegarder
```python
async def update_guild_data(self, guild_id: int, path: str, value: Any):
    # 1. Lire les données actuelles
    row = await conn.fetchrow("SELECT data FROM guilds WHERE guild_id = $1", guild_id)
    current_data = self._parse_jsonb(row['data']) if row else {}

    # 2. Construire la structure imbriquée en Python
    def set_nested_value(data: dict, parts: list, val: Any) -> dict:
        if len(parts) == 1:
            data[parts[0]] = val
            return data

        # Créer la clé parente si elle n'existe pas
        if parts[0] not in data:
            data[parts[0]] = {}

        # Récursion
        data[parts[0]] = set_nested_value(data[parts[0]], parts[1:], val)
        return data

    path_parts = path.split('.')
    updated_data = set_nested_value(copy.deepcopy(current_data), path_parts, value)

    # 3. Sauvegarder la structure complète
    await conn.execute(
        "UPDATE guilds SET data = $1::jsonb WHERE guild_id = $2",
        json.dumps(updated_data),
        guild_id
    )
```

#### 3. Toujours vérifier que les données sont sauvegardées

**Problème :** Les opérations DB peuvent échouer silencieusement (UPDATE sur ligne inexistante, etc.)

**Solution :** Ajouter une vérification après chaque sauvegarde
```python
# Après l'UPDATE
after = await conn.fetchrow("SELECT data FROM guilds WHERE guild_id = $1", guild_id)
saved_data = self._parse_jsonb(after['data'])

# Vérifier que le chemin existe
current = saved_data
for part in path_parts:
    if isinstance(current, dict) and part in current:
        current = current[part]
    else:
        logger.error(f"[DB] ❌ Verification failed! Path {path} not found")
        raise Exception(f"Data verification failed: path {path} not found")

logger.info(f"[DB] ✅ Verification successful: data saved at path {path}")
```

#### 4. UPSERT pour garantir l'existence de l'entité

**Problème :** Faire un `UPDATE` sur une ligne qui n'existe pas ne fait rien.

**Solution :** Toujours faire un `INSERT ... ON CONFLICT DO NOTHING` avant l'UPDATE
```python
# 1. Garantir que le guild existe
await conn.execute("""
    INSERT INTO guilds (guild_id, data, attributes, created_at, updated_at)
    VALUES ($1, '{}'::jsonb, '{}'::jsonb, NOW(), NOW())
    ON CONFLICT (guild_id) DO NOTHING
""", guild_id)

# 2. Maintenant l'UPDATE marchera toujours
await conn.execute(
    "UPDATE guilds SET data = $1::jsonb WHERE guild_id = $2",
    json.dumps(updated_data),
    guild_id
)
```

#### 5. Utiliser copy.deepcopy() pour les structures imbriquées

**Problème :** `.copy()` ne fait qu'une copie superficielle, modifier les objets imbriqués modifie l'original.

**Solution :**
```python
import copy

# ❌ MAUVAIS - copie superficielle
updated_data = current_data.copy()

# ✅ BON - copie profonde
updated_data = copy.deepcopy(current_data)
```

#### 6. Détecter une config existante avec les bonnes clés

**Problème :** L'UI de configuration doit détecter si une config existe, mais certaines clés sont calculées dynamiquement et ne sont pas sauvegardées.

**Exemple d'échec :**
```python
# Dans WelcomeConfigView.__init__()
# ❌ MAUVAIS - vérifie 'enabled' qui n'est pas sauvegardé
if current_config and current_config.get('enabled') is not None:
    self.has_existing_config = True

# Dans WelcomeModule.load_config()
# 'enabled' est calculé, pas sauvegardé !
self.enabled = self.channel_id is not None
```

**Résultat :** L'UI pense qu'il n'y a pas de config même si elle existe dans la DB.

**Solution :** Vérifier une clé qui est **toujours sauvegardée** dans la config
```python
# ✅ BON - vérifie channel_id qui est toujours dans la config sauvegardée
if current_config and current_config.get('channel_id') is not None:
    self.current_config = current_config.copy()
    self.has_existing_config = True
else:
    # Nouvelle config
    self.current_config = Module(bot, guild_id).get_default_config()
    self.has_existing_config = False
```

**Règle générale :**
- Détecter la config existante avec une clé **obligatoire et persistée**
- Ne pas utiliser de clés calculées dynamiquement (`enabled`, `is_configured`, etc.)
- Utiliser des clés de configuration essentielles (`channel_id`, `category_id`, etc.)

### Checklist pour les modules et la DB

**Base de données :**
- [ ] Utiliser `_parse_jsonb()` pour lire les champs JSONB
- [ ] Construire les structures imbriquées en Python, pas avec `jsonb_set`
- [ ] Faire `INSERT ... ON CONFLICT DO NOTHING` avant les UPDATE
- [ ] Utiliser `copy.deepcopy()` pour copier les structures imbriquées
- [ ] Vérifier que les données sont sauvegardées après chaque UPDATE
- [ ] Logger les états avant/après pour faciliter le debug

**Interface de configuration :**
- [ ] Détecter config existante avec une clé **sauvegardée** (pas `enabled`)
- [ ] Ne calculer `enabled` que dans `load_config()`, ne pas le sauvegarder
- [ ] Utiliser des clés obligatoires pour la détection (`channel_id`, etc.)
- [ ] Tester le rechargement de config après sauvegarde

---

## Bonnes pratiques

### 1. Validation stricte

Toujours valider la configuration dans `validate_config()` :
- Vérifier que les salons/rôles existent
- Vérifier les permissions du bot
- Valider les formats (longueur de texte, etc.)

### 2. Gestion des erreurs

- Logger toutes les erreurs avec le module `logging`
- Retourner des messages d'erreur clairs à l'utilisateur
- Ne jamais faire crasher le bot

### 3. Sécurité

- Toujours vérifier les permissions utilisateur
- Vérifier que `interaction.user.id == view.user_id` dans les callbacks
- Ne pas exposer d'informations sensibles

### 4. Performance

- Mettre en cache les instances de modules (déjà fait par ModuleManager)
- Ne pas faire de requêtes DB inutiles
- Utiliser `defer()` pour les opérations longues

### 5. UX

- Feedback immédiat sur les actions (messages ephemeral)
- Messages d'erreur clairs et en français/anglais
- UI responsive (mise à jour immédiate après modification)

---

## Dépannage

### Le module ne se charge pas au démarrage

1. Vérifier les logs : `logger.info` dans `module_manager.py`
2. Vérifier que la classe hérite bien de `ModuleBase`
3. Vérifier que `discover_modules()` est appelé dans `setup_hook()`

### La configuration ne se sauvegarde pas

1. Vérifier le retour de `validate_config()`
2. Vérifier les logs de `save_module_config()`
3. Vérifier la connexion DB
4. Vérifier le format JSON de la config

### L'UI ne s'affiche pas

1. Vérifier l'import du module de config dans `config.py`
2. Vérifier les traductions i18n
3. Vérifier la console pour les erreurs Python
4. Vérifier que les emojis existent sur le serveur de test

### Le module ne réagit pas aux événements

1. Vérifier que le cog `module_events.py` est chargé
2. Vérifier que `module.enabled == True`
3. Vérifier que l'événement est bien écouté dans `module_events.py`
4. Ajouter des logs dans la méthode du module

---

## Conclusion

Le système de modules de Moddy offre une architecture propre, extensible et facile à maintenir. Suivez ce guide pour créer de nouveaux modules et enrichir les fonctionnalités du bot !

**Points clés à retenir :**
- Séparer logique métier (module) et configuration (UI)
- Valider rigoureusement toutes les configurations
- Utiliser l'i18n pour tous les textes
- Documenter chaque nouveau module
- Tester en local avant de déployer

**Ressources :**
- Documentation Composants V2 : `/docs/COMPONENTS_V2.md`
- Exemple complet : `/modules/welcome.py` + `/modules/configs/welcome_config.py`
- Système i18n : `/utils/i18n.py`
