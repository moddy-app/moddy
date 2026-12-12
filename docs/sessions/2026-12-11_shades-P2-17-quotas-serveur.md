# 2026-12-11 — Shades P2-17 : quotas par membre et par rôle

Branche `shades`. Brief : `docs/features/shades/sessions/P2-17-quotas-serveur.md`
(Précisions de P2-16 lues et suivies : garde-fous sans cible de quota, signal « coût » du
veilleur branché). Modèle utilisé : **Opus 5.5 (session de nuit, sous-agent)**, sans
sous-agent.

## Ce qui a été fait

- **`shades/quotas.py`** (nouveau, importé au premier usage) :
  - réglage `member_quotas` : `parse()` (validation, `QuotaError(code)`), `from_config()`
    (jamais d'erreur, petit cache des réglages analysés), `to_storage()` ; clé ajoutée
    `timezone` (IANA, `UTC` par défaut) ;
  - règle de combinaison **pure** `combine(settings, role_ids, *, exempt)` → `Limits` ;
    exemptés `is_exempt()` (propriétaire ; rôles choisis ; sinon les commanders :
    Gérer le serveur / admin, et un rôle `commanders.roles` en mode `roles`) ;
  - périodes `period_id()` / `seconds_left()` dans le fuseau du réglage ;
  - réservation atomique `RESERVE_LUA` / `RELEASE_LUA`, `reserve()` / `release()`,
    repli mémoire borné (4096 compteurs) si Redis échoue ;
  - `reserve_turn()` → `TurnQuota`, `settle()` (rend l'échange si l'issue n'est pas
    `reply` / `private`), `notice_due()` (une phrase par membre et période),
    `is_exception()` (détresse ; mots-clés des actions de confidentialité / signalement),
    `usage()` (usage de la période), `remaining()` + `left_action()`.
- **Tour** (`services/shades_service.py`) : `_reserve_quota()` après la porte, avant
  `_full_turn(..., quota=)`, `settle` dans un `finally` ; dans `_full_turn`, après la
  modération de la demande : limite atteinte → phrase en voix une fois
  (`shades.voice.quota_day|quota_hour`) puis silence, issues `quota_notice` / `quota`,
  signal veilleur `cost` ; exception → tour normal, `decision["quota"]["exception"]`.
  Ne s'applique que si `cached_settings()` renvoie la config Shades (aucun changement
  ailleurs, aucun import hors serveurs Shades). Initiatives, répliques, réveils : pas de
  quota (ils n'appellent pas `_turn`).
- **Action `quota.left`** (READ, shade) dans `shades/native_actions.py`.
- **Validation** dans `modules/shades.py::validate_config` (clé présente seulement) +
  rôles existants.
- **Écran `/config`** `modules/configs/shades_quotas_config.py` (`ShadesQuotasView`,
  persistant `moddy:shades:quotacfg:*`) : règles affichées, valeurs + usage de la
  période (total, chaque quota partagé), période, rôles exemptés, Modals « limite par
  défaut et fuseau » et « règle d'un rôle » (rôle, type, nombre ; vide = retirer).
  Ouvert depuis l'écran Initiatives (bouton « Quotas des membres ») : le hub Shades est
  à 40 composants (limite Discord, `test_shell_constructs[ShadesConfigView]` cassait).
- **Veilleur** : `watch.THRESHOLDS["cost"] = (3600, 20, None)`.
- i18n 5 locales : `modules.shades.config.quotas.*`, `modules.shades.errors.invalid_member_quotas`,
  `shades.voice.quota_day|quota_hour`, `actions.quota.left.description`,
  `actions.reasons.quota_unavailable`.

## Fichiers

- Nouveaux : `shades/quotas.py`, `modules/configs/shades_quotas_config.py`,
  `tests/shades/test_quotas.py`, ce compte rendu.
- Modifiés : `services/shades_service.py`, `shades/native_actions.py`, `shades/watch.py`,
  `modules/shades.py`, `modules/configs/shades_initiative_config.py`,
  `utils/persistent_views.py`, `locales/{fr,en-US,es-ES,pt-BR,de}.json`, `CLAUDE.md`,
  `docs/features/shades/PLAN.md` (§5.4 « Ce qui est construit », §19 question 38),
  `docs/features/shades/README.md`, `docs/integration/SHADES_INTEGRATION.md`,
  `docs/integration/REDIS_COMMUNICATION.md`, `docs/guides/ACTIONS.md`, briefs P2-18 et
  P2-19 (Précisions).

## API exposée

- `shades.quotas` :
  - `PERIODS = ("day", "hour")`, `DEFAULTS`, `MAX_LIMIT = 100_000`, `MAX_ROLES = 25`,
    `MEMORY_SIZE = 4096`, `TTL_MARGIN_S = 60`, `COUNTED = ("reply", "private")`,
    `EXCEPTION_ACTIONS`.
  - `Settings(period, default_per_member, per_member_by_role, role_caps, role_pools,
    exempt_roles, timezone)` (ids `int`), `Limits(exempt, individual, pools, capped)` +
    `.unlimited`, `QuotaError(code)` (`invalid_member_quotas` | `invalid_timezone`).
  - `parse(raw) -> Settings`, `from_config(cfg | dict) -> Settings`, `to_storage(s)`.
  - `combine(settings, role_ids, *, exempt=False) -> Limits`,
    `is_exempt(settings, member, guild, commanders=None) -> bool`,
    `limits_for(settings, member, guild, commanders=None)`, `commanders_of(cfg)`.
  - `period_id(period, tz="UTC", now=None)` (`YYYYMMDD` / `YYYYMMDDHH`),
    `seconds_left(period, tz="UTC", now=None)`.
  - `member_key / pool_key / total_key / notice_key`.
  - `RESERVE_LUA` (KEYS compteurs ; ARGV `amount`, `ttl` (0 = garder), une limite par
    clé, -1 = sans limite ; renvoie 1 ou `-i`), `RELEASE_LUA` ; `apply_reserve(values,
    keys, limits, amount=1)`, `apply_release(values, keys, amount=1)` (miroirs Python) ;
    `await reserve(redis, keys, limits, *, ttl, amount=1) -> (code, in_memory)`,
    `await release(redis, keys, *, amount=1, in_memory=False)`.
  - `TurnQuota(guild_id, user_id, period, period_id, limits, allowed, reserved, in_memory,
    full, keys, ttl)` + `.record()` (`{"allowed", "exempt"?, "full"?, "memory"?}`, plus
    `"exception"` ajouté par le service) ; `full` ∈ `member` | `cap` | `pool:<role_id>`.
  - `await reserve_turn(redis, settings, guild, member, user_id, *, commanders=None,
    now=None) -> TurnQuota`, `await settle(redis, quota, outcome)`,
    `await notice_due(redis, quota) -> bool`, `voice_key(quota)`,
    `is_exception(text, *, distress=False)`,
    `await usage(redis, guild_id, settings, *, now=None) -> {"total", "pools": {role: n}} | None`,
    `await remaining(redis, settings, guild, member, user_id, *, commanders=None, now=None)`,
    `await left_action(ctx, params)`.
- `services.shades_service` : `_reserve_quota(bot, redis, perceived) -> TurnQuota | None`,
  `_full_turn(..., quota=None)` ; issues de tour `quota_notice`, `quota` ;
  `decision["quota"]`.
- Action `quota.left` (READ, `NoParams`, surface `shade`) ; refus `quota_unavailable`.
- Config `member_quotas` (défauts) : `{period: "day", default_per_member: 30,
  per_member_by_role: {}, role_caps: {}, role_pools: {}, exempt_roles: [], timezone: "UTC"}` ;
  clé absente = ces défauts.
- Redis : `shades:q:{guild}:m:{user}:{période}`, `shades:q:{guild}:r:{role}:{période}`,
  `shades:q:{guild}:t:{période}`, `shades:q:{guild}:n:{user}:{période}` (TTL jusqu'à la
  remise à zéro + 60 s).
- Vue : `modules.configs.shades_quotas_config.ShadesQuotasView` (`CID` :
  `period`, `exempt`, `default`, `role`, `back`), Modals `QuotaDefaultModal`,
  `QuotaRoleModal` ; éditions pures `apply_period`, `apply_exempt`, `apply_default`,
  `apply_role_rule`, `parse_count`, `current_text`.
- Pièges : `ShadesConfig` ne déclare pas `member_quotas` (lire par `from_config`) ; le hub
  Shades est plein (40 composants) ; `reserve()` retombe en mémoire si Redis échoue —
  ne pas l'utiliser tel quel pour de l'argent (P2-19).

## Critères de « terminé » (§7)

- [x] Un serveur règle « 30 / jour par membre, @VIP 100, @Spammeur IA 0, @Membres 500
      partagés » et c'est respecté exactement — `tests/shades/test_quotas.py::test_the_exact_scenario_of_the_brief`
      (30 pour un membre, 100 pour un VIP, 0 pour un Spammeur VIP, le quota partagé
      s'arrête à 500 pile, usage = 500) ; dans un vrai tour :
      `test_turn_limit_reached_says_it_once_then_silence`.
- [x] Tests verts — `.venv/bin/python -m pytest -q -p no:cacheprovider` : **6090 passed,
      2 skipped, 1 failed** (l'échec préexistant autorisé `test_translate_button.py::
      TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`) ;
      48 nouveaux tests dans `tests/shades/test_quotas.py` ;
      `tests/test_persistent_views.py` : 609 passed.

Tests du §6 : règle de combinaison (8 tests purs), atomicité
(`test_concurrent_turns_never_pass_a_shared_pool` : 60 tours simultanés, quota 10, pic
10), remise à zéro et fuseau (`test_day_resets_at_server_midnight`, `test_hour_period`,
`test_counters_expire_at_reset`), message unique (`test_notice_is_sent_once_per_period`,
tour réel), exceptions (`test_exceptions`, `test_turn_distress_and_privacy_pass_a_reached_limit`),
exemptés (`test_exempt_owner_commanders_and_roles`, `test_turn_exempt_and_unconfigured_servers`),
panneau (`test_panel_edits`, `test_panel_builds_in_every_locale`), Redis en panne
(`test_redis_down_falls_back_to_a_bounded_memory_rule`).

## Résultats

- RAM : **import_kib 15890** (15884 avant, plafond 16384) : seule la déclaration de
  `quota.left` et une ligne de seuil sont au chargement ; `shades/quotas.py` et l'écran
  sont importés à l'usage.

## Décisions (au plus restrictif, PLAN §19 question 38)

- Fuseau : nouvelle clé `member_quotas.timezone` (Moddy n'a pas de fuseau de serveur).
- Clé absente : 30 échanges / jour par membre (valeur du §12) sur les serveurs Shades.
- Un échange = issue `reply` ou `private` ; refus, silence, erreur rendent la réservation.
- Limite atteinte : la modération de la demande tourne quand même (détecter une
  détresse, CR-06), pas le tour complet ; exceptions détectées aussi par les mots-clés
  des actions `privacy.*`, `shades.report_to_team`, `shades.tell_staff` (large exprès).
  Une exception n'est pas comptée.
- Redis en panne : même règle en mémoire du processus (quotas partagés locaux au
  processus), jamais d'exception, jamais illimité.
- Une limite de rôle plus basse que le défaut l'emporte sur le défaut (exemple du plan
  « @Nouveau : 5 / jour »).
- Signal veilleur `cost` : 20 membres atteignant leur limite en 1 h → avertissement
  (jamais de disjoncteur).

## Écarts au plan

- Écran ouvert depuis Initiatives, pas depuis le hub (limite de 40 composants).
- Pas d'écran dashboard (hors bot) : contrat écrit dans `SHADES_INTEGRATION.md`.

## Icônes

- Aucune nouvelle icône ; les deux boutons de Modal n'ont pas d'icône (aucune ne
  convient : il manquerait une icône « jauge / quota », blanche + `_dark`).

## Problèmes connus / suites

- Le libellé du bouton du hub reste « Initiatives et salon staff » alors que l'écran mène
  aussi aux quotas : à revoir quand le hub sera réorganisé.
- Un membre à sa limite déclenche encore la modération de chaque demande qui passe la
  porte (appel non dégradé, peu coûteux) : surveiller avec le signal `cost`.
