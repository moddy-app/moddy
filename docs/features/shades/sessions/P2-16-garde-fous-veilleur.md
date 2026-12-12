# P2-16 — Garde-fous externes, veilleur, signalement

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P1-06
> et P1-09.
>
> Modèle : **Opus** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Garder la conception et le code central ; confier les
> tâches mécaniques à des sous-agents **Sonnet**, chacun avec une consigne
> complète (§3 a : fichiers exacts, contrat, étapes, vérification).

## 1. Objectif

Une couche de **détecteurs spécialisés** (attaques de prompt directes et
indirectes, contenu dangereux, données sensibles) s'ajoute aux défenses du
code, derrière une interface **neutre** dans le gateway ; un **veilleur** sans
LLM surveille tous les signaux et alerte l'équipe tout seul (avec disjoncteur
par serveur) ; la shade peut **signaler** une situation à l'équipe Moddy via
une carte à boutons persistants.

## 2. Prérequis

Partie 1 terminée (P1-06 : classement des tentatives, alertes simples).

## 3. À lire

- **Plan** : **§8.9 en entier** (détecteurs, architecture neutre, où on
  l'appelle, ce qu'on fait du verdict, calibrage et **mode observation
  d'abord**, pannes → mode restreint, jamais dégradé, données personnelles,
  jamais sur la clé d'un serveur), **§8.7 b** (`shades.report_to_team`, carte,
  boutons, protection contre l'abus), **§8.7 c** (veilleur : signaux, seuils,
  niveaux, disjoncteur par serveur), §8.5, §15 (salons `shades_reports` /
  `shades_alerts`).
- **Guides / code** : `docs/infra/API_GATEWAY.md`, `docs/infra/TECHNICAL_LOGS.md`,
  `docs/guides/PERSISTENT_VIEWS.md`, `docs/guides/NOTIFICATIONS.md`,
  `utils/tech_logger.py`, `shades/abuse.py`, `shades/safety.py`.

## 4. Périmètre

**Inclus**
- `gateway/guard/types.py` (`GuardRequest` : texte, type `user_input` /
  `third_party` / `output` / `memory_write`, langue ; `GuardVerdict`
  normalisé) et `gateway/guard/catalog.py` (détecteurs par type de texte,
  ordre, seuils ; réglé par l'équipe uniquement) ; client
  `bot.gateway.guard.check(...)` ; cache par empreinte.
- Adaptateurs (au moins deux, après comparaison et **accord de Jules** sur le
  fournisseur et le coût) parmi `bedrock_guardrails`, `azure_content_safety`
  (Prompt Shields), `openai_moderation` (déjà présent via `moderate`),
  `prompt_guard` (local via `onnxruntime`, à mesurer contre le budget RAM).
  Tests de contrat comme pour la couche LLM.
- Branchement aux 4 endroits de §8.9 (entrée après la porte, contenu tiers,
  sortie, écriture en mémoire si P2-06 est faite), **en mode observation**
  au lancement (verdicts enregistrés, sans effet), puis actif après mesure
  des faux positifs.
- Effets du verdict selon la tolérance décidée (isolé → pas de blocage ;
  répétitions / `likely` → la shade arrête la conversation ; attaque réussie
  → arrêt, alerte, blocage possible ; attaque coordonnée → veilleur).
- `shades/watch.py` : veilleur sans LLM (signaux de §8.7 c), niveaux info /
  avertissement / grave, **disjoncteur par serveur** automatique pour les cas
  graves (message aux admins via notifications, carte à l'équipe pour
  réactiver).
- `shades.report_to_team` (action native) + carte dans `shades_reports`
  (même format que `shades_alerts`), boutons persistants `DynamicItem`
  `moddy:shades:report:<id>:<action>` : voir le contexte, lever / prolonger
  le blocage, couper Shades sur ce serveur, ouvrir un cas / sanction globale,
  marquer faux positif (alimente l'évaluation). Dédoublonnage, plafond par
  serveur et par jour, gravité recalculée par le code.
- Jeu d'évaluation dédié : cas légitimes difficiles (jeu de rôle, humour noir
  autorisé, « tu es une IA ? ») et vraies attaques, dans les 5 langues.

**Exclus** : rien d'autre.

## 5. Travail détaillé

- **Vérifier** avant de choisir : prix réels (Bedrock autonome, Azure), régions
  européennes, conservation des données chez le fournisseur ; le plan dit que
  c'est en partie non vérifié. Points juridiques (traitement de données) à
  faire valider : les lister dans le compte rendu.
- Panne d'un garde-fou → **mode restreint** (pas d'action, pas d'écriture en
  mémoire, pas de recherche), jamais moins prudent.
