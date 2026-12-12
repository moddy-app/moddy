# 2026-12-11 — Shades P2-14 : emojis du serveur, GIFs, blagues

Branche `shades`. Brief : `docs/features/shades/sessions/P2-14-emojis-gifs-blagues.md`
(aucune section « Précisions » présente).
Modèle utilisé : **Opus 5.5 (session de nuit, sous-agent)** (le brief prévoyait Sonnet).

## Ce qui a été fait

- **Emojis du serveur** (`shades/server_emojis.py`, paresseux) : comptage local
  dans `perception.push` (uniquement si le texte contient `<` et `:`), ZSET
  Redis bornée `shades:emo:{guild}` (50 emojis, 3 occurrences par message au
  plus, 30 jours). À chaque tour : ligne de contexte (≤ 8 emojis : favoris,
  puis les plus utilisés ; seulement utilisables par le bot — `is_usable` :
  disponible, pas réservé à un rôle qu'il n'a pas ; jamais les exclus ; aucune
  ligne si la fiche a un budget d'emojis nul). Avant l'envoi
  (`shades_service._deliver`) : `:nom:` → vrai tag, tag inutilisable retiré.
  `shades.react` accepte `:nom:` / `nom`, refuse exclus et réservés. Le
  linter compte les tags d'emojis du serveur dans le même budget que les
  emojis Unicode.
- **GIFs** : table `shade_gifs` + `db/repositories/shade_gifs.py`
  (`bot.db.gifs`) ; règles `shades/gifs.py` ; action `gif.send(tag)`
  (`services/shades_gifs.py`) : vocabulaire anglais fixe (40 étiquettes), le
  code choisit (approuvés, banques activées, pas un des 10 derniers s'il en
  reste un autre), lien posté seul avec aperçu ; fréquence
  `never | rare | sometimes` ; refus si le salon est « sérieux »
  (`shades:trig:serious`) ou si une action `moderation.*` a réussi dans le
  même tour (nouveau : `TurnState.done` rempli par `_Tooling._on_result`).
  Ajout par les admins (`/config`) : lien https d'hébergeur stable, CDN
  Discord refusé, téléchargement borné, SafeSearch via le gateway,
  `pending` si indisponible.
- **Blagues** : adaptateurs `gateway/adapters/blagues.py` (jeton,
  désactivé sans) et `gateway/adapters/jokeapi.py` (sans clé), client
  `gw.jokes`, règles de débit, rôle LLM `joke_adapt` (catalogue +
  `KNOWN_ROLES` + délai 20 s) ; `services/jokes_service.py` (interface
  `JokeSource`, ordre natif → adaptation, modération avant première
  utilisation, catégories sensibles, anti-répétition) ; action
  `jokes.random(category?)` (READ, jamais en initiative).
- **Config** : clés `server_emojis`, `gifs`, `jokes` (`shades/expression.py`,
  validées dans `modules/shades.py::validate_config` quand présentes) ;
  panneau `/config` → Shades → Déclencheurs → *Emojis, GIFs et blagues*
  (`modules/configs/shades_expression_config.py`, persistant, Modal V2
  d'ajout de GIF), i18n dans les 5 langues (panneau, descriptions d'actions,
  raisons de refus, erreurs de config).

## Vérification des API (brief §5)

Faite le 2026-12-11 sur les pages officielles :
- **Blagues API** (`https://www.blagues-api.fr`) : `GET /api/random`
  (`disallow=<type>` répétable), `/api/type/<type>/random`, `/api/id/<id>`,
  `/api/count` ; `Authorization: Bearer <jeton>` (jeton lié à un compte
  Discord, page de profil) ; réponse `{id, type, joke, answer}` ; types
  `global, dev, dark, limit, beauf, blondes` ; ~2 800 blagues. **Aucune limite
  de débit ni condition d'utilisation publiée** (API gratuite et open source) →
  plafonds prudents 20/min, 2 000/jour.
- **JokeAPI** (`https://v2.jokeapi.dev`) : `GET /joke/<catégories>` avec
  `lang`, `blacklistFlags`, `safe-mode`, `type`, `amount` ≤ 10 ; erreur 106 =
  aucune blague ; **120 requêtes/min** par client (429 + `Retry-After`) ;
  licence MIT ; l'auteur ne garantit pas la qualité hors anglais et allemand
  et décline toute responsabilité (surtout « Dark »). ~1 370 blagues, 6
  langues → plafond 60/min.

## Fichiers

Nouveaux : `shades/expression.py`, `shades/server_emojis.py`, `shades/gifs.py`,
`services/shades_gifs.py`, `services/jokes_service.py`,
`gateway/adapters/blagues.py`, `gateway/adapters/jokeapi.py`,
`gateway/clients/jokes.py`, `db/repositories/shade_gifs.py`,
`modules/configs/shades_expression_config.py`, `tests/shades/test_expression.py`,
ce compte rendu.

Modifiés : `shades/perception.py` (3 lignes), `shades/personality/lint.py`
(budget), `shades/native_actions.py` (react + 2 déclarations),
`services/shades_service.py` (ligne d'emojis, correction de sortie,
`TurnState.done`), `shades/eval/memredis_zset.py` (`zincrby`, `zrevrange`,
`zscore` ; `zremrangebyrank` corrigé : une plage qui finit avant le premier
membre ne retire rien, comme Redis), `gateway/__init__.py`, `gateway/config.py`,
`gateway/llm/catalog.py`, `gateway/llm/catalog.json`, `db/base.py`,
`modules/shades.py`, `modules/configs/shades_triggers_config.py` (bouton),
`utils/persistent_views.py`, `locales/{fr,en-US,es-ES,pt-BR,de}.json`,
`CLAUDE.md`, `docs/features/shades/PLAN.md` (§10.1, §10.2, §11, §19 q35),
`docs/features/shades/README.md`, `docs/infra/API_GATEWAY.md`,
`docs/infra/RAILWAY.md`, `docs/infra/DATABASE.md`,
`docs/integration/SHADES_INTEGRATION.md`, `docs/integration/REDIS_COMMUNICATION.md`,
briefs P2-16 et P2-21 (Précisions).

## Décisions (lecture la plus restrictive, PLAN §19 q35)

- **Hébergement des GIFs** : pas de stockage objet ; liste d'hébergeurs
  stables (`SHADES_GIF_HOSTS`, défaut Tenor / Giphy / Imgur), CDN Discord
  toujours refusé. **À valider par Jules.**
- Banque Moddy **vide** : l'équipe la remplit (`bank = 'moddy'`,
  `state = 'approved'`). Sans elle, seuls les GIFs ajoutés par le serveur
  servent.
