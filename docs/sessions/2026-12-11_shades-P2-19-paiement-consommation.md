# 2026-12-11 — Shades P2-19 : paiement à la consommation (partie bot, interrupteur coupé)

Branche `shades`. Brief : `docs/features/shades/sessions/P2-19-paiement-consommation.md`
(Précisions de P2-09, P2-17 et P2-18 lues et suivies : pas le repli mémoire de
`quotas.reserve()` pour l'argent, Lua appelé directement et refus si Redis échoue ;
branchement dans `_turn` après les quotas ; rien débité sur la clé du serveur ;
`has_identity_access` inchangé). Modèle utilisé : **Opus 5.5 (session de nuit,
sous-agent)**, sans sous-agent.

**Statut : bloquée (partie bot faite, interrupteur coupé).** Le contrat backend n'existe
pas et les décisions produit de §14.5 « À valider » ne sont pas prises : rien n'est
inventé, le tarif est une variable sans valeur par défaut (`SHADES_CREDITS_RATE`) et
l'interrupteur `SHADES_CREDITS_ENABLED` est coupé par défaut. Aucun code de paiement
(Stripe) côté bot.

## Ce qui a été fait

- **`shades/credits.py`** (nouveau, importé au premier usage seulement) : interrupteur +
  tarif (`enabled()`, `rate()`, `to_credits()` arrondi au-dessus), niveau de qualité →
  palier (`economy` 3, `balanced` 2, `maximum` 1), compteur du tour `Meter`, scripts Lua
  `RESERVE_LUA` (solde − réservé, plafond jour, plafond mois, tout ou rien) / `SETTLE_LUA`
  (rend la réservation, débite le coût réel, jamais sous 0) et leurs miroirs Python,
  `reserve_turn()` / `settle()` (écriture du journal, 2 essais, sinon gel 10 min),
  `paid_tier()` (indice pour la porte), alertes 50 / 80 / 100 % jour et mois + solde bas
  (une fois par seuil et période, `SET NX`, DM au payeur via `bot.notifications`),
  `rebuild()` / `verify()` / `verify_all()` (cache Redis = journal), `handle_event()`
  (recharge / compte modifié publiés par le backend), `overview()` pour `/config`.
