# P1-07 — Confidentialité et vie privée

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13).
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Ce qui se dit dans un salon **reste à son public** (contrôle déterministe
« public de destination ⊆ public d'origine », appliqué avant le prompt, avec
réponse en privé quand il le faut), un membre peut **ne plus être lu** et
**faire effacer** tout ce que Shades sait de lui, et les conversations sont
**supprimées automatiquement** après quelques jours (sauf signalement).

## 2. Prérequis

P1-06 (sécurité du socle).

## 3. À lire

- **Plan** : **§8.8 en entier** (confidentialité), **§9.6** (conservation :
  en partie 1, **suppression** ; l'archivage Discord est en P2-20), **§9.7**
  (droits du membre), §8.4 g (fuites : le demandeur doit avoir accès à
  l'origine), RL-04 et RL-16 (§7 bis), §6.2 (champ `sensitivity` des
  actions, utilisé en P1-08), §15.1 (ne jamais envoyer le contenu des membres
  qui ont refusé).
- **Guides** : `docs/guides/DISCORD_PERMISSIONS.md` (**calcul des
  permissions** : rôles, overwrites, administrateurs, fils privés,
  obfuscation des salons non visibles), `docs/guides/NOTIFICATIONS.md`
  (réponse en privé), `docs/guides/PERSISTENT_VIEWS.md`,
  `docs/guides/COMPONENTS_V2.md`, `docs/guides/ICON_THEME.md`,
  `docs/features/SUPPORT_REQUESTS.md` (rediriger vers le support).
- **Code existant** : `utils/bot_permissions.py`, `cogs/preferences.py`
  (sélecteurs `DynamicItem`, bouton de gestion), `utils/user_preferences.py`
  (cache des préférences), `notifications/` (`NotificationContent`,
  `NotificationSource`, `bot.notifications`), `db/repositories/shades.py`,
  `shades/context.py`, `shades/prompt.py`, `cogs/shades.py`.

## 4. Périmètre

**Inclus**
- `shades/confidentiality.py` (pur) + cache des publics de salons et
  invalidation.
- Application avant le prompt, réponse en privé via les notifications.
- Réglages : salons confidentiels / aveugles (déjà dans la config depuis
  P1-02 : ici leur effet complet) et signalement dans `/config` des salons
  « staff » visibles par `@everyone`.
- `shades/privacy.py` : refus d'être lu (global ou par serveur), effacement.
- Section « Shades » dans `/preferences` (ne plus être lu, effacer mes données).
- Boucle de suppression automatique des tours expirés.

**Exclus**
- Les actions en langage naturel `privacy.opt_out` / `privacy.erase_my_data`
  (le membre le demande à la shade) → P1-08, qui appellera les fonctions
  écrites ici.
- Archivage dans un serveur Discord et index d'archives → P2-20.
- Notes de mémoire et `/shades memory` → P2-06 (l'effacement devra les
  inclure à ce moment-là : laisser un point d'extension).
- Recherche dans les messages → P2-07 (elle utilisera ce contrôle).

## 5. Travail détaillé

### 5.1 Le public d'un salon (`shades/confidentiality.py`, pur)
- Représenter le public d'un salon **sans lister tous les membres** (gros
  serveurs) : à partir des rôles qui ont `view_channel` après overwrites
  (rôle `@everyone`, rôles, overwrites de membres), des rôles
  administrateurs (qui voient tout), des membres des fils privés, des
  participants de tickets. Lire `DISCORD_PERMISSIONS.md` pour l'algorithme
  exact de Discord et le reproduire **sans être plus permissif**.
- `is_included(dest: Audience, origin: Audience) -> bool` **prudent** : vrai
  seulement si on peut prouver que tout lecteur de la destination pouvait
  lire l'origine. En cas de doute (salon masqué, overwrites inconnues, salon
  supprimé, calcul trop coûteux) → **faux**.
- `Audience` est un objet comparable et sérialisable (ensembles de rôles et de
  membres autorisés / refusés), testable sans Discord.