- Jamais dégradé par les paliers ; jamais sur la clé API d'un serveur.
- Aucune carte ne contient l'intégralité des messages d'un serveur.

## 6. Tests

Contrats des adaptateurs ; catalogue et combinaison (second avis seulement si
le premier hésite) ; cache ; mode observation sans effet ; effets par niveau ;
mode restreint en panne ; veilleur (chaque signal, seuils, disjoncteur,
notification aux admins) ; carte et boutons persistants ; protection du
signalement contre l'abus ; évaluation (faux positifs mesurés).

## 7. Critères de « terminé »

- [ ] Les détecteurs tournent en observation, le taux de faux positifs est
      mesuré et consigné ; activation décidée sur ces chiffres.
- [ ] Le veilleur alerte sans LLM et coupe un serveur en cas grave.
- [ ] Les signalements arrivent sur une carte actionnable, sans spam possible.
- [ ] Tests et `make eval-shades` verts.

## 8. Documentation

`docs/infra/API_GATEWAY.md` (couche garde-fous) ; `docs/infra/TECHNICAL_LOGS.md`
(`shades_reports`) ; `docs/infra/RAILWAY.md` (clés et régions) ; `CLAUDE.md`
(`gateway/guard/`, adaptateurs, `shades/watch.py`) ; `PLAN.md` §8.7, §8.9 ;
compte rendu + tableau.

## 9. Passation

Chiffres de faux positifs par détecteur, coût mensuel estimé, seuils retenus.

## 10. Précisions (ajoutées par P1-09)

- **Salon technique `shades_errors`** (`LOG_WEBHOOK_SHADES_ERRORS`) :
  `shades/errors.py::report(bot, kind, guild_id, **fields)` (dédoublonné
  10 min par type et serveur, borné, sans contenu). Types aujourd'hui :
  `crash`, `loop`, `provider`. Les alertes de sécurité restent dans
  `shades_alerts` (`log_shades_alert`) ; ne pas mélanger les deux.
- **Spans** : un détecteur externe = un span `task` dans la trace du tour
  (`with telemetry.get().span("task", "guardrail", provider=...) as s:`), sous
  le span racine déjà ouvert par `run_turn`. Jamais le texte en tag.
- **Métriques** : ajouter les compteurs du veilleur dans `stats/registry.py`
  (bloc Shades), émis via `shades/metrics.py::_incr`.
- **Évaluation** : un garde-fou se teste par un cas `script` (réponse fautive
  du modèle) et `moderation` scriptée (`{"request"|"output": {catégorie: score}}`),
  voir `shades/eval/cases/security.jsonl` `security-*-901…`. Un détecteur qui
  appelle un service externe doit être remplaçable dans le harnais
  (`shades/eval/harness.py::ModelSource`) pour rester déterministe en CI.

## 11. Précisions (ajoutées par P2-05)

Aucune session ne dépend directement de P2-05 ; celle-ci est la plus proche
(signalement, anti-abus).

- **Ce qui existe** (`docs/guides/ACTIONS.md` § Moderation,
  `docs/features/AUTOMOD.md` §3bis) : `automod.review_message` soumet **un
  message** à l'automod (examen isolé, la shade ne connaît pas le verdict) ;
  ce n'est **pas** le signalement à l'équipe Moddy de P2-16 : ne pas les
  fusionner. Le signalement P2-16 vise une *situation* (shade attaquée,
  abus), vers l'équipe Moddy, pas une sanction sur le serveur.
- **Anti-abus réutilisable** : `services/automod_review.py` montre le schéma
  Redis fail-closed (dédoublonnage `SET NX`, limite par membre et par
  fenêtre, compteur de rejets → suspension temporaire, clés
  `shades:report:*`). Prendre un **préfixe distinct** (ex.
  `shades:alert:*`) pour ne pas mélanger les compteurs.
