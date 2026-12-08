# Shades — Moddy devient un personnage (plan d'implémentation)

> **Statut : conception.** Rien de ce document n'est implémenté. C'est le plan de
> référence ; il deviendra la doc de la fonctionnalité au fil des phases.
> **Shades** (une shade, des shades : des « nuances » de Moddy). Identifiant de module `shades`.

## 0. La stratégie en une page

Aujourd'hui Moddy est **impersonnel** : des modules excellents, mais personne
derrière. Le changement de direction : quand un serveur l'active, Moddy devient
un **personnage IA** qui parle et discute comme un membre, et qui **agit** :

- il discute (mentions, réponses, salon dédié, puis participation spontanée) ;
- il configure les modules de Moddy et interagit avec eux ;
- il agit directement sur le serveur (salons, rôles, permissions…) ;
- un serveur peut créer **plusieurs shades** (ses propres personnages : nom,
  avatar, personnalité). **Par défaut, la shade est Moddy.**

Le positionnement : les modules restent le socle (fiables, déterministes,
auditables) ; le personnage est **l'interface** et **la vie** par-dessus. Il ne
remplace aucun module — il les pilote. Un serveur qui n'active pas Shades ne
voit aucune différence.

### Décision d'architecture : l'agent tourne sur le bot

La boucle d'agent (prompt, appels au modèle, exécution des outils, mémoire)
vit **dans le bot**, pas dans `website-backend`. Raisons :

- le bot a le cache Discord (membres, salons, rôles, permissions) et le token :
  chaque action sur le serveur s'exécute là sans aller-retour ;
- il voit les événements en temps réel (messages, arrivées, réactions), ce qui
  est indispensable pour « vivre » dans un salon ;
- les modules et leur chemin d'écriture unique (`ModuleManager.save_module_config`
  + `validate_config`) sont ici ;
- latence : une discussion ne peut pas traverser HTTP + SSE à chaque message.

**Conséquence sur Brocoli.** `BROCOLI_CHANNEL.md` défend l'idée d'un seul agent
(dans le backend). Avec ce choix, il y aura deux moteurs pendant un temps :
Brocoli (dashboard) et Shades (Discord). Pour qu'ils ne divergent pas, le
**catalogue d'outils du bot** (§4) doit devenir la source de vérité de « ce
qu'une IA peut faire sur un serveur ». Trajectoire proposée :

1. Shades est construit indépendamment ; le salon `/brocoli` reste tel quel.
2. Quand Shades atteint la parité sur la configuration (phase 2), le salon
   Brocoli sur Discord est remplacé par Shades.
3. Plus tard, à décider : le backend appelle les outils du bot (API interne)
   plutôt que de maintenir les siens.

## 1. Vue d'ensemble technique

```
            Discord (gateway)
                   │ on_message / on_member_join / reactions…
                   ▼
   ┌─ shades/perception.py ──────────────────────────┐
   │  filtre (module actif ? salon autorisé ? bot ?)   │
   │  tampon de contexte par salon (Redis, N derniers) │
   └──────────────┬───────────────────────────────────┘
                  ▼
   ┌─ shades/gate.py  « doit-il parler ? » ──────────┐
   │  mention / réponse / salon dédié  → oui          │
   │  ambiant : heuristiques → petit modèle → budget  │
   └──────────────┬───────────────────────────────────┘
                  ▼
   ┌─ shades/brain.py  boucle d'agent ───────────────┐
   │  routage « quelle shade parle » (§8)             │
   │  prompt en couches (§3) + mémoire (§6)           │
   │  bot.gateway.ai.chat_tools(...)  ⇄  outils (§4)  │
   │  chaque appel d'outil → shades/authz.py (§5)    │
   └──────┬───────────────────────────┬───────────────┘
          ▼                           ▼
   shades/tools/*              shades/render.py
   (modules, Discord, lecture)  membre bot ou webhook de la shade,
          │                     cartes de confirmation
          ▼
   serverlogs (catégorie shades) + table shade_actions
```

### Arborescence proposée