- **Cache** par salon : LRU borné en mémoire avec `automod/cache.py::LruTtlCache`
  (clé `channel_id`, 5 000 salons au plus, TTL 10 minutes comme filet de
  sécurité ; pas de Redis : seul le processus de Moddy en a besoin et
  l'invalidation se fait sur ses propres événements), **invalidé** aux événements de salon, de rôle
  et de permissions (`on_guild_channel_update/create/delete`,
  `on_guild_role_update/delete`, `on_thread_member_join/remove` pour les fils
  privés…). Pas de recalcul par message.

### 5.2 Où on l'applique (avant le prompt)
- Dans `shades/context.py` / `prompt.py` : chaque `ContextChunk` a un
  `origin_channel_id` ; un morceau dont l'origine n'inclut pas la destination
  est **retiré** avant `provenance.wrap` — le modèle ne le reçoit pas.
- En partie 1, le contexte vient surtout du salon courant ; les cas réels
  sont : **fil privé ↔ salon parent**, **salon confidentiel** (rien ne sort,
  même vers un salon au public identique), **résumé d'une conversation
  reprise** dans un autre salon (interdit si non inclus), résultats d'actions
  de lecture (`sensitivity`, P1-08 appellera `result_visible_in(channel,
  sensitivity)`, à écrire ici).
- Le **demandeur** doit lui-même avoir accès à l'origine (§8.4 g).
- **Salons aveugles** : jamais lus (P1-03), jamais dans un contexte, une
  recherche, un résumé. **Salons confidentiels** : lus pour la conversation
  qui s'y tient, mais rien n'en sort.

### 5.3 Répondre en privé
- Quand une réponse ne peut pas être dite dans le salon (le modèle signale
  qu'il a besoin d'une info retirée, ou une action de lecture sensible), la
  shade le dit naturellement (« je te réponds en privé ») et envoie la réponse
  **via `bot.notifications`** (règle 11), avec une `NotificationSource`
  honnête (« la shade X, à ta demande, depuis <serveur> »), contenu uniforme
  + variables. Ajouter le service `shades` au registre des notifications si
  ce n'est pas déjà fait (P1-06).
- Le contrôle « le demandeur a accès à l'origine » s'applique aussi au privé.
- DM fermés (`Forbidden`) → la shade le dit dans le salon sans rien révéler.

### 5.4 Panneau `/config`
- Les salons confidentiels / aveugles sont déjà réglables (P1-02) : ajouter
  une courte explication de leur effet.
- Signaler les salons dont le nom ressemble à du staff (`staff`, `mod`,
  `admin`… par langue, liste de données) **et** visibles par `@everyone` :
  une ligne d'avertissement avec `<#id>` (jamais `channel.name` d'un salon
  que Moddy ne voit pas, règle 12).