- **Gateway** (`gateway/clients/llm.py`) : variable de contexte `CREDIT_METER`. Pendant un
  tour payé, un rôle facturable du serveur passe au palier du niveau de qualité et son coût
  va sur le compteur, pas sur le budget gratuit ni global (la limite dure de Moddy
  s'applique toujours). Rien de réglé = comportement inchangé.
- **Tour** (`services/shades_service.py::_turn`) : si l'interrupteur est mis et le palier
  gratuit est dégradé, `paid_tier()` relève le palier vu par la porte ; après les quotas,
  `reserve_turn()` ; refus → palier gratuit (et à palier 5 : `gate_pause`, comme avant) ;
  accepté → `decision["credits"] = {paid, tier, reserved, charged}`, compteur posé, réglé
  dans le `finally`. Le compteur est fermé au règlement (les tâches de fond lancées pendant
  le tour héritent du contexte : leurs appels sont gratuits).
- **Tables** (`db/base.py`) `guild_credit_accounts`, `shade_usage_ledger` (déclencheur
  ajout seul), dépôt `db/repositories/shade_credits.py` (`bot.db.credits`, paresseux).
- **Recharges** : `bot.py::_handle_subscription_event` route `shades_credits_topup` /
  `shades_credits_account` (canal `moddy:subscription:updates`) vers `credits.handle_event`
  seulement si l'interrupteur est mis.
- **Vérification horaire** : dans `cogs/shades.py::retention_loop`, gardée, seulement avec
  l'interrupteur.
- **Écran `/config`** `modules/configs/shades_credits_config.py` (`ShadesCreditsView`,
  persistant `moddy:shades:creditcfg:back`), lecture seule : solde, qualité, plafonds jour /
  mois avec la dépense, payeur, coût moyen par échange (30 j), 7 derniers jours, par usage
  (30 j). Ouvert par le bouton « Crédits » de l'écran Quotas, affiché seulement avec
  l'interrupteur (`moddy:shades:quotacfg:credits`).
- i18n 5 locales : `modules.shades.config.quotas.credits_button`,
  `modules.shades.config.credits.*`, `shades.credits.alert.*`.
- **Contrat écrit** : `docs/integration/SHADES_CREDITS.md` (non validé par le backend).

## Fichiers

- Nouveaux : `shades/credits.py`, `db/repositories/shade_credits.py`,
  `modules/configs/shades_credits_config.py`, `tests/shades/test_credits.py`,
  `docs/integration/SHADES_CREDITS.md`, ce compte rendu.
- Modifiés : `gateway/clients/llm.py`, `services/shades_service.py`, `db/base.py`, `bot.py`,
  `cogs/shades.py`, `modules/configs/shades_quotas_config.py`, `utils/persistent_views.py`,
  `locales/{fr,en-US,es-ES,pt-BR,de}.json`, `CLAUDE.md`, `docs/features/shades/PLAN.md`
  (§14.5 « Ce qui est construit », §19 question 40), `docs/features/shades/README.md`,
  `docs/infra/DATABASE.md`, `docs/infra/RAILWAY.md`, `docs/integration/SUBSCRIPTION_SCHEMA.md`,
  `docs/integration/REDIS_COMMUNICATION.md`, `docs/integration/SHADES_INTEGRATION.md`.

## API exposée

- `shades.credits` :
  - `ENABLED_ENV = "SHADES_CREDITS_ENABLED"`, `RATE_ENV = "SHADES_CREDITS_RATE"`,
    `QUALITY_TIERS = {"economy": 3, "balanced": 2, "maximum": 1}`, `DEFAULT_QUALITY =
    "balanced"`, `BILLABLE_ROLES = {"turn", "memory_extract", "summary", "joke_adapt"}`,
    `USAGE_OF_ROLE`, `USAGES`, `MAX_PAID_CALLS = 8`, `INPUT_BOUND_TOKENS = 16_000`,
    `CACHE_TTL_S = 3 h`, `RESERVED_TTL_S = 600`, `HOLD_TTL_S = 600`,
    `REBUILD_THROTTLE_S = 60`, `ALERT_THRESHOLDS = (50, 80, 100)`.
  - `enabled() -> bool`, `rate() -> Fraction | None`, `to_credits(provider_micros, rate)`,
    `quality_tier(q)`, `day_id()`, `month_id()`.
  - Clés : `balance_key / reserved_key / account_key / hold_key / spent_day_key(g, day) /
    spent_month_key(g, month) / alert_key(g, scope, period, pct) / low_alert_key /
    rebuild_key` → `shades:credits:{guild}:…`.
  - `RESERVE_LUA` (KEYS balance, reserved, spent_day, spent_month ; ARGV amount, cap_day,
    cap_month (-1 = aucun), ttl réservé ; 1 | -9 pas de cache | -1 solde | -2 jour | -3 mois),
    `SETTLE_LUA` (ARGV réservé, coût, ttl jour, ttl mois ; renvoie le débit) ;
    `apply_reserve(values, keys, amount, cap_day, cap_month)`, `apply_settle(values, keys,
    amount, cost)`.
  - `Meter(guild_id, tier, max_calls=8)` : `tier_for(role, guild_id) -> int | None`,
    `charge(role, guild_id, tier, model, usage, cost_micros) -> bool`, `closed`,
    `provider_cost`, `by_role`, `tokens_in/out`, `model`.
  - `Account(guild_id, payer_user_id, quality, daily_cap, monthly_cap, low_balance)`
    (`dumps()` / `loads()`), `Reservation(…)` + `.record()`.
  - `await turn_bound(llm, tier)`, `await paid_tier(redis, guild_id, free_tier)`,
    `await reserve_turn(bot, redis, llm, guild_id, free_tier, *, turn_id=None) ->
    Reservation | None`, `await settle(bot, redis, res) -> int`,
    `await rebuild(bot, redis, guild_id) -> int | None`, `await verify(...)`,
    `await verify_all(bot) -> int`, `await handle_event(bot, data) -> str`
    (`ok` | `disabled` | `invalid` | `unavailable` | `error`), `crossed(spent, cap)`,
    `await check_alerts(bot, redis, guild_id, account, *, reached=None)`,
    `await notify(bot, account, kind, *, pct=0)`, `await overview(bot, guild_id)`.
- `gateway.clients.llm.CREDIT_METER` (ContextVar, défaut None) : lu dans
  `LLMClient._resolve_tier` (après les rôles de sécurité et `tier_override`) et après le
  calcul du coût dans `_complete` (pas sur une clé du serveur, pas avec `tier_override`).
- `bot.db.credits` (`ShadeCreditsRepository`) : `get_account`, `active_guilds`,
  `set_reference_balance`, `append_debit(**)`, `append_topup(…) -> bool`,
  `totals(guild_id, now=None) -> {balance, day, month}`, `per_day`, `per_usage`,
  `average_debit`.
- Tables : `guild_credit_accounts(guild_id PK, payer_user_id, status active|suspended,
  quality economy|balanced|maximum, daily_cap_micros, monthly_cap_micros,
  low_balance_micros, auto_recharge JSONB, balance_micros, verified_at, created_at,
  updated_at)` ; `shade_usage_ledger(id, guild_id, kind topup|debit|refund|adjustment,
  credits_micros signé, provider_cost_micros, turn_id, model, tokens_in, tokens_out,
  usage JSONB, external_id UNIQUE, payer_user_id, created_at)` + déclencheur
  `shade_usage_ledger_no_change`.
- Événements (backend → bot, `moddy:subscription:updates`) : `shades_credits_topup
  {user_id, guild_id, external_id, credits_micros}`, `shades_credits_account {user_id,
  guild_id}`.
- Tour : `decision["credits"] = {"paid": True, "tier", "reserved", "charged"}`.
- Vue : `ShadesCreditsView` (`CID["back"]`), `amount(micros)`, `overview_text(data, locale)`.
- Pièges : sans `SHADES_CREDITS_RATE` valide, `enabled()` est faux même interrupteur mis ;
  le cache expire au bout de 3 h si la vérification horaire s'arrête (fermé) ; la
  réservation (≈ 0,07 $ au palier 1 du catalogue actuel) peut dépasser un petit solde :
  alors pas de tour payé ; ne jamais utiliser `quotas.reserve()` (repli mémoire) pour les
  crédits.

## Critères de « terminé » (§7)

- [x] Partie bot complète et testée, derrière un interrupteur — `tests/shades/test_credits.py`
  (18 tests) : réservations concurrentes (20 tours, place pour 3, aucun dépassement, débit
  plafonné à la réservation) `test_concurrent_reservations_never_exceed_the_balance` ;
  ordre gratuit → crédits `test_free_first_then_credits` ; non facturés
  `test_meter_bills_only_billable_roles_of_its_server` + vrai `LLMClient`
  `test_client_runs_paid_calls_at_the_meter_tier_off_the_free_budget` (juge et modération
  hors compteur) ; plafonds et retour au gratuit + alertes une fois par seuil
  `test_caps_fall_back_to_free_and_alert_once` ; reconstruction depuis le journal
  `test_rebuild_from_the_ledger_and_drift` ; recharge reçue (idempotente)
  `test_topup_event_is_recorded_once_and_rebuilds` ; niveau de qualité → modèles
  `test_quality_levels_map_to_catalogue_models` ; fermé sur panne
  `test_fails_closed` ; vrai tour payé puis solde vide → `notice_pause`
  `test_a_degraded_server_with_credits_gets_a_paid_turn` ; interrupteur coupé = rien
  `test_switch_off_changes_nothing_in_a_turn` ; écran 5 locales.
- [ ] Contrat backend écrit **et validé** — écrit (`docs/integration/SHADES_CREDITS.md`),
  **non validé** : session marquée `bloquée`, décisions manquantes en PLAN §19 question 40.

## Résultats

- Suite complète `.venv/bin/python -m pytest -q -p no:cacheprovider` : **1 failed, 6140
  passed, 2 skipped** (seul échec : `test_translate_button.py::TestDefaultEnabled::
  test_runs_where_nothing_is_stored_and_can_be_paused`, préexistant).
  `tests/test_persistent_views.py` + `tests/gateway` + `test_credits.py` : 881 passed.
- RAM : **import_kib 15908** (15894 avant, plafond 16384) : quelques lignes dans le client
  LLM, le service, la vue Quotas et `db/base.py` ; `shades/credits.py`, le dépôt et l'écran
  ne sont importés qu'à l'usage.

## Décisions (au plus restrictif, PLAN §19 question 40)

- Payer seulement quand le palier gratuit est moins bon que celui du niveau de qualité ;
  la porte, les initiatives, les réveils et les tâches après le tour ne sont jamais payés.
- Réserve du pire cas = 8 appels × (16 000 jetons + sortie maximale de `turn`) ; débit réel
  plafonné à la réservation ; appel en échec non facturé (en faveur du serveur).
- Tour payé hors budget gratuit et global du serveur ; limite dure de Moddy maintenue.
- Écran `/config` en lecture seule : l'argent se règle côté tableau de bord (backend).
- Alertes au payeur seul ; journées / mois UTC.
- Journal écrit après Redis ; s'il échoue, gel 10 min et la vérification rend les crédits.
- Shades personnalisées avec crédits seuls : non (premium, inchangé).

## Écarts au plan

- Pas d'estimation « environ N échanges pour 5 € » : elle dépend du tarif (non fixé).
- Signal veilleur `cost` avec `detail="credits"` non branché (facultatif dans P2-17).
- Écran ouvert depuis Quotas (le hub Shades est plein).

## Icônes

- Aucune nouvelle ; le bouton « Crédits » n'a pas d'icône (il manquerait une icône
  « crédits / pièces », blanche + `_dark`).

## Problèmes connus / suites (à faire par l'équipe / le backend)

- Valider le contrat, faire Stripe (recharges, automatique, reçus, remboursements) et les
  écrans du tableau de bord ; prendre les décisions de la question 40 ; poser
  `SHADES_CREDITS_RATE` puis `SHADES_CREDITS_ENABLED`.
- Aucune session restante ne dépend de P2-19 : pas de section « Précisions » ajoutée.