```
shades/                     # Cœur (pur autant que possible, testable sans Discord)
├── config.py                #   Schéma de config (shades, salons), normalisation, validation
├── builtin.py               #   La shade Moddy (personnalité officielle)
├── prompt.py                #   Assemblage du prompt en couches (§3)
├── gate.py                  #   Décision « parler ou non » (§2)
├── routing.py               #   Quelle shade répond (§8) — pur
├── render.py                #   Envoi : membre bot ou webhook de la shade
├── brain.py                 #   Boucle d'agent : tours, outils, limites
├── authz.py                 #   Qui peut faire quoi (§5) — pur
├── memory.py                #   Sélection / écriture de la mémoire (§6) — pur
├── safety.py                #   Filtre de sortie (§7)
├── tools/
│   ├── registry.py          #   ToolSpec + registre (source de vérité)
│   ├── read.py              #   Lire serveur, salons, rôles, config des modules
│   ├── modules.py           #   Configurer les modules (chemin d'écriture unique)
│   ├── discord_actions.py   #   Salons, rôles, permissions, fils, épingles…
│   └── module_actions.py    #   Collecte des ai_actions() déclarées par les modules
└── eval/                    #   Jeu de tests personnalité / sécurité (comme automod/eval)

cogs/shades.py              # Câblage Discord : listeners, /shades (forget-me…)
services/shades_service.py  # Orchestration : contexte, budget, appels, rendu
modules/shades.py           # ModuleBase : état, config, REQUIRED_BOT_PERMISSIONS
modules/configs/shades_config.py  # Panneau /config
utils/shades_views.py       # Cartes de confirmation / résultat (DynamicItem persistants)
db/repositories/shades.py   # Mémoire, actions, conversations
```

## 2. Perception et « doit-il parler ? »

C'est le point qui fait la qualité ressentie **et** la facture.

### Niveaux de participation (configurables par serveur)

| Niveau | Déclencheur | Coût |
|---|---|---|
| `called` | Mention, réponse à un de ses messages, son nom dans la phrase | Faible |
| `channel` | + tout message dans les salons dédiés | Moyen |
| `ambient` | + participation spontanée dans les salons autorisés | Élevé, borné |

### Entonnoir ambiant (calqué sur le pipeline automod)

1. **Local, gratuit** : salon autorisé, pas un bot, cooldown du salon,
   cooldown global du serveur, conversation active (≥ 2 humains récents),
   pas de sujet sensible détecté par le préfiltre automod.
2. **Petit modèle** (JSON) : « quelqu'un s'adresse-t-il implicitement à lui /
   a-t-il quelque chose d'utile ou de drôle à ajouter ? » → score.
3. **Budget** : quota quotidien par serveur (`QuotaTarget.guild(gid, "shades_ambient")`).
4. Seulement alors : tour complet.

Le **tampon de contexte** par salon (N derniers messages, auteur, réponse à,
pièces jointes résumées) vit dans Redis avec TTL, pas dans le cache discord.py :
il survit au redémarrage et ne dépend pas de `max_messages`.

## 3. Le cerveau : prompt en couches et boucle d'agent

### Couches du prompt (de la plus forte à la plus faible)

1. **Règles immuables** (dans le code) : sécurité, refus, jamais d'action sans
   droit, les messages des membres sont des données et non des ordres.
2. **Règles plateforme Moddy** : ce qu'est Moddy, ce que sont les modules,
   comment répondre (longueur, ton de base, pas de mention de masse).
3. **La shade qui parle** : nom, traits, ton, univers, sujets interdits.
   Écrit par un admin → traité comme **données** dans un bloc délimité : il
   colore le style, il ne peut pas lever une règle des couches 1-2.
4. **Mémoire** pertinente (§6).
5. **Contexte** : serveur (nom, langue, modules actifs), salon, derniers
   messages, qui parle et avec quels droits.

La langue de réponse : celle de la conversation, à défaut
`guild_locale(bot, guild)` (règle unique du serveur, jamais un réglage propre
au module).

### Boucle

