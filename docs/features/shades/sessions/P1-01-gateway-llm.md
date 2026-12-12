# P1-01 — Couche LLM du gateway

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13).
>
> Modèle : **Opus** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Garder la conception et le code central ; confier les
> tâches mécaniques à des sous-agents **Sonnet**, chacun avec une consigne
> complète (§3 a : fichiers exacts, contrat, étapes, vérification).

## 1. Objectif

Le gateway sait appeler un modèle de langage **de façon neutre** :
`bot.gateway.llm.complete(LLMRequest(role="turn", ...))` renvoie un
`LLMResponse` (texte, appels d'outils décodés, jetons, coût), quel que soit le
fournisseur, avec les quotas, le disjoncteur, les nouvelles tentatives et la
journalisation existants. Les paliers d'usage par serveur (§5.4) sont calculés.

## 2. Prérequis

Aucun. C'est la première session.

## 3. À lire

- **Plan** : §5.2 (boucle d'agent : rôles, préfixe stable), **§5.3** (couche
  LLM neutre, en entier), **§5.4** (paliers d'usage, sans la sous-partie
  « Quotas fixés par le serveur » qui est en P2-17), §14.1 (RAM : pas de SDK),
  §14.2 (appels d'API), §14 bis (scalabilité, propreté), §8.3 point 1
  (opération `moderate`).
- **Guides** : `docs/infra/API_GATEWAY.md` (en entier), `docs/infra/RAILWAY.md`
  (variables d'environnement, mémoire), `docs/integration/REDIS_COMMUNICATION.md`
  (conventions de clés), `docs/guides/ERROR_HANDLING.md`.
- **Code existant** :
  - `gateway/__init__.py` (classe `Gateway`, `start()`, `*_available()`),
  - `gateway/spec.py` (`CallSpec`, `QuotaTarget`, `QuotaScope`),
  - `gateway/executor.py` (`GatewayExecutor.execute`, le seul chemin
    d'exécution),
  - `gateway/adapters/base.py` (`BaseAdapter`, `AdapterResult`),
    `gateway/adapters/openai.py` (exemple complet : chat, embed, vision),
  - `gateway/errors.py`, `gateway/quota.py`, `gateway/ratelimit.py`,
    `gateway/resilience.py`, `gateway/logger.py`, `gateway/config.py`,
  - `gateway/clients/ai.py` (`AIClient` : ce qui existe, ce qui manque —
    pas de messages multiples, pas d'outils),
  - `tests/gateway/` (style des tests existants).

## 4. Périmètre

**Inclus**
- Types neutres, catalogue des rôles et paliers, calcul du palier d'un serveur.
- **Un** premier adaptateur : format « compatible OpenAI » (Chat
  Completions), qui sert pour OpenAI (clé déjà présente dans l'environnement)
  et pour tout fournisseur compatible via une URL de base.
- L'opération `moderate` (modèle de modération) exposée par la couche LLM.
- Le client `bot.gateway.llm` (complete, moderate) et son câblage dans
  `Gateway.start()`.
- Coût calculé par appel et budget quotidien par serveur dans Redis.
- Tests de contrat de l'adaptateur.

**Exclus** (autres sessions)
- Adaptateurs Anthropic, Mistral, etc. : à ajouter plus tard, quand le
  fournisseur sera choisi (§19). L'architecture doit les permettre sans
  toucher à Shades.
- Clés API des serveurs (`gateway/llm/keys.py`) → P2-18.
- Garde-fous externes (`gateway/guard/`) → P2-16.
- Quotas par membre / rôle fixés par le serveur → P2-17.
- Spans de télémétrie → P1-09 (mais prévoir un point d'accroche, voir §5.6).
- **Ne pas migrer** les fonctionnalités IA existantes (outils texte, automod…)
  : elles gardent `AIClient`. Aucun changement de comportement pour elles.

## 5. Travail détaillé

### 5.1 `gateway/llm/types.py` (pur, sans réseau)
Dataclasses ou modèles Pydantic 2 (`pydantic==2.9.2` est déjà dans
`requirements.txt`) :
- `LLMMessage(role: Literal["system","user","assistant","tool"], content: str, name: str | None, tool_call_id: str | None, tool_calls: list[ToolCall] | None)`.
- `ToolSpec(name: str, description: str, parameters: dict)` — `parameters`
  est un JSON Schema (il sera généré par Pydantic depuis les actions, P1-08).
- `ToolCall(id: str, name: str, arguments: dict)` — arguments **déjà
  décodés** ; un JSON invalide renvoyé par le modèle devient une erreur typée
  ou un `ToolCall` marqué invalide, jamais une exception non gérée.
- `LLMRequest(role: str, messages: list[LLMMessage], tools: list[ToolSpec] = [], response_format: Literal["text","json"] = "text", json_schema: dict | None, temperature: float | None, max_output_tokens: int | None, cache_hint: str | None, guild_id: int | None, user_id: int | None, correlation_id: str | None, feature: str | None, tier_override: int | None)`.
  `role` est un **rôle** (`gate`, `turn`, `summary`, `moderation`, `judge`,
  `embed`…), **jamais un nom de modèle**.
- `Usage(input_tokens, output_tokens, cached_input_tokens)`.
- `LLMResponse(text: str, tool_calls: list[ToolCall], usage: Usage, finish_reason: Literal["stop","length","tool_calls","content_filter","error"], provider: str, model: str, cost_micros: int, latency_ms: int, tier: int, catalog_version: str)`.
- Coût en **micro-dollars entiers** (pas de flottants pour l'argent).

### 5.2 `gateway/llm/catalog.py` + `gateway/llm/catalog.json`
- Le catalogue associe `(rôle, palier)` → entrée :
  `{provider, model, price_in_per_mtok, price_out_per_mtok, price_cached_in_per_mtok, context_window, supports: {tools, json, vision}, max_output_tokens, fallback: {provider, model} | null}`.
- Source : `gateway/llm/catalog.json` versionné dans le dépôt (version =
  empreinte du fichier), **surcharge possible sans redéploiement** via une
  clé Redis (`gateway:llm:catalog`, JSON validé ; invalide → ignorée avec un
  log, on garde le fichier). Documenter la clé.
- Validation stricte au chargement (rôle inconnu, palier manquant, prix
  négatif → erreur au démarrage en test, log + valeur du fichier en prod).
- Les **prix et noms de modèles réels ne sont pas vérifiés dans ce plan** :
  mettre des valeurs plausibles, marquées `"unverified": true`, et le dire
  dans le compte rendu. Ne rien inventer comme « vérifié ».
- `resolve(role, tier) -> CatalogEntry`, `estimate_cost(entry, usage) -> int`.
- Règle §5.4 : les rôles `moderation`, `judge` (et plus tard les rôles de
  sécurité) ont le **même modèle à tous les paliers** : le catalogue refuse
  une config qui les dégrade (test).

### 5.3 `gateway/llm/tiers.py`
- Pur : `compute_tier(spent_micros, budget_micros, previous_tier, global_pressure) -> int`
  avec les seuils de §5.4 (60 / 85 / 100 % / plafond dur) et une
  **hystérésis** (ex. on remonte d'un palier seulement 5 points sous le seuil).
- Budget quotidien par serveur en Redis : `shades:budget:<guild_id>:<YYYYMMDD>`
  (`INCRBY` en micro-dollars, expiration 48 h). Remise à zéro quotidienne
  comme les quotas actuels du gateway (même fuseau / même logique : lire
  `gateway/quota.py`).
- Budget par défaut : constante de configuration (gratuit) + budget premium
  (lire `docs/guides/PREMIUM.md`, `utils/subscription.py::is_guild_premium`).
  Les valeurs d'offre sont à définir (§14.4, §19) : variables d'environnement
  avec des valeurs prudentes, documentées dans `RAILWAY.md`.
- Pression globale : un compteur global de dépense du jour ; au-dessus d'un
  seuil, `global_pressure = 1` fait descendre tout le monde d'un palier
  (premium en dernier).
- **Redis indisponible** (`bot.redis is None` ou erreur) : palier prudent
  (3, « Sobre ») plutôt que plein, log en warning, jamais d'exception
  (règle 13).

### 5.4 Adaptateur compatible OpenAI
- Lire `gateway/executor.py` et `gateway/adapters/openai.py` pour choisir
  **la façon la plus propre** de brancher l'opération : soit une nouvelle
  opération `llm.complete` dans l'adaptateur `openai` existant, soit un nouvel
  adaptateur `gateway/adapters/openai_compat.py` enregistré sous son propre
  nom de fournisseur. Critères : ne casser aucun appel existant, réutiliser
  les limites de débit fournisseur (`ratelimit.py`) du compte OpenAI quand
  c'est OpenAI, permettre une URL de base différente pour un autre
  fournisseur compatible. Justifier le choix dans le compte rendu.
- Traduction `LLMRequest` → corps HTTP : messages, `tools` (format
  `function`), `tool_choice`, `response_format` JSON, `max_tokens` /
  `max_completion_tokens` selon le modèle, température.
- Traduction réponse → `LLMResponse` : texte, `tool_calls` décodés,
  `usage` (y compris les jetons servis par le cache de prompt quand l'API les
  donne), `finish_reason` normalisé.
- **Erreurs ramenées aux erreurs typées** de `gateway/errors.py` (429 → débit,
  5xx / délai → transitoire réessayable, 400 → requête invalide non
  réessayable, filtre de contenu → `finish_reason="content_filter"`), pour
  que le disjoncteur et les nouvelles tentatives marchent comme ailleurs.
- Session HTTP partagée `aiohttp`, **pas de SDK** de fournisseur.
- Délai maximal par appel, configurable par rôle (la porte doit répondre
  vite, un tour peut être plus long).
- **Repli** : si le fournisseur du rôle est en panne (disjoncteur ouvert), et
  que le catalogue donne un `fallback`, l'appel part sur le repli ; sinon
  erreur typée.

### 5.5 Opération `moderate`
- `bot.gateway.llm.moderate(text, *, guild_id, correlation_id) -> ModerationVerdict(flagged: bool, categories: dict[str, float], provider, model)`.
- Premier fournisseur : le modèle de modération d'OpenAI (`omni-moderation`).
  Sa **gratuité et ses limites ne sont pas vérifiées** (§8.3) : quota
  configuré prudemment, le noter dans le compte rendu.
- Jamais dégradé par les paliers.

### 5.6 Client `gateway/clients/llm.py` et câblage
- `LLMClient` exposé en `bot.gateway.llm`, construit dans `Gateway.start()`
  comme les autres clients ; `Gateway.llm_available()` sur le modèle des
  autres `*_available()`.
- `complete(req)` : résout le palier (sauf `tier_override`), résout le modèle
  par le catalogue, construit le `CallSpec` (provider, operation, model,
  payload, `quota=QuotaTarget.guild(guild_id, "llm_<role>")` ou global,
  `correlation_id`, `metadata={"role","feature","tier","catalog_version"}`),
  exécute via `GatewayExecutor`, calcule le coût, l'ajoute au budget du
  serveur et au compteur global, renvoie `LLMResponse`.
- **Journalisation** (`gateway/logger.py`) : vérifier ce qui est déjà
  enregistré et ajouter si absent : rôle, palier, jetons (dont cache), coût,
  durée, serveur, `correlation_id`. **Jamais le contenu des messages** dans
  le webhook staff ; jamais de clé API.
- **Point d'accroche télémétrie** : un rappel optionnel
  (`on_llm_call: Callable[[LLMCallRecord], None] | None`) appelé après chaque
  appel, sans dépendance vers `shades/`. P1-09 s'en servira pour les spans.
  Une exception dans ce rappel est attrapée et journalisée.

## 6. Tests (`tests/gateway/llm/`)

- `test_types.py` : sérialisation, décodage des arguments d'outils, JSON
  invalide géré.
- `test_catalog.py` : chargement, validation, surcharge Redis valide /
  invalide, refus de dégrader `moderation` / `judge`, `estimate_cost` exact
  en micro-dollars.
- `test_tiers.py` : seuils, hystérésis (pas d'oscillation), pression globale,
  premium en dernier, Redis absent → palier 3.
- `test_openai_compat_contract.py` : **réponses enregistrées** (fichiers JSON
  dans `tests/gateway/llm/fixtures/`) : texte simple, appel d'outil unique,
  appels multiples, sortie JSON, `length`, filtre de contenu, 429, 500,
  délai, corps invalide. Aucun appel réseau réel. Ce jeu servira à tout futur
  adaptateur (rendre les fixtures neutres et réutilisables).
- `test_llm_client.py` : palier appliqué, repli quand le disjoncteur est
  ouvert, budget incrémenté, rappel télémétrie appelé et isolé des erreurs.
- La suite existante `tests/gateway/` passe sans modification.

## 7. Critères de « terminé »

- [x] `bot.gateway.llm.complete()` et `.moderate()` fonctionnent avec le
      premier adaptateur, testés sans réseau.
- [x] Aucun SDK de fournisseur ajouté ; aucune dépendance lourde.
- [x] Les fonctionnalités IA existantes ne changent pas (tests verts).
- [x] Coût en micro-dollars, budget par serveur, paliers avec hystérésis.
- [x] Toute panne (Redis, fournisseur) se traduit par une erreur typée ou un
      palier prudent, jamais par un crash.
- [ ] `python3 -m pytest -q` vert — **sauf 1 échec préexistant hors Shades**
      (`tests/test_translate_button.py::TestDefaultEnabled`, aussi sur `main`,
      voir le compte rendu). Toute la suite Shades / gateway passe.

## 8. Documentation à mettre à jour

- `docs/infra/API_GATEWAY.md` : nouvelle section « Couche LLM neutre »
  (types, catalogue, paliers, client, opération `moderate`, clé Redis de
  surcharge, comment ajouter un fournisseur).
- `docs/infra/RAILWAY.md` : nouvelles variables d'environnement (budgets,
  URL de base, délais).
- `docs/integration/REDIS_COMMUNICATION.md` : clés `gateway:llm:catalog`,
  `shades:budget:*`.
- `CLAUDE.md` : arborescence (`gateway/llm/`, `gateway/clients/llm.py`,
  nouvel adaptateur, `tests/gateway/llm/`).
- `PLAN.md` §5.3 / §5.4 si un choix diffère du plan.
- Compte rendu `docs/sessions/YYYY-MM-DD_shades-P1-01-gateway-llm.md` et
  tableau d'avancement du README.

## 9. Passation

Indiquer à P1-02 / P1-05 : la signature exacte de `complete()`, les rôles
présents dans le catalogue (`gate`, `turn`, `summary`, `moderation` au
minimum), comment fixer un `correlation_id`, et comment obtenir le palier
courant d'un serveur (pour l'afficher en `/config` et `/dev shades inspect`).
