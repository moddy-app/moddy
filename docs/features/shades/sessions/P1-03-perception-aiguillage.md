# P1-03 — Perception et aiguillage

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13).
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Sur un serveur de test où Shades est actif, chaque message est **perçu** à
coût quasi nul (filtres locaux, tampon Redis en anneau), les commandes staff
passent toujours en priorité grâce à une fonction d'aiguillage **partagée**, et
le code sait dire, sans IA, si on **appelle** la shade (nom, alias, mention,
réponse à son message). Aucune réponse n'est encore envoyée : la session se
termine sur un signal « réveil » journalisé.

## 2. Prérequis

P1-02 (module et données).

## 3. À lire

- **Plan** : **§4.1** (début, jusqu'à « Mots de réveil et déclencheurs » —
  les déclencheurs gérés par la shade sont en P2-11), **§4.1 bis**
  (aiguillage staff), **§4.1 ter** (ce que la shade perçoit), §4.6 point 4
  « Le tampon du salon est un anneau », §8.4 a (normalisation), §9.7 (les
  membres qui ont refusé ne sont pas perçus), §14.1, §14 bis.
- **Guides** : `docs/guides/STAFF_SYSTEM.md`,
  `docs/guides/STAFF_COMMANDS_FRAMEWORK.md`,
  `docs/integration/REDIS_COMMUNICATION.md`, `docs/guides/DISCORD_PERMISSIONS.md`
  (salons, fils, forums, salons vocaux texte), `docs/features/BROCOLI_CHANNEL.md`.
- **Code existant** :
  - `utils/staff_permissions.py::parse_staff_command` et le système de rôles
    staff (« est staff » = a un rôle dans ce système) ;
  - `staff/framework/cog.py` (dispatcher, `on_message` l. ~115, appel à
    `parse_staff_command` l. ~85) ;
  - `staff/support_commands.py`, `staff/communication_commands.py`
    (cogs historiques `sup.` et `com.`, leur propre `on_message`) ;
  - `cogs/module_events.py` (`on_message` des modules), `cogs/brocoli_chat.py`
    (salon Brocoli : Shades ne doit pas y répondre en même temps) ;
  - `automod/normalize.py` (normalisation réutilisable) ;
  - modules qui réagissent aux messages et filtrent déjà les bots
    (`modules/translate_button.py`, `modules/music_links.py`…).

## 4. Périmètre

**Inclus**
- `staff/framework/routing.py::claims_message` + son utilisation par le
  dispatcher staff **et** par les cogs historiques `sup.` / `com.`.
- `cogs/shades.py` (écoute `on_message`, filtres rapides).
- `shades/perception.py` (message → `PerceivedMessage`, tampon Redis).
- `shades/wake.py` (nom, alias, mention, réponse ; la « fenêtre » est gérée
  par les conversations en P1-04).
- Points d'accroche (fonctions appelées, implémentées plus tard) :
  `privacy.is_opted_out(user_id, guild_id)` (P1-07) et
  `blocks.is_blocked(user_id, guild_id)` / `blocks.is_guild_suspended(guild_id)`
  (P1-06). En P1-03 elles existent et renvoient `False`, avec un test qui
  échouera si on oublie de les appeler.

**Exclus**
- Rattachement à une conversation, attention, salon chargé → P1-04.
- La porte (« lui parle-t-on ou parle-t-on de lui ? ») et toute réponse → P1-05.
- Mots de réveil ajoutés par la shade, répliques → P2-11.
- Transcription des vocaux → P2-21 (ici : simple drapeau `has_voice`).
- Images → P2-21 (ici : simple drapeau `has_image`).

## 5. Travail détaillé

### 5.1 `staff/framework/routing.py`
```python
class Route(Enum):
    STAFF = "staff"                  # commande staff existante, auteur staff
    STAFF_UNKNOWN = "staff_unknown"  # syntaxe staff, commande inconnue, auteur staff
    SHADE = "shade"                  # tout le reste (la shade, si active)

def claims_message(bot, message) -> Route: ...
```
- Applique **exactement** le tableau de §4.1 bis : la syntaxe staff venant de
  quelqu'un qui n'est **pas** staff est traitée comme un message normal.