- Fréquence des GIFs = réglage **du serveur** (`gifs.frequency`), pas de la
  fiche ; `rare` = 1 / salon / 3 h et 3 / serveur / jour ; `sometimes` = 1 h,
  10 / jour ; pas de `often`.
- SafeSearch indisponible → GIF `pending` (jamais utilisé) ; téléchargement
  impossible → `rejected` ; seule la 1re image d'un GIF animé est analysée.
- Toujours exclus : religion, politique, racisme, sexisme (JokeAPI),
  « blondes » (Blagues API). `dark` sur réglage, `adult` sur réglage **et**
  salon NSFW (un fil suit son parent).
- Anti-répétition : 30 jours par serveur (clé de la blague d'origine, une
  blague adaptée compte comme l'originale).
- Adaptation : pivots JokeAPI anglais → Blagues API → JokeAPI allemand ; 3
  essais au plus par demande ; `works: false` mis en cache 90 jours.
- `jokes.random` est READ et refusé en initiative (jamais un tic) ; `gif.send`
  est LOW, non déclaré `initiative` (le Guard le refuse donc en initiative).
- Les adaptateurs de blagues ne démarrent que si `SHADES_ENABLED` est vrai
  (règle « hors Shades, rien ne change » : ni session HTTP ni ligne de log).
- Le comptage d'emojis ne voit que ce que la perception garde (pas les salons
  ignorés / aveugles, pas les membres désinscrits).

## Écarts au plan

- Fréquence des GIFs par serveur et non par la fiche (§10.2 dit « réglage de
  la fiche ») : aucun réglage de fiche n'aurait d'effet vérifiable ; PLAN
  corrigé.