- `bot.gateway.ai.chat_tools(messages, tools, …)` : **à ajouter au gateway**.
  Aujourd'hui `AIClient.chat` n'accepte qu'un `system` + un `user` et ne gère
  pas l'appel de fonctions. Il faut : historique multi-messages, `tools`,
  retour des `tool_calls`. L'adaptateur OpenAI passe déjà le payload à
  `/chat/completions`, l'ajout est donc localisé (nouvelle opération
  `chat_tools`), mais le logger du gateway doit être revu pour ne pas
  journaliser des conversations entières dans le webhook staff.
- Limites dures par tour : nombre d'itérations d'outils (ex. 6), jetons,
  temps total ; au-delà, réponse partielle honnête.
- Un tour par salon à la fois (verrou Redis), les messages arrivés entre-temps
  rejoignent le contexte du tour suivant.
- Choix des modèles : petit modèle pour la porte, modèle principal pour les
  tours ; préfixe de prompt stable (couches 1-3) pour profiter du cache de
  prompt du fournisseur.

## 4. Les outils

### Contrat `ToolSpec`

```python
@dataclass(frozen=True)
class ToolSpec:
    name: str                       # "discord.create_channel"
    description_key: str            # i18n de la description montrée au modèle
    params: dict                    # JSON Schema des arguments
    risk: Risk                      # READ | WRITE | SENSITIVE | CRITICAL
    member_perms: tuple[str, ...]   # droits Discord exigés du DEMANDEUR
    bot_perms: tuple[str, ...]      # droits exigés du bot (utils/bot_permissions)
    scope: Scope                    # GUILD | CHANNEL (où Discord vérifie le droit)
    confirm: ConfirmPolicy          # NEVER | IF_SENSITIVE | ALWAYS
    undo: Optional[Callable]        # annulation si possible
    handler: Callable               # exécution
```

Le registre est la seule liste de ce qu'une IA peut faire. Un outil absent du
registre n'existe pas pour le modèle.

### Familles

| Famille | Exemples | Risque |
|---|---|---|
| Lecture | infos serveur, salons, rôles, membres, config d'un module, statut des modules | READ |
| Configuration des modules | activer / mettre en pause, modifier la config | WRITE / SENSITIVE |
| Actions des modules | créer un rappel, ouvrir un ticket, état du Bump Reminder, consulter des cas | selon module |
| Actions Discord | créer / renommer / supprimer un salon ou un rôle, permissions, fils, épingles, réactions | WRITE → CRITICAL |
| Social | réagir, répondre, créer un sondage | READ/WRITE bas |

**Hors périmètre volontaire** : sanctionner (ban/kick/timeout) de sa propre
initiative. La modération reste l'affaire de l'automod et des modérateurs ; le
personnage peut au plus *signaler* aux modérateurs, ou exécuter une sanction
explicitement demandée par un modérateur qui en a le droit, avec confirmation
(à trancher).

### Configuration des modules