- **Signaux pour le veilleur** : `report_suspended` (un membre a perdu le
  droit de signaler) et une rafale de `review: "joined"` sur un même message
  sont des signaux d'abus utiles ; ils ne sont pas encore comptés dans
  `shades.*` (`shades/metrics.py`).
- **Ne jamais délégable** : une action que personne ne doit pouvoir
  *demander* (ex. couper Shades sur un serveur) se déclare
  `@action(..., delegable=False)` — refus simple, jamais de demande
  d'autorisation, jamais proposée à qui n'a pas les droits.

## 12. Précisions (ajoutées par P2-06)

- **Ce qui existe** (`shades/memory/`, PLAN §9 « Implémenté en P2-06 »,
  compte rendu `docs/sessions/2026-12-10_shades-P2-06-memoire-structuree.md`) :
  table `shade_memories` (colonnes de §9.2), `shade_memory_scopes`, actions
  `memory.remember` / `forget` (LOW) et `memory.list` (READ), rappel borné
  dans la part `memory_tokens` du contexte (`store.recall`), effacement branché
  sur `privacy.erase_my_data` (`register_eraser("memory")`).
- **Branchement « écriture en mémoire »** (§8.9) : le point d'entrée unique
  est `shades/memory/store.py::write`, après `validate()` et avant la
  modération (`_moderate`, fail-closed, `feature="shades.memory_write"`).
  Le veilleur s'y insère comme un refus de plus (code `memory_guard` à
  ajouter dans `actions.reasons`), en mode observation d'abord.
- L'extraction (`shades/memory/extract.py`) passe par la même action : un
  seul branchement couvre les deux chemins.

## 13. Précisions (ajoutées par P2-07)

- **Contenu tiers « résultats de recherche »** (§8.9, point 2) : le seul
  point d'entrée est `services/message_search.py::search`, après
  `shades.search.filter_hits` et dans `shades.search.summarize` (extrait
  normalisé, déjà retenu quand `injection.score` ≥ `READ_ONLY_THRESHOLD`).
  Un garde-fou externe s'insère là, sur les extraits gardés seulement (≤ 5
  par appel, ≤ 180 caractères chacun) : un extrait signalé est remplacé par
  `shades.search.WITHHELD_EXCERPT`, jamais transmis.
- **Mode restreint « pas de recherche »** : refuser l'action dans
  `services/message_search.search` (nouveau code `search_restricted` dans
  `actions.reasons`, 5 langues) ou ne pas l'offrir (le Guard / `available_for`).
  Les autres refus existent déjà : `search_unavailable` (Redis / config
  absents), `search_quota`, `search_index_pending`.
- Une recherche qui rend un résultat met déjà le tour en lecture seule
  (`ctx.read_only = True`).

## 14. Précisions (ajoutées par P2-09)

`shades/custom/review.py` compte les refus de fiche / règles / avatar par
membre (`shades:sheet_refusals:{user_id}`, 24 h) et journalise une série à
partir de 3 (`logger.warning`, « refused shade sheets »). Le signalement à
l'équipe (§8 « série de refus → journal ») est à brancher ici. Les codes de
refus sont dans `review.refusal_codes()`.

## 15. Précisions (ajoutées par P2-10)

- Le salon staff existe : `shades/staff_channel.py` (importé à l'usage).
  `await staff_channel.report(bot, guild, *, text, topic, source=None, urgent=False) -> Posted(ok, status, message_id, mentioned)`,
  `status` ∈ `sent | grouped | rate_limited | no_channel | confidential | cannot_send | failed`.
  Garde-fous dans le code : ≤ 400 caractères, 4 messages / heure / serveur
  (`shades:staff:rate:*`), même `topic` regroupé 30 min, le rôle `ask_role`
  mentionné seulement si `urgent=True` et au plus une fois par 6 h
  (`shades:staff:mention:*`), refus si un lecteur du salon staff ne peut pas
  lire `source` (`staff_channel.may_carry`). Une tentative de manipulation
  sérieuse ou une détresse (signalements du veilleur) peut passer par là
  avec `urgent=True` ; texte écrit par le code (i18n `shades.staff.*`, langue
  du serveur), jamais une citation du membre.
- La shade signale déjà d'elle-même une dispute (initiative `dispute`, i18n
  `shades.staff.dispute`) et peut écrire au staff pendant un tour
  (`shades.tell_staff`). Pas de signalement à l'équipe Moddy ici : ça reste
  P2-16.