- Pas de stockage objet (décision d'équipe en attente, q35).

## Problèmes connus / à faire par l'équipe

- **`BLAGUES_API_TOKEN` à fournir** (Railway) ; sans lui, le français passe
  par JokeAPI (corpus français modeste) puis l'adaptation.
- **Banque de GIFs Moddy à remplir** et hébergement à valider.
- Qualité réelle des blagues en es / pt / de non mesurée (aucun appel réel
  ici) ; d'autres sources natives seront peut-être nécessaires (§9 du brief).
- Les fenêtres de fréquence des GIFs et la taille de la liste d'emojis (8)
  sont des points de départ à régler sur un serveur de test.
- Icônes : le panneau utilise `MODDY_SQUARE_MIN` comme les autres écrans
  Shades ; **icônes manquantes** (aucune mise à la place) : une icône « GIF »
  (petit cadre avec le mot GIF) et une icône « blague » (bulle avec un
  sourire), versions blanche + `_dark`, pour les titres de section si
  l'équipe en veut.

## §7 — critères de « terminé »

- [x] « Raconte une blague » donne une vraie blague dans la langue de la
  conversation, jamais deux fois la même sur le serveur à court terme —
  `jokes.random` (langue du tour, `TurnState.locale`), ordre natif puis
  adaptation, anti-répétition 30 jours. Preuves :
  `test_native_joke_first_and_never_twice_on_the_server`,
  `test_adaptation_is_cached_and_dropped_when_it_does_not_work`,
  `test_jokes_random_action_and_never_as_initiative`. Sur de vraies API :
  à vérifier par l'équipe (jeton requis).
- [x] La shade utilise les emojis du serveur avec mesure ; un GIF de temps en
  temps, jamais au mauvais moment — budget du linter
  (`test_linter_counts_server_emojis_in_the_budget`), liste courte bornée
  (`test_shortlist_keeps_only_usable_emojis_favourites_first`), fréquence et
  situations sérieuses (`test_frequency_and_serious_conversations`,
  `test_gif_send_posts_a_link_and_respects_the_turn`).
- [x] Tests verts — `.venv/bin/python -m pytest -q -p no:cacheprovider` :
  `1 failed, 5963 passed, 2 skipped` (l'échec est le préexistant
  `test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`) ;
  `tests/test_persistent_views.py` : 594 passed ; `python -m shades.eval.run --replay` : OK.

## Mesures

- RAM à l'import : **15 832 KiB** (budget 16 384 ; 15 818 avant la session).
- Tests ajoutés : 24 (`tests/shades/test_expression.py`).

## API exposée

- **`shades.expression`** : `settings_of(cfg) -> Settings(emojis:
  EmojiSettings(favorites, excluded: Tuple[int]), gifs: GifSettings(frequency,
  banks), jokes: JokeSettings(allow_dark, allow_adult))` (ne lève jamais) ;
  `validate(config)` → `ExpressionError(key)` (`server_emojis` | `gifs` |
  `jokes`) ; `GIF_FREQUENCIES`, `GIF_BANKS`, `MAX_EMOJI_IDS = 25`.
- **`shades.server_emojis`** : `count_key(guild_id)`, `counts_in(text)`,
  `add_to_pipe(pipe, guild_id, text)`, `async top_ids(redis, guild_id)`,
  `is_usable(emoji)`, `usable_map(guild, excluded)`, `tag_of(emoji)`,
  `pick(usable, favorites, top, k=8)`, `async shortlist(redis, guild,
  emoji_settings)`, `note_line(emojis)`, `fix_output(text, guild, excluded)`,
  `resolve_name(guild, text, excluded)`, `async note_for(bot, redis, guild,
  policy)`, `async fixed(bot, guild, text)` ; `MAX_TRACKED = 50`,
  `SHORTLIST = 8`, `PER_MESSAGE_CAP = 3`, `COUNT_TTL_S` (30 j).
- **`shades.gifs`** : `TAGS`, `check_url(url)` / `GifError(code)`
  (`gif_url`, `gif_host`), `allowed_hosts()`, `normalize_tag`, `parse_tags`,
  `verdict_of(likelihoods)`, `usable_rows(rows, *, guild_id, tag, banks)`,
  `pick(rows, recent)`, `async recent(redis, guild_id)`, `async blocked(redis,
  *, frequency, guild_id, channel_id)` (`gif_off` | `gif_serious` |
  `gif_too_soon` | `gif_redis`), `async record_sent(...)`, `SendParams`,
  `FREQUENCY_LIMITS`, `RECENT_KEEP = 10`, `MAX_GUILD_GIFS = 100`.
- **`services.shades_gifs`** : `send(ctx, params)`, `moderate(bot, guild_id,
  url) -> (state, likelihoods)`, `add_guild_gif(bot, guild_id, *, url, tags,
  description, added_by) -> AddResult(status, gif_id)` (statuts `approved`,
  `rejected`, `pending`, `gif_url`, `gif_host`, `gif_tags`, `gif_db`,
  `gif_full`, `gif_duplicate`), `remove_guild_gif`, `list_guild`.
- **`services.jokes_service`** : `JokeSource` (`name`, `languages`,
  `payload`, `parse`, `fetch`), `SOURCES`, `PIVOTS`, `Joke(source, id, lang,
  category, text, adapted_from)` + `.key`, `native_order(lang)`,
  `adaptation_order(lang)`, `allowed_categories(settings, *, nsfw)`,
  `async random_joke(bot, *, guild_id, language, nsfw, settings,
  category=None)` (lève `JokeError("joke_category")`), `approved`, `adapt`,
  `parse_adaptation`, `random_action(ctx, params)`, `RandomParams`,
  `CATEGORIES`, `ADAPT_INSTRUCTIONS`.
- **Gateway** : `bot.gateway.jokes.random(provider, payload, *, quota,
  call_type="shades_jokes")`, `.available(provider)` ; adaptateurs
  `blagues` / `jokeapi` (opération `random`) ; règles `("blagues", "random")`,
  `("jokeapi", "random")` ; rôle `joke_adapt`.
- **Actions** : `gif.send` (LOW, `send_messages` + `embed_links`, salon,
  shade) ; `jokes.random` (READ, shade). Raisons : `gif_off`, `gif_serious`,
  `gif_too_soon`, `gif_redis`, `gif_none`, `joke_category`,
  `joke_unavailable`. `shades.react` accepte `:nom:`.
- **`TurnState.done`** est maintenant rempli (`action_id → done`) pour chaque
  action réussie du tour (`_Tooling._on_result`).
- **Table `shade_gifs`** (colonnes : `docs/infra/DATABASE.md`) ;
  `bot.db.gifs` : `add_guild`, `set_state`, `list_guild`, `count_guild`,
  `delete_guild`, `candidates(guild_id, tag, banks)`.
- **Redis** : `shades:emo:{guild}`, `shades:gif:recent:{guild}`,
  `shades:gif:cd:{channel}`, `shades:gif:day:{guild}:{day}`,
  `shades:jokes:pool:{source}:{lang}:{cats}`, `shades:jokes:told:{guild}`,
  `shades:jokes:ok:{lang}:{key}`, `shades:jokes:adapt:{lang}:{key}`.
- **Variables** : `BLAGUES_API_TOKEN`, `BLAGUES_PER_MINUTE` (20),
  `BLAGUES_PER_DAY` (2000), `JOKEAPI_ENABLED` (true), `JOKEAPI_PER_MINUTE`
  (60), `SHADES_GIF_HOSTS`.
- **Custom ids** : `moddy:shades:exprcfg:{favorites,excluded,frequency,add,
  remove,dark,adult,back}`, `moddy:shades:trigcfg:expression` (bouton du
  panneau des déclencheurs, préfixe de ce panneau).

Pièges :
- Rien de neuf n'est importé au démarrage : tout passe par des imports dans
  les fonctions (budget RAM). Ne pas importer `shades.gifs` /
  `services.jokes_service` en tête de `native_actions.py`.
- Les clés `shades:jokes:ok:*` et `adapt:*` sont globales : une blague jugée
  une fois l'est pour tout Moddy ; les vider pour revérifier.
- Le dashboard ne doit jamais insérer un GIF de serveur `approved` sans
  SafeSearch.
