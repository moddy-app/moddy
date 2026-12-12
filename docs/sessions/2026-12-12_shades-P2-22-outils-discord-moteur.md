# 2026-12-12 — Shades P2-22 : outils Discord manquants et réglages du moteur

Branche `shades`. Brief : `docs/features/shades/sessions/P2-22-outils-discord-moteur.md`.
Modèle utilisé : **Opus 5.5**.

Origine : comparaison avec l'ancien bot « Soya » (`kymrapro-del/soya`,
`ai/brain/`), qui donnait 64 outils Discord à son modèle. On a repris les
**besoins** qui manquaient à Shades, pas le code ni ses raccourcis (pas
d'appel d'API générique, pas de « nuke », pas de DM direct, pas de sanction
décidée par une regex).

## Ce qui a été fait

- **14 actions** dans `services/server_actions_extra.py` (déclarations),
  `services/server_actions_extra_impl.py` (handlers, chargés au premier
  appel), `services/server_action_extra_params.py` (modèles Pydantic) ;
  ajoutées à `actions.registry.ACTION_MODULES` :
  - `messages.purge` (HIGH) : ≤ 100 messages de moins de 14 jours, filtres
    auteur / texte, jamais les épinglés (sauf `include_pinned`) ni la demande
    elle-même ; snapshot = nombre par auteur, **aucun contenu**.
  - `channels.lock` / `channels.unlock` (HIGH, l'un l'autre) : quatre bits
    d'écriture refusés à @everyone ; l'unlock ne remet que ces bits, le reste
    de l'overwrite reste ; `data.still_writing` liste les rôles qui écrivent
    toujours (leur propre *allow*).
  - `server.pause_invites` / `server.resume_invites` (HIGH) : actions
    d'incident natives de Discord (24 h max) ; les deux dates sont toujours
    envoyées (endpoint PUT) pour ne pas effacer celle qu'on ne touche pas.
  - `members.set_nickname` (MEDIUM, `targets`) + inverse
    `members.revert_nickname` (snapshot, refusé si changé depuis).
  - `voice.move` / `voice.disconnect` (MEDIUM, `targets`) : Move Members
    vérifié dans la destination **et** là où est le membre ; jamais vers un
    salon que le membre ne pourrait pas rejoindre lui-même.
  - `threads.create` (LOW) : public, privé (droit vérifié dans le salon) ou
    depuis un message (toujours public).
  - `invites.create` (LOW) : 24 h par défaut, 7 jours max ; le lien revient
    dans `data.links`.
  - `blocked_words.add` / `.remove` (MEDIUM, l'un l'autre) / `.list` (READ) :
    **une** règle AutoMod Discord « Moddy — blocked words » créée par le bot,
    jamais une autre règle ; mots en minuscules, ≤ 60 caractères, ≤ 1000.
- **Salut sans outils** (`shades/bare.py`, 5 langues) : un message qui n'est
  qu'un salut, le nom de la shade, un merci, des mentions ou des emojis ne
  reçoit aucun outil (`_Tooling.build` : `tools = []`, et `tools.search` ne
  trouve rien non plus). « oui », « ok vas-y », « go » ne sont **pas** des
  saluts (réponses à une question de la shade). Un message sans texte (vocal,
  image) n'est pas un salut.