- Une seule fonction, pure autant que possible (la vérification « est
  staff » via `utils/staff_permissions.py`, sans appel IA ni requête lente :
  vérifier si la recherche de rôle staff touche la base, et utiliser le cache
  existant).
- Le dispatcher (`staff/framework/cog.py`) et les cogs `sup.` / `com.`
  l'appellent pour décider s'ils traitent le message. **Si Shades n'est pas
  actif sur le serveur, le comportement est strictement identique à
  aujourd'hui** (test de non-régression).
- Couvre aussi la mention de mini-bot (`bot_id`) comme aujourd'hui.

### 5.2 `cogs/shades.py`
`on_message` qui sort **le plus tôt possible**, dans cet ordre (les premiers
tests sont des comparaisons en mémoire) :
1. `SHADES_ENABLED` faux, message privé, serveur hors `SHADES_GUILD_IDS` → sortie ;
2. état du module ≠ `active` / `simulation` (lu dans le cache du
   `ModuleManager`, **aucune requête SQL**) → sortie ;
3. auteur bot ou webhook (y compris Moddy lui-même) → sortie ;
4. `claims_message` ≠ `SHADE` → sortie ;
5. salon ignoré ou aveugle, salon Brocoli (`cogs/brocoli_chat.py`) → sortie ;
6. type de salon non pris en charge → sortie. Pris en charge (§4.1 ter) :
   salons texte, fils (publics et privés où Moddy est), posts de forum
   (message d'ouverture + réponses), salons texte des salons vocaux et de
   scène, salons d'annonces ;
7. auteur ayant refusé d'être lu → sortie **sans rien stocker** ;
8. auteur bloqué ou serveur suspendu → le message va au tampon (c'est du
   contexte pour les autres) mais ne peut pas réveiller la shade.

Puis : `perception.perceive(message)` → tampon ; `wake.detect(...)` → si
réveil, appel de `services/shades_service.py::on_wake(...)` (créé ici, vide :
journalise seulement, en `debug`). Le travail lourd ne bloque pas l'écoute :
`bot.spawn()` pour la suite (règle 13). Toute exception est attrapée et
journalisée par message, jamais propagée.

### 5.3 `shades/perception.py`
- `PerceivedMessage` (dataclass gelée, **pas d'objet `discord.Message`
  conservé**) : `message_id`, `channel_id`, `thread_parent_id`, `guild_id`,
  `author_id`, `author_name` (nom d'affichage nettoyé et tronqué, ex. 32
  car.), `content` (normalisé léger, tronqué, ex. 1 500 car., la version
  brute n'est pas gardée), `reply_to_id`, `reply_to_author_id`,
  `mentions_bot`, `mentions_users` (ids), `has_image`, `has_voice`,
  `has_attachment`, `created_at`, `channel_kind`.
- Nettoyage des pseudos / noms de salons / rôles (non fiables, §8.4 b) :
  caractères invisibles retirés, longueur bornée. La normalisation de
  sécurité complète (homoglyphes, base64…) est en P1-06 ; réutiliser
  `automod/normalize.py` pour ce qui existe déjà.
- **Tampon en anneau** Redis : `shades:buf:<channel_id>` (liste, `LPUSH` +
  `LTRIM 0 49` + `EXPIRE` ex. 6 h), JSON compact. Taille fixe quel que soit
  le débit du salon (§4.6). Un message édité met à jour son entrée si elle
  est encore dans l'anneau ; un message supprimé la retire (écoute
  `on_message_edit` / `on_raw_message_delete` dans le cog, mêmes filtres).
- Compteur de débit du salon (messages / minute) en Redis, utilisé en P1-04
  pour le mode « salon chargé » : `shades:rate:<channel_id>:<minute>`
  (`INCR` + `EXPIRE` 120 s).
- **Redis indisponible** : la perception ne fait rien (la shade ne répondra
  pas faute de contexte, ou répondra avec le seul message courant —
  choisir et documenter) ; jamais d'exception vers l'écoute.

### 5.4 `shades/wake.py` (pur)
- `detect(msg: PerceivedMessage, names: list[str], bot_user_id: int) -> WakeSignal | None`
  avec `WakeSignal(kind: Literal["mention","reply","name"], strength: Literal["strong","ambiguous"])`.
- **Mention** `@Moddy` → fort. **Réponse** à un message de Moddy
  (`reply_to_author_id == bot_user_id`) → fort.
- **Nom / alias** : insensible à la casse et aux accents (`casefold` +
  suppression des diacritiques), **mot entier**, tolérance aux fautes
  courantes pour les noms d'au moins 5 lettres (distance d'édition ≤ 1,
  sans faux positifs sur les mots courants : liste d'exclusions testée).
  Nom en début de message ou en apostrophe (« moddy, … », « hey moddy ») →
  fort ; nom au milieu d'une phrase (« le bot moddy est cool ») → **ambigu**
  (la porte de P1-05 tranchera « on lui parle ou on parle de lui ? »).
- Noms : en partie 1, ceux de la shade Moddy (`shades/builtin.py` : « Moddy »
  + alias par défaut). Le nom vient d'un paramètre, pas d'une constante
  cachée, pour les shades personnalisées (P2-09).
- Les messages de la commande staff ne sont jamais vus ici (aiguillage avant).

### 5.5 Les autres modules ignorent les messages de la shade
La shade parle avec le compte de Moddy : vérifier (test) que les modules qui
réagissent aux messages (`translate_button`, `music_links`, `ai_detector`,
`starboard`, `bump_reminder`, `logs`…) **ne réagissent pas** aux messages de
Moddy lui-même. Corriger ceux qui le feraient, sans changer leur
comportement pour les autres messages.

## 6. Tests (`tests/shades/`)

- `test_routing.py` : les 4 lignes du tableau §4.1 bis, mention de mini-bot,
  **non-régression** quand Shades est inactif (même résultat qu'avant pour
  le dispatcher et les cogs `sup.` / `com.`).
- `test_perception.py` : conversion, troncature, nettoyage des pseudos,
  anneau borné à 50 (insérer 10 000 messages → 50 en mémoire), édition,
  suppression, Redis absent.
- `test_wake.py` : mention, réponse, nom en tête / au milieu, accents, casse,
  faute de frappe, faux positifs (mots proches courants), alias.
- `test_cog_filters.py` : ordre des filtres, aucune requête SQL appelée (dépôt
  simulé qui échoue s'il est appelé), opt-out → rien stocké, bloqué → stocké
  mais pas de réveil, salon Brocoli ignoré, points d'accroche appelés.
- `test_modules_ignore_shade.py` : les modules n'agissent pas sur un message
  de Moddy.

## 7. Critères de « terminé »

- [ ] Les commandes staff marchent exactement comme avant ; un non-staff qui
      tape `@Moddy t.help` est vu comme un message pour la shade (si active).
- [ ] Sur un serveur de test, un message qui appelle Moddy produit un signal
      de réveil journalisé ; les autres alimentent seulement l'anneau.
- [ ] Aucun objet Discord gardé en mémoire, aucune requête SQL par message.
- [ ] Redis en panne → aucune exception, le bot continue.
- [ ] `python3 -m pytest -q` vert.

## 8. Documentation à mettre à jour

- `CLAUDE.md` : arborescence (`cogs/shades.py`, `staff/framework/routing.py`,
  `shades/perception.py`, `shades/wake.py`, `services/shades_service.py`).
- `docs/guides/STAFF_COMMANDS_FRAMEWORK.md` / `STAFF_SYSTEM.md` : la fonction
  d'aiguillage partagée.
- `docs/integration/REDIS_COMMUNICATION.md` : `shades:buf:*`, `shades:rate:*`.
- `PLAN.md` §4.1 bis / §4.1 ter si un choix diffère.
- Compte rendu + tableau d'avancement.

## 9. Passation

Pour P1-04 : le format JSON exact des entrées de l'anneau, la clé de débit,
la structure `WakeSignal`, et l'endroit (`shades_service.on_wake`) où brancher
les conversations.