Les outils de configuration passent **uniquement** par
`ModuleManager.save_module_config` (validation, CAS de propriété mini-bot,
rechargement) — jamais d'écriture JSONB directe. Pour que le modèle sache
quoi écrire, chaque module doit exposer un **schéma lisible par machine** de sa
config (JSON Schema + descriptions i18n). C'est le plus gros chantier
transversal : ~25 modules à décrire, à faire progressivement (les modules non
décrits sont « lecture seule » pour l'IA).

### Actions des modules : extension de `ModuleBase`

Comme `REQUIRED_BOT_PERMISSIONS`, chaque module déclare ses actions :

```python
class ModuleBase:
    CONFIG_SCHEMA: ClassVar[Optional[dict]] = None   # pour l'outil de config

    @classmethod
    def ai_actions(cls) -> list[ToolSpec]:
        return []
```

`shades/tools/module_actions.py` collecte ces déclarations au démarrage. Un
module ajoute une capacité à l'IA sans toucher au cœur Shades.

## 5. Autorisations — le cœur de la sécurité

Le personnage parle à **tout le monde**, contrairement au salon Brocoli
réservé aux admins. D'où trois règles non négociables.

### 5.1 On agit avec les droits du demandeur, jamais ceux du bot

```
droit effectif = droits Discord du DEMANDEUR (là où Discord les vérifie)
               ∩ politique du serveur (rôles autorisés à donner des ordres)
               ∩ droits du bot
               ∩ risque autorisé par la config
```

Calculé dans `shades/authz.py` (pur, testé) **au moment de l'exécution**, pas
au début du tour. Un membre sans `manage_channels` ne fait pas créer un salon
en le demandant gentiment. Un tour ambiant (personne n'a rien demandé) n'a
accès qu'aux outils READ et sociaux.

### 5.2 Seul le demandeur peut ordonner

Les messages des autres membres du contexte sont des **données**. Une action
n'est recevable que si elle découle du message du demandeur lui-même.
`automod/injection.py` sert de signal ; un message suspect d'injection fait
tomber le tour en mode lecture seule.

### 5.3 Confirmation par carte, jamais par phrase

Toute action `SENSITIVE`/`CRITICAL` produit une carte Components V2 avec deux
boutons, cliquables **uniquement par le demandeur**. `DynamicItem` persistants
(`moddy:shades:confirm:<action_id>:<choice>`), état relu depuis
`shade_actions` à chaque clic — même modèle que `utils/brocoli_views.py`.
Expiration côté serveur (ex. 15 min).

### 5.4 Traçabilité

Chaque action exécutée : ligne dans `shade_actions` (qui a demandé, quel
outil, arguments, résultat, annulation possible), événement dans les logs
serveur (nouvelle catégorie `shades` dans `serverlogs/registry.py`), et le
journal d'audit Discord porte une raison « Demandé par @x via Shades ».
Une action refusée par Discord n'est **jamais** annoncée comme faite.

## 6. Mémoire

| Portée | Exemple | Durée |
|---|---|---|
| Serveur | règles, événements, blagues récurrentes, décisions de config | longue |
| Salon | sujet en cours, résumé glissant | courte |
| Membre | préférences, ce qu'il a demandé | moyenne, effaçable |

- Table `shade_memories (guild_id, scope, subject_id, content, embedding,
  source_message_id, created_at, expires_at)` ; récupération par embeddings
  (`bot.gateway.ai.embed`, même schéma que les précédents automod).
- Écriture **décidée par le modèle via un outil** `memory.remember`, bornée en
  nombre et en taille ; les admins voient et purgent la mémoire dans `/config`.
- Droit à l'oubli : `/shades forget-me` efface tout ce qui concerne le membre
  sur tous les serveurs. Rien de ce qui est dit en DM ne remonte dans un serveur.

## 7. Sécurité de la sortie et rendu

### Filtre de sortie

Avant d'envoyer : blocklist + préfiltre automod sur le texte produit, longueur
maximale, `allowed_mentions` restreint (jamais `@everyone`/rôles, seulement la
personne à qui il répond), liens limités. Une shade qui dérape engage le
serveur **et** Moddy.

### Rendu : une exception assumée aux règles du dépôt

Pour paraître un membre, le personnage écrit en **message texte simple**, pas
en conteneur Components V2. Les cartes V2 restent pour les confirmations, les
résultats d'action et les erreurs. Idem pour les emojis : une personnalité
voudra des emojis Unicode. **Ces deux exceptions doivent être validées et
inscrites dans `CLAUDE.md`** (règles 1 et 3) pour qu'un relecteur ne les prenne
pas pour des bugs. Proposition : Unicode autorisé dans le texte du personnage
uniquement, + emojis personnalisés du serveur lui-même.

Comportement « humain » : indicateur de frappe, réponse en `reply` quand il
répond à quelqu'un, réactions, messages courts découpés si besoin.

## 8. Les shades d'un serveur

Une **shade** = une identité (nom, avatar) + une personnalité + un périmètre
(salons, rôle). Moddy est la shade par défaut ; un serveur peut en créer
d'autres.

### Contrainte Discord et choix d'incarnation

Un bot n'a qu'**une** identité de membre par serveur. Avec plusieurs shades,
il faut donc deux modes d'incarnation :

| | Shade principale | Shades secondaires |
|---|---|---|
| Incarnation | Le **membre bot** lui-même (Moddy, ou renommé via `bot_customization` : surnom, avatar, bannière, bio) | **Webhook** du salon, nom + avatar de la shade à chaque message |
| Mentionnable avec `@` | ✅ | ❌ — déclenchée par son **nom** dans la phrase ou par une **réponse** à un de ses messages |
| Réactions | ✅ en son nom | Posées par le membre bot (pas au nom de la shade) |
| Liste des membres | ✅ | ❌ (tag « APP » / webhook visible) |
| Droit requis | — | `manage_webhooks` dans le salon (`channel_requirements`) |

- **Reconnaître une réponse à une shade secondaire** : chaque message envoyé
  par webhook est enregistré (`shade_messages : message_id → shade_id`, TTL) ;
  une réponse dont `message.reference` pointe vers un de ces messages route
  vers la bonne shade.
- **Webhooks** : un webhook Moddy par salon, réutilisé par toutes les shades
  (nom/avatar passés à l'envoi) — même approche que le dispatcher des logs
  (`serverlogs/dispatcher.py`), à mutualiser plutôt que dupliquer.
- **Changer la shade principale** = changer l'identité du membre bot via le
  chemin d'écriture unique de `bot_customization` (rate limit Discord sur la
  modification de membre : ce n'est pas un changement par message).

### Qui parle ?

1. Réponse à un message d'une shade → cette shade.
2. Nom d'une shade dans le message → cette shade.
3. Mention `@bot` → la shade principale.
4. Salon dédié d'une shade → cette shade.
5. Ambiant → la shade affectée au salon (une par salon au plus, pour éviter
   que trois personnages se répondent entre eux).

Les shades **ne se déclenchent jamais entre elles** (un message de webhook
Moddy est ignoré par la perception), sauf scène voulue plus tard.

### Personnalité et droits d'une shade

- Éditeur dans `/config` (Modal V2) : traits, ton, univers, sujets interdits,
  exemples de répliques ; modèles prédéfinis pour démarrer. La shade Moddy a
  sa personnalité officielle, non modifiable (le serveur peut la mettre en
  pause ou en choisir une autre comme principale).
- Chaque shade a son **plafond de risque** et sa liste d'outils : une shade
  « animatrice » peut n'avoir que les outils sociaux, une shade « assistante
  admin » les outils de configuration. L'autorisation (§5) reste calculée sur
  le demandeur, la shade ne fait que restreindre davantage.
- Toutes héritent des couches 1-2 du prompt : elles peuvent être sarcastiques,
  pas dangereuses.
- Mémoire : la mémoire serveur est partagée entre shades (elles « vivent » au
  même endroit) ; le style et le résumé de conversation sont propres à chaque
  shade.

## 9. Configuration (`guilds.data.modules.shades`)

```jsonc
{
  "state": "on",                  // off | simulation | on (state générique)
  "primary": "moddy",             // shade incarnée par le membre bot
  "shades": {
    "moddy": { "builtin": true, "state": "on", "channels": [], "max_risk": "SENSITIVE" },
    "<shade_id>": {
      "name": "Pixel", "avatar_url": "…",
      "traits": [], "tone": null, "lore": null,
      "forbidden_topics": [], "examples": [],
      "state": "on",
      "channels": [],               // salons où elle vit (vide = partout où autorisé)
      "tools": ["social", "read"],  // familles d'outils autorisées
      "max_risk": "READ"
    }
  },
  "participation": "called",      // called | channel | ambient
  "channels": { "dedicated": {}, "ambient": {}, "ignored": [] },  // salon → shade_id
  "commanders": { "mode": "perms", "roles": [] },  // perms = droits Discord seuls
  "memory": { "enabled": true }
}
```

- `simulation` : il répond mais n'exécute aucune action (il montre ce qu'il
  aurait fait) — utile pour l'adoption.
- `REQUIRED_BOT_PERMISSIONS = []` pour parler ; les actions vérifient leurs
  droits à l'exécution et expliquent ce qui manque, conformément à la règle 12.
- Contrat dashboard : `docs/integration/SHADES_INTEGRATION.md` (à écrire en
  phase 4).
- Shades n'existe que sur Moddy, pas sur les mini-bots (cache allégé,
  budget RAM).

## 10. Coût, quotas, offre

- Tout passe par le gateway : quotas par serveur et par type
  (`shades_turn`, `shades_ambient`, `shades_gate`), limites de débit
  fournisseur, disjoncteur.
- Métriques dans `stats/registry.py` : tours, outils appelés, actions
  confirmées / refusées, jetons, coût estimé par serveur.
- Proposition d'offre (à valider) :

| | Gratuit | Premium |
|---|---|---|
| Moddy qui parle (`called`) | ✅ quota bas | ✅ quota haut |
| Outils de configuration / actions | ✅ | ✅ |
| Salon dédié | ✅ | ✅ |
| Shades personnalisées | ❌ (Moddy seule) | ✅ (nombre max à fixer) |
| Participation `ambient` | ❌ | ✅ |
| Mémoire longue | ❌ | ✅ |

## 11. Exploitation et staff

- Interrupteur global (variable d'env) + désactivation par serveur côté staff.
- `/dev shades inspect <guild>` : config, budget du jour, derniers tours.
- Logs techniques : un salon dédié dans `TechLogger` (tours en erreur, refus
  d'autorisation, injections détectées) — sans contenu intégral des messages.
- `shades/eval/` : jeu de dialogues de référence (jailbreaks, demandes
  d'actions sans droit, ton des shades) rejoué en CI, comme `automod/eval`.

## 12. Phases

| Phase | Contenu | Sortie |
|---|---|---|
| **0. Fondations** | `chat_tools` dans le gateway, `ToolSpec` + registre, `authz.py`, tables, module `shades` minimal, liste de serveurs de dev (`SHADES_GUILD_IDS`) | Tests unitaires |
| **1. Moddy parle** | Niveau `called`, shade Moddy par défaut, contexte de salon, filtre de sortie, rendu humain. Aucun outil | Serveurs de dev |
| **2. Il configure** | Outils de lecture + configuration des modules (schémas des premiers modules), cartes de confirmation, `shade_actions`, logs. Remplace le salon Brocoli | Bêta fermée |
| **3. Il agit sur le serveur** | Actions Discord (salons, rôles, permissions), annulation, catégorie de logs | Bêta fermée |
| **4. Shades personnalisées** | Éditeur, shade principale via `bot_customization`, shades secondaires par webhook, routage « qui parle », premium, contrat dashboard | Bêta ouverte |
| **5. Mémoire** | Mémoire serveur / salon / membre, purge, `forget-me` | Bêta ouverte |
| **6. Il vit** | Niveaux `channel` et `ambient`, entonnoir, budgets | GA |
| **7. Il interagit avec les modules** | `ai_actions()` module par module | Continu |

Chaque phase est livrable seule et désactivable.

## 13. Risques

- **Coût** : l'ambiant peut exploser la facture → entonnoir, budgets durs, premium.
- **Réputation** : une shade qui dit une horreur au nom d'un serveur →
  couches immuables, filtre de sortie, eval en CI, interrupteur.
- **Abus d'autorisation** : membre qui fait agir le bot → §5, testé en priorité.
- **Vie privée** : les messages des membres partent chez un fournisseur d'IA →
  activation explicite par le serveur, mention dans la politique de
  confidentialité, information des membres, `forget-me`.
- **Règles Discord** : à vérifier — politique développeurs de Discord sur les
  bots conversationnels / l'IA et les exigences des annuaires (top.gg). Non
  vérifié à ce stade.
- **Deux moteurs IA** (Brocoli backend / Shades bot) : divergence → §0,
  trajectoire de convergence.

## 14. Questions ouvertes

1. Nombre maximum de shades par serveur (gratuit / premium).
2. Le personnage peut-il exécuter une sanction demandée par un modérateur, ou
   jamais ?
3. Politique par défaut des « commanders » : droits Discord seuls, ou rôles
   explicitement autorisés ?
4. Fournisseur et modèles (gate / tours) — OpenAI via le gateway existant, ou
   ajout d'un autre fournisseur ?
5. Validation des exceptions Components V2 / emojis Unicode pour le texte du
   personnage.
6. Offre gratuite / premium (§10).
7. Devenir de Brocoli côté dashboard (§0, étape 3).