- **Appel d'outil écrit en texte** (`shades/leak.py` `tool_call_text`,
  marqueur `tool_call_text`) : jamais envoyé ; `brain._without_leak` relance
  une fois le modèle **avec ses outils** et `TOOL_CALL_NOTE` (« fais l'appel
  d'outil lui-même »). Sans outils : silence, comme une fuite.
- **Lien fait par une action** : `_Tooling.allowed_texts` pointe sur le
  `context_texts` du tour ; un résultat avec `data.links` l'y ajoute, donc le
  contrôle de sortie laisse passer l'invitation que l'action vient de créer
  (et seulement elle).
- Textes (descriptions, lignes « human », 10 raisons de refus) dans les
  5 langues.

## Fichiers

Nouveaux : `services/server_actions_extra.py`,
`services/server_actions_extra_impl.py`, `services/server_action_extra_params.py`,
`shades/bare.py`, `tests/actions/test_server_actions_extra.py` (22),
`tests/shades/test_bare_and_tool_text.py` (35), le brief P2-22.
Modifiés : `actions/registry.py`, `services/shades_service.py`,
`shades/leak.py`, `shades/brain.py`, `tests/actions/test_spec_registry.py`
(le test supposait moins de 100 actions), 5 locales, `CLAUDE.md`,
`docs/guides/ACTIONS.md`, `docs/features/SHADES.md`,
`docs/features/shades/README.md`, `docs/features/shades/TEST_REQUESTS.md`.

## Décisions

- Les actions vivent dans un **fichier à part** (pas dans `server_actions.py`)
  pour ne pas toucher aux fichiers qu'une autre session modifie en ce moment.
- `server.pause_invites` plutôt qu'un verrouillage de tous les salons : c'est
  l'outil anti-raid de Discord, réversible, une seule requête.
- `blocked_words.*` sur l'AutoMod **natif** de Discord : rien ne tourne chez
  Moddy, et la règle reste visible / modifiable dans les réglages du serveur.
- Pas de sanction en « fast-path » regex (comme Soya) : une sanction passe
  toujours par le juge (RL-03, zéro sanction obtenue par persuasion).

## API exposée

- Actions : `messages.purge`, `channels.lock`, `channels.unlock`,
  `server.pause_invites`, `server.resume_invites`, `members.set_nickname`,
  `members.revert_nickname` (inverse, surfaces humaines), `voice.move`,
  `voice.disconnect`, `threads.create`, `invites.create`,
  `blocked_words.add`, `blocked_words.remove`, `blocked_words.list`.
- `services.server_actions_extra` : `BLOCKED_WORDS_RULE`, `BLOCKED_WORDS_MAX`,
  `BLOCKED_WORD_MAX_LEN`, `LOCK_PERMISSIONS`, `PAUSE_MAX_HOURS`, `PURGE_MAX`,
  `PURGE_MAX_AGE_DAYS`, `PURGE_SCAN`.
- `shades.bare.is_bare(text, names) -> bool`.
- `shades.leak.tool_call_text(text) -> bool`, `TOOL_CALL_MARKER`,
  `TOOL_CALL_NOTE` ; `verdicts["leak"]["tool_call_text"]`.
- Contrat de résultat : `ActionResult.data["links"]` = liens créés par
  l'action, autorisés dans la réponse de ce tour.

## Tests

`pytest` : 6333 passés, 2 ignorés, 2 échecs **qui ne viennent pas de cette
session** :
- `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
  (échec connu, sans rapport) ;
- `tests/shades/test_ram_budget.py::test_bench_runs_and_stays_in_budget` :
  le budget d'import était **déjà dépassé** au commit de départ `6bf6090`
  (16 623 Kio pour 16 384). Mesuré : `e4d9d6e` 15 893, `13f0ac8` 15 940,
  `a942205` 16 525 (le saut), `6bf6090` 16 623. Cette session ajoute environ
  25 Kio (déclarations + `bare.py`).

## Suites / à faire

- **Budget RAM** : à ramener sous 16 384 Kio par la session qui a ajouté le
  saut de `a942205` (fuite de raisonnement, langue de réponse, outil slowmode,
  export debug), ou relever le plafond si l'équipe le décide.
- **Invitation du bot** : pour que ces actions marchent, le bot doit avoir
  `manage_guild`, `move_members`, `connect`, `create_private_threads`,
  `create_instant_invite` (ajoutées à l'invitation de
  `scripts/set_test_bot.sh`, `permissions=1478426488055` ; un bot déjà invité doit être réinvité ou recevoir ces droits). Sans elles, l'action
  est refusée proprement (`bot_perms`), rien ne casse.
- Pas encore fait : création d'emoji, construction d'un serveur en un lot
  (plan multi-étapes), présence vocale.

## Correctif après déploiement (même jour)

- **Erreur vue dans les logs du bot de test** : `ProviderError HTTP 400 … Invalid signature in thinking block. The block is bound to a different conversation`.
  Cause : `tools.search` ajoute des outils à `inp.tools` en cours de tour ; la liste d'outils fait partie du préfixe auquel Bedrock lie la signature d'un bloc de raisonnement, donc le bloc rejoué à l'étape suivante est refusé.
  Correctif : `shades/brain._generate` retient la liste d'outils sous laquelle chaque pensée est née et retire du rejeu celles d'une liste différente (le conseil de l'erreur elle-même). Test : `test_thought_dropped_when_tools_search_adds_a_tool`.
- **Datadog** : la clé du bot de test est valide sur US5 et l'intake LLM Obs répond 202, mais l'org ne garde rien (aucune métrique `ml_obs.*`, les API de lecture logs / APM / LLM Obs répondent « No valid indexes specified »). À activer côté org (LLM Observability), rien à changer dans le code. La `DD_API_KEY` de production est refusée par US5 (403).
- Connu, hors session : `test_suspicion.py::test_the_shade_is_told_why_and_until_when` est instable (environ 1 run sur 3).

## Métriques Datadog et tableau partagé (même jour, plus tard)

- **« gpt-4.1-mini sans raison »** : les 19 appels `gpt-4.1-mini` du bot de test
  datent tous du 2026-12-11 entre 18:41 et 18:44 UTC. C'était le modèle des
  paliers 1-2 du rôle `turn` dans l'ancien catalogue (OpenAI), avant le passage à
  Bedrock (13f0ac8, puis dc3fedd, tout en Haiku 5.5). Ce n'est pas un repli :
  aucun rôle n'a de `fallback`, il n'y a pas de surcharge Redis
  (`gateway:llm:catalog` absente), et depuis aucun appel IA n'est allé chez
  OpenAI, sauf la modération et les embeddings (table `api_calls`).
- **Tableau vide sur datadog.moddy.app** : les widgets lisaient la source
  `llm_observability` (avec `indexes: ["*"]`, retiré) depuis un lien partagé.
  Ajout de `shades/telemetry_metrics.py` : chaque trace exportée devient des
  métriques `moddy.shades.*` (comptes + distributions, métadonnées seulement,
  tous les tours même échantillonnés), envoyées par l'exportateur
  (`/api/v2/series` et `/api/v1/distribution_points`, `urllib`, jamais
  d'exception). Le tableau `docs/infra/datadog/shades-dashboard.json` est
  réécrit sur ces métriques (16 widgets, variable `env`). Tests :
  `tests/shades/test_telemetry_metrics.py` ; les tests de télémétrie existants
  ne touchent plus le réseau.
- **À vérifier** : la connexion Datadog MCP de cette session voit une
  organisation US5 vide (un seul tableau, aucune donnée, aucune métrique
  `moddy.*` alors que l'envoi a reçu 202 avec la clé du bot). Le tableau
  `3p2-tm9-iu8` (et donc le lien de datadog.moddy.app) est très probablement
  dans une autre organisation que celle où le bot envoie. Il faut créer le
  tableau dans la bonne organisation et changer le secret `DATADOG_DASHBOARD_URL`
  du Worker `moddy-datadog-gate`.

## Tours moins chers et plus rapides (même jour, encore plus tard)

Mesure sur le bot de test (20 h, table `shade_turns` / `api_calls`) : une
réponse coûte en moyenne ~0,00067 $ (10 070 tokens en entrée dont 5 700 lus en
cache, 224 en sortie) et prend ~4,9 s de bout en bout : 1,5 s de fenêtre de
regroupement, ~0,5 s de modération de la demande, ~0,4 s d'embedding des
skills, ~2 s de modèle, ~0,5 s de modération de la réponse. Un tour sur cinq
ne lisait rien en cache. Rien de ce qui suit ne change les réponses.

- **Pendant la fenêtre de 1,5 s** (`services/shades_service._prewarm`) : la
  modération de la demande (`safety.prewarm_request`) et, quand la shade est
  clairement appelée, l'embedding des skills (`skills.prewarm`) partent sur le
  message seul. Le tour attend ensuite le même appel au lieu de le refaire
  (`safety._moderation` : appel partagé par texte et par client, 120 s, un
  échec n'est jamais gardé). Gain attendu : ~0,9 s par tour appelé.
- **Second point de cache Bedrock** (`bedrock_wire.build_converse_body`) : une
  requête avec outils se termine par un `cachePoint` ; l'appel suivant d'une
  boucle d'outils (ou une régénération) lit toute la requête précédente au
  prix du cache (~3 000 tokens de moins facturés plein tarif par appel suivant,
  et une réponse qui démarre plus vite). Interrupteur `BEDROCK_TAIL_CACHE=0`.
  **Non vérifié en direct** : la clé Bedrock est une variable scellée sur
  Railway ; à confirmer sur les prochains tours du bot de test (`tokens_cached`
  d'un tour à deux appels ≈ son `tokens_in` moins la fin).
- **Liste d'outils stable** (`actions.registry.select_relevant`) : le choix est
  rendu dans l'ordre de déclaration. Les outils sont en tête du préfixe mis en
  cache : le même ensemble donne maintenant les mêmes octets, donc le cache tient
  même quand seul le classement a bougé.
- **Cache raté à chaque message (constaté juste après, 13:37-13:41 UTC)** : 0
  token lu en cache sur la plupart des tours d'une conversation, ~8 500 tokens
  facturés plein tarif à chaque fois. Cause : la liste d'outils est en tête du
  préfixe mis en cache et elle change d'un message à l'autre (les mots du
  message *et* des messages récents choisissent 6 outils sur ~110) ; un seul
  outil « de remplissage » différent et tout le préfixe (~6 000 tokens) est
  rechargé. Correctif (`actions/adapters/ai_tools._stable_pick`) : pour un même
  membre dans un même salon, la liste du tour précédent est gardée (10 min)
  tant qu'elle contient tous les outils que les nouveaux mots désignent ; sinon
  nouvelle liste. Les outils utiles sont toujours proposés, seuls les outils
  de remplissage restent les mêmes.
  Premier essai trop étroit (13:57-14:00 UTC, encore 0 en cache) : la liste
  était gardée par membre et les mots récents de la conversation (dont les
  réponses de la shade, différentes à chaque tour) suffisaient à la changer.
  Maintenant : une liste par salon (si ce membre a droit à tous ses outils),
  et seul le message lui-même peut forcer une nouvelle liste. Chaque tour
  écrit l'empreinte de sa liste dans les logs (`Shades turn … tools <hash>`).
- **Moins de tokens par tour** : sur un message qui ne demande rien de précis,
  les 6 places libres de la liste étaient remplies par les premiers outils
  déclarés (`adaptive_slowmode.*`, `ai_detector.configure`…), ~1 500 tokens de
  schémas payés à chaque tour pour rien. Maintenant un message non vide ne reçoit
  que les outils que ses mots (ou ceux de la conversation) désignent, plus les
  outils toujours proposés et `tools.search` / `skills.read` ; `tools.search`
  trouve n'importe quel autre outil quand il le faut. Un message vide (réveil
  programmé, initiative) garde l'ancien choix.
- À savoir pour le tableau : `moddy.shades.llm.tokens.input` compte aussi les
  tokens lus en cache (facturés ~10 fois moins). Le coût réel est la courbe
  « Cost ».
- Tests : `tests/shades/test_turn_speed.py` (14) ; `test_spec_registry` vérifie
  la présence de `shades.react` au lieu de sa position.
- Connu, hors session : `tests/test_translate_button.py::TestDefaultEnabled::
  test_runs_where_nothing_is_stored_and_can_be_paused` échoue déjà sur `shades`
  sans ces changements ; `test_suspicion` reste instable (texte des minutes
  calculé sur l'heure réelle).
- Pistes non faites (elles changent quelque chose) : raccourcir la fenêtre de
  1,5 s, baisser l'effort de réflexion du modèle, cache d'une heure (écriture
  2× plus chère, utile seulement pour les serveurs calmes).

### API exposée

- `shades.safety.prewarm_request(llm, text, *, guild_id, user_id)` — démarre la
  modération de la demande, ne lève jamais.
- `shades.skills.prewarm(bot, redis, guild, channel, text)` — remplit les caches
  d'embedding des skills, ne lève jamais.
- `gateway.llm.bedrock_wire.build_converse_body(..., tail_cache=True)` ;
  `BedrockAdapter(..., tail_cache=True)` ; `GatewayConfig.bedrock_tail_cache`
  (`BEDROCK_TAIL_CACHE`).

## Messages en attente (même jour, ensuite)

Constat : Moddy « ne répondait plus » après un redémarrage. Le conteneur
arrêté en plein tour gardait le verrou 60 s ; les messages arrivés pendant ce
temps allaient dans `pending`, qui n'est lu qu'au tour suivant, lequel ne
démarre que si quelqu'un réécrit. Même chose sans redémarrage : une question
posée pendant que Moddy génère sa réponse attendait le message d'après.

- `shades/conversations.py` : l'**ask** d'une conversation
  (`shades:asks:<clé>`, le dernier message adressé à la shade arrivé pendant un
  tour, 5 min) + l'index `shades:asks`. `take_ask` est atomique (une seule
  instance le prend) ; un ask de plus de 5 min est jeté (une réponse aussi
  tardive paraît folle).
- `services/shades_service.run_turn` : un message refusé par le verrou devient
  aussi l'ask ; le tour qui tenait le verrou, une fois relâché, lance un tour
  pour l'ask (les messages intermédiaires y sont regroupés). Ce que la fenêtre
  de 1,5 s regroupe déjà efface l'ask du même auteur (déjà répondu) ; celui
  d'un autre membre garde son tour.
- `cogs/shades.py` : la boucle de 30 s appelle `sweep_asks` : les asks d'une
  conversation sans verrou (tour mort) sont répondus.
- Les messages de simple contexte (`addressed == "no"`) ne créent jamais d'ask.
- Tests : 8 dans `tests/shades/test_lock.py` (réponse juste après, seul le
  dernier ask a un tour, pas de double réponse, autre auteur, reprise par le
  balayage, ask trop vieux, restauration).

### API exposée

- `shades.conversations` : `asks_key`, `ASKS_INDEX`, `ASK_MAX_AGE_S`,
  `add_ask(redis, key, payload)`, `take_ask(redis, key, *, now=None)`,
  `drop_ask(redis, key, *, author_id=None)`, `orphan_asks(redis, *, now=None)`.
- `services.shades_service` : `dispatch_ask(bot, ask, *, sleep=…) -> bool`,
  `sweep_asks(bot) -> int`.