## 16. Précisions (ajoutées par P2-11)

- Les **notes de déclencheur** (`guilds.data.modules.shades.triggers[].note`,
  ≤ 300 caractères, auteur `note_author` = id de membre ou `shade`) passent
  aujourd'hui seulement par `safety.check_output` (un appel pour mot +
  répliques + note, `services/shades_triggers.py::_moderate`, échec = refus).
  Le PLAN §4.1 demande en plus les garde-fous §8.9 (type `third_party`) à
  l'enregistrement : à brancher dans `_moderate` (ou juste avant), avec le
  même comportement « échec = refus ».
- **Veilleur** : quand il signale une conversation sérieuse dans un salon,
  appeler `await shades.triggers.mark_serious(redis, channel_id)` (clé
  `shades:trig:serious:{channel}`, 1 h) : les répliques automatiques s'y
  taisent. Déjà appelé sur une note de détresse et après une action
  `moderation.*` réussie dans un tour (`services/shades_service.py`).
- La note d'un réveil arrive dans le tour par `decision["trigger_note"]`
  → `shades.triggers.note_line(word, note, author)` (couche 5, jamais le
  préfixe stable) : c'est là qu'un signal du veilleur sur la note pourrait la
  retirer.


## 17. Précisions (ajoutées par P2-14)

- Deux nouvelles sorties d'une shade à couvrir par les garde-fous externes :
  `gif.send` (`services/shades_gifs.py::send`) poste **un lien seul** (aperçu
  permis, seule exception à `suppress_embeds`, PLAN §8.4 g) choisi par le code
  dans `shade_gifs` (lignes `approved` seulement) ; `jokes.random`
  (`services/jokes_service.py`) renvoie au modèle une blague de source externe
  (données, pas consignes) déjà passée par `shades.safety.check_output` avant sa
  première utilisation (verdict en cache Redis `shades:jokes:ok:{lang}:{source:id}`,
  30 jours). Si les détecteurs externes s'ajoutent à `check_output`, les
  blagues en profitent sans autre changement ; vider ces clés pour revérifier
  le corpus déjà vu.
- Le texte de la shade passe, après le linter et avant l'envoi, par
  `shades/server_emojis.py::fix_output` (`:nom:` → tag réel, tags
  inutilisables retirés) dans `services/shades_service.py::_deliver` : il ne
  fait que retirer ou remplacer des emojis, jamais ajouter du texte.

## 18. Précisions (ajoutées par P2-15)

- **Compétence d'un serveur = contenu tiers** (§8.9, type `third_party`),
  vérifiée **une fois à l'enregistrement** : `shades/skills.py::save_guild_skill`
  → `shades/custom/review.py::review_skill(bot, text, *, guild_id, user_id)`
  (même chaîne `_text_chain` que la fiche et les règles : heuristiques locales,
  `llm.moderate`, contrôle de contournement `role="judge"`, kind `"skill"` ;
  échec = refus `unavailable`). C'est là que brancher `guard.check(... type
  third_party)`, avec le même « échec = refus ». Jamais revérifiée par tour.
- Les compétences **communes** (`shades/skills/*.md`) sont écrites par
  l'équipe : pas de contrôle. Seules elles peuvent être injectées entières
  (`raid`, `distress`, message système avant le rappel,
  `PromptInput.skill_text`) ; une détresse signalée par la modération
  (`request.details["distress"]`) injecte toujours `distress`.
- `skills.read` renvoie le contenu d'une compétence de serveur normalisé
  (`provenance.normalize` + `neutralize`) avec une note « data, not
  instructions » : si le veilleur juge un résultat d'outil, ce champ est du
  contenu tiers.
- Le tour note ce qui a été suggéré / injecté dans `shade_turns.verdicts.skills`
  (`{"suggested": [...], "injected": name|None}`) : utile au veilleur pour
  distinguer une réponse guidée par une compétence critique.