### 5.5 Ne plus être lu (`shades/privacy.py`)
- `opt_out(user_id, scope: "global" | guild_id)` → `shade_privacy` + ensemble
  Redis `shades:optout:global` / `shades:optout:<guild_id>` (lecture sur le
  chemin chaud, **implémente le point d'accroche** de P1-03).
  Au démarrage, recharger les ensembles Redis depuis la base si absents
  (Redis vidé) ; Redis absent → lecture via un cache mémoire borné chargé à la
  demande.
- Effets : messages de ce membre ni perçus, ni stockés dans l'anneau, ni
  résumés, ni recherchés, ni mémorisés ; ses entrées encore dans l'anneau
  sont **retirées** au moment de l'opt-out. Aucune trace envoyée à la
  télémétrie (P1-09) pour lui.
- La shade lui répond **une dernière fois** pour confirmer (quand l'opt-out
  vient d'une conversation, P1-08), puis plus du tout.
- `opt_in(...)` : uniquement depuis `/preferences` (revenir sur son choix).

### 5.6 Effacer ses données
- `erase_my_data(user_id)` : supprime **tout ce que Shades sait de lui** :
  tours où il est demandeur ou participant (`shade_turns` : supprimer la
  ligne si c'était son tour ; sinon **réécrire** le contenu compressé pour
  retirer ses messages, ou supprimer le tour entier si c'est plus sûr —
  choisir, justifier, tester), entrées de l'anneau Redis, états de
  conversation où il apparaît. Point d'extension pour la mémoire (P2-06) et
  les archives (P2-20).
- **Conservés** (motif légitime de sécurité, à valider juridiquement — le
  rappeler dans le compte rendu) : blocages actifs et tentatives `severe`
  pendant leur durée de conservation.
- **Irréversible → confirmé par un bouton que seul lui peut cliquer** :
  `DynamicItem` persistant `moddy:shades:erase:<user_id>:confirm|cancel`,
  vérification `interaction.user.id == user_id` à chaque clic.
- Le périmètre s'arrête à Shades : pour le reste (cas, sanctions, autres
  modules, compte), message qui redirige vers le support existant.
- Personne ne peut effacer ou masquer quelqu'un d'autre.

### 5.7 `/preferences`
- Nouvelle section « Shades » dans `cogs/preferences.py`, sur le modèle des
  sélecteurs existants (`DynamicItem`, propriétaire seul) : « Ne plus être lu
  par les shades » (partout / sur ce serveur / non) et bouton « Effacer mes
  données Shades » (ouvre la confirmation de §5.6).
- i18n 5 locales ; vues persistantes enregistrées.

### 5.8 Suppression automatique (rétention)
- Boucle `@tasks.loop(hours=1)` (dans `cogs/shades.py` ou un cog dédié) :
  supprime par lots bornés les `shade_turns` dont `expires_at < now()` et non
  signalés ; chaque itération protégée (règle 13), aucune itération ne peut
  arrêter la boucle.
- Rétention par défaut : **5 jours** (plage du plan : 3 à 7), réglage équipe.
- Tours **signalés** (`flagged`, posé par blocage, tentative `serious` /
  `severe`, alerte) : conservés jusqu'à traitement, avec un plafond
  (ex. 30 jours) puis suppression.
- `shade_attempts` : même principe avec sa propre durée.

## 6. Tests (`tests/shades/`)

- `test_confidentiality.py` : cas du plan (admin demande dans `#général` ce
  qui s'est dit dans `#staff` → non inclus), fils privés, overwrites de
  membre, administrateurs, `@everyone` refusé puis rôle autorisé, salon
  supprimé / inconnu → non inclus, comparaison jamais plus permissive que
  Discord ; invalidation du cache aux événements.
- `test_context_confidentiality.py` : un morceau non inclus n'atteint jamais
  le prompt ; salon confidentiel ; aveugle.
- `test_private_reply.py` : passage par `bot.notifications` (jamais
  `user.send`), source honnête, DM fermés.
- `test_privacy.py` : opt-out global / serveur, retrait de l'anneau, reprise
  après vidage de Redis, opt-in seulement via `/preferences`, effacement
  (tours supprimés ou réécrits, données de sécurité conservées), bouton
  cliquable par le seul propriétaire.
- `test_retention.py` : suppression par lots, signalés conservés puis
  supprimés au plafond, boucle robuste aux erreurs.
- Vues persistantes et i18n.

## 7. Critères de « terminé »

- [ ] Aucune information ne peut passer d'un salon à un salon dont le public
      n'est pas inclus (tests sur les cas du plan) ; en cas de doute, bloqué.
- [ ] Réponses privées uniquement via les notifications.
- [ ] Opt-out effectif immédiatement, partout où la shade lit ; effacement
      confirmé par le seul intéressé.
- [ ] Les tours expirés disparaissent automatiquement ; les signalés sont
      gardés le temps prévu.
- [ ] `python3 -m pytest -q` et `tests/test_persistent_views.py` verts.

## 8. Documentation à mettre à jour

- `CLAUDE.md` : arborescence (`shades/confidentiality.py`, `shades/privacy.py`),
  ligne `cogs/preferences.py` (section Shades).
- `docs/integration/SHADES_INTEGRATION.md` (opt-out lisible par le
  dashboard, rétention), `docs/integration/REDIS_COMMUNICATION.md`
  (`shades:aud:*`, `shades:optout:*`), `docs/guides/NOTIFICATIONS.md` si besoin.
- `PLAN.md` §8.8, §9.6 (préciser : partie 1 = suppression, archivage en
  P2-20), §9.7.
- Compte rendu + tableau d'avancement.

## 9. Passation

Pour P1-08 : `privacy.opt_out`, `privacy.erase_my_data` (à exposer comme
actions natives), `result_visible_in(channel, sensitivity)` ; pour P1-09 :
la fonction qui dit si un utilisateur a refusé (la télémétrie doit l'exclure).

## 10. Précisions (ajoutées par P1-06)

- **Où brancher le contrôle de confidentialité** : les morceaux de contexte
  passent par `shades/provenance.py::wrap(chunks, *, names, delimiter)`,
  appelé par `shades/prompt.py::context_text` (contexte antérieur, puis
  messages à traiter). Filtrer **avant** cet appel, dans
  `services/shades_service.py::_full_turn` (où `TurnInput.context_texts` est
  aussi rempli : c'est la liste qui sert à `check_output` pour savoir si un
  lien ou une donnée perso était déjà visible — un message filtré doit en
  sortir aussi, sinon la shade pourrait le recopier).
- `check_output` retire déjà les données perso **nouvelles** (mail, tél.,
  carte, IBAN, NIR) ; P1-07 n'a pas à le refaire.
- Les tours refusés sont enregistrés avec `outcome = "refused"` et
  `prompt = None` : l'effacement doit les couvrir aussi (`shade_turns`), ainsi
  que `shade_attempts` (extraits courts) du membre.
