# 2026-12-11 — Shades P2-10 : initiatives, heures calmes, salon staff

Branche `shades`. Brief : `docs/features/shades/sessions/P2-10-initiatives-salon-staff.md`.
Modèle utilisé : **Opus 5.5 (session de nuit, sous-agent)** (le brief prévoyait Sonnet).

## Ce qui a été fait

- **Cœur** `shades/initiative.py` (importé seulement sur un serveur qui a
  activé les initiatives) : réglages `initiative` / `staff_channel` /
  `ask_role` (`parse` strict pour l'enregistrement, `from_config` sans erreur
  pour le chemin chaud : invalide = coupé), intensités `off` / `discrete` /
  `normal` / `chatty` (`PROFILES` : seuil, budget quotidien, cooldowns,
  évaluations), heures calmes avec fuseau (passent minuit), entonnoir local
  (`local_refusal`, `content_refusal`), clés Redis (cooldowns, évaluations,
  dernier message d'un membre, budget), rôle `gate_initiative` (pensée cachée
  + note 1–5 + type, JSON), note de code du tour, candidats du balayage.
- **Branchement** `services/shades_initiative.py` : `consider` (message qui
  n'appelle pas la shade), `act_on` (étapes 1 à 5), `sweep` (question sans
  réponse, salon mort). Acte : réaction (`react`), mot au salon staff
  (`dispute`), ou tour complet **sans demandeur** via
  `shades_service._full_turn(..., initiative=)` sous le verrou de tour.
- **Crochets minces** : `services/shades_service.py::on_message` (si
  `initiative.enabled` dans la config en cache, sinon rien n'est importé),
  `_full_turn(initiative=)` (pas de mémoire, pas de réponse privée, pas de
  refus ni de phrase d'erreur, pas de classement d'abus, `kind="initiative"`),
  `_Tooling.build(initiative=)` (acteur sans demandeur, outils `READ` +
  `shades.block_user`), `cogs/shades.py::initiative_loop` (5 min, n'importe
  rien si aucun serveur ne les a activées).
- **Salon staff** `shades/staff_channel.py` : `report` (≤ 400 caractères,
  4 / heure, regroupement par sujet 30 min, rôle à solliciter seulement si
  urgent et 1 fois / 6 h, jamais `@everyone`, confidentialité
  `is_included`), `destination` (demandes d'autorisation), action
  `shades.tell_staff` (LOW, jamais en initiative). `shades/delegation.py::_destination(ctx, kind)`
  envoie les **demandes d'autorisation** au salon staff quand il existe et
  que la confidentialité le permet ; les confirmations restent dans le salon.
- **Gateway** : rôle `gate_initiative` (catalogue + `KNOWN_ROLES`).
- **Config** : `modules/shades.py::validate_config` valide les clés P2-10
  (seulement si présentes) et vérifie salons / rôle ; panneau
  `modules/configs/shades_initiative_config.py` (`/config` → Shades →
  *Initiatives et salon staff* : intensité, salons, relance, heures calmes en
  Modal V2, salon staff, rôle), persistant, enregistré.
- **Statistiques** : `shades.initiatives` (dimension `step`).
- **i18n** : 50 clés × 5 langues.

## Fichiers

Nouveaux : `shades/initiative.py`, `shades/staff_channel.py`,
`services/shades_initiative.py`, `modules/configs/shades_initiative_config.py`,
`tests/shades/test_initiatives.py`, ce compte rendu.

Modifiés : `services/shades_service.py`, `cogs/shades.py`,
`shades/delegation.py`, `shades/native_actions.py`, `modules/shades.py`,
`modules/configs/shades_config.py`, `utils/persistent_views.py`,
`gateway/llm/catalog.py`, `gateway/llm/catalog.json`, `stats/registry.py`,
`locales/{fr,en-US,es-ES,pt-BR,de}.json`, `CLAUDE.md`,
`docs/features/shades/{PLAN,README}.md`, briefs P2-12 / P2-13 / P2-16,
`docs/integration/{SHADES_INTEGRATION,REDIS_COMMUNICATION}.md`,
`docs/infra/{STATS,API_GATEWAY}.md`, `docs/guides/ACTIONS.md`.

## API exposée

- `shades.initiative` :
  - `INTENSITIES`, `KINDS`, `PROFILES: Dict[str, Profile(threshold, daily_budget, channel_cooldown_s, guild_cooldown_s, eval_cooldown_s, daily_evals)]`,
    `threshold(intensity, *, exchange) -> Optional[int]` (None = rien ne passe).
  - `Settings(enabled, intensity, channels, quiet_hours: QuietHours(start, end, tz) | None, revive, staff_channel_id, ask_role_id)`,
    `.active`, `.profile` ; `parse(raw: dict) -> Settings` (lève `SettingsError(code)`),
    `from_config(ShadesConfig | dict) -> Settings` (jamais d'erreur), `to_storage(settings)`.
  - `in_quiet_hours(quiet, now=None) -> bool` ; `channel_allowed(...)`,
    `talks_to_someone(perceived, bot_user_id)`, `local_refusal(settings, perceived, *, bot_user_id, confidential, busy, observed=False, now=None) -> Optional[str]`,
    `content_refusal(checked, text) -> Optional[str]`.
  - Redis (jamais d'erreur, panne = pas d'initiative) : `cooling_down`, `absent_for`,
    `claim_evaluation`, `take_budget(bot, redis, profile, guild_id, channel_id, now=None)`, `budget_used`.
  - `evaluate(llm, ring, current, *, name, allowed, bot_user_id, hints, correlation_id=None) -> Evaluation(thought, score, kind, emoji)`,
    `parse_evaluation(text, allowed)`, `note_for(evaluation)`, `sweep_candidate(ring, *, settings, bot_user_id, now=None)`.
- `services.shades_initiative` : `consider(bot, perceived, attachment, *, now=None) -> dict`,
  `act_on(bot, redis, settings, perceived, attachment, decision, *, allowed, hints, now)`,
  `sweep(bot, *, now=None) -> list[dict]`. Issues : `decision["outcome"] = "initiative_<étape>"`
  (`off`, `channel`, `direct_exchange`, `busy`, `quiet_hours`, `observed`, `cooldown`,
  `prefilter`, `suspicious`, `sensitive`, `exchange`, `tier`, `eval_cooldown`,
  `eval_error`, `score_low`, `budget`, `react`, `dispute_<status>`, `reply`, `silence`, …).
- `services.shades_service` : `_initiatives_on(bot, guild_id)`, `_full_turn(..., initiative=None)`,
  `INITIATIVE_WRITES = ("shades.block_user",)`, `_initiative_tools(tools)`, `_record_turn(..., kind=)`.
- `shades.staff_channel` : `report(bot, guild, *, text, topic, source=None, urgent=False, now=None) -> Posted(ok, status, message_id, mentioned)`,
  `destination(bot, ctx)`, `staff_channel(guild, channel_id)`, `may_carry(staff, source)`,
  `is_staff_message(redis, message_id)`, `settings_of(bot, guild_id)`, `TellStaffParams`,
  `MAX_CHARS = 400`, `MAX_PER_HOUR = 4`, `GROUP_WINDOW_S = 1800`, `URGENT_MENTION_COOLDOWN_S = 21600`.
- `shades.delegation._destination(ctx, kind=None)` : approbation → salon staff si permis.
- Action `shades.tell_staff` (LOW, shade, `kind` ask | problem | report, `message`, `topic`, `urgent`).
- Rôle LLM `gate_initiative`. Métrique `shades.initiatives{step}`. i18n `shades.staff.dispute`,
  `actions.reasons.staff_*`, `actions.shades.tell_staff.description`,
  `modules.shades.config.initiative.*`, `modules.shades.errors.{invalid_initiative, invalid_quiet_hours, invalid_timezone}`.
- Config (défauts) : `initiative = {enabled: false, intensity: "discrete", channels: [], revive: false, quiet_hours: null}`,
  `staff_channel = null`, `ask_role = null` (clés « inconnues » de `ShadesConfig`, lues par `model_extra`).
- Redis : `shades:init:cd:{c|g}:{id}`, `shades:init:eval:{channel}`, `shades:init:evals:{guild}:{day}`,
  `shades:init:seen:{guild}:{user}` (90 j), `shades:init:revive:{channel}`,
  `quota:guild:{guild}:shades_initiative:{day}`, `shades:staff:rate|topic|mention|msg:*`.
- Pièges : `ShadesConfig` ne déclare pas les clés P2-10 (budget RAM) : les lire par
  `initiative.from_config(cfg)` ; une initiative met l'auteur dans la conversation
  (son message suivant est « attentif » et passe par la porte normale) ; une
  recherche dans un tour d'initiative le passe en lecture seule (P2-07).

## Critères de « terminé » (§7)

- [x] Désactivées par défaut — `test_off_by_default_and_invalid_means_off`,
  `test_off_by_default_no_model_call`. « Quelques interventions utiles par jour
  en `discrete`, sans incrustation » : borné par le code (3 / jour, seuil 5,
  cooldowns 4 h / 1 h) et `test_intrusion_rate_offline_eval` (0 % sur les cas
  d'incrustation, même avec un modèle qui veut toujours parler) ; **la mesure
  sur un vrai serveur de test reste à faire par l'équipe**.
- [x] Heures calmes respectées pour les initiatives seulement —
  `test_quiet_hours_span_midnight_in_the_server_zone`,
  `test_quiet_hours_stop_initiatives_but_a_call_is_answered`.
- [x] Salon staff utilisable, sans spam — `test_staff_report_rate_limit_grouping_and_urgent_mention`,
  `test_staff_report_needs_a_channel_and_confidentiality`, `test_may_carry_uses_audiences`,
  `test_tell_staff_action`, `test_approval_requests_move_to_the_staff_channel`,
  `test_dispute_goes_to_the_staff_channel_without_quote`.
- [x] Tests et `make eval-shades` verts — `tests/shades/test_initiatives.py` : 41 tests
  (31 fonctions) ; suite complète `1 failed, 5800 passed, 2 skipped` (le seul échec
  est `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`,
  préexistant) ; `tests/test_persistent_views.py` 574 passés ;
  `python -m shades.eval.run --replay` : OK (103 cas scriptés). `make eval-shades`
  appelle `python` absent de ce Mac : lancé avec `.venv/bin/python`.

Tests §6 : chaque étape de l'entonnoir (`test_local_funnel_steps`,
`test_content_refusal_sensitive_and_injection`, `test_busy_channel_no_initiative`,
`test_exchange_raises_the_threshold`, `test_redis_failure_means_no_initiative`),
seuils par intensité (`test_thresholds_per_intensity_and_exchange`,
`test_score_against_the_intensity`), budget épuisé mais réponse à l'appel
(`test_budget_exhausted_but_still_answers_when_called`,
`test_gateway_quota_override_lowers_the_budget`), aucune écriture
(`test_initiative_turn_has_no_write_action`), réaction, retour d'absence,
balayage, panneau.

**RAM d'import : 16373 Kio / 16384** (avant : 16363). Tout le nouveau code est
importé à l'usage ; seuls quelques lignes dans `shades_service`, `delegation`,
`native_actions` (déclaration de `shades.tell_staff`, paramètres en `LazyParams`),
`cogs/shades.py`, la métrique et le panneau principal.

## Décisions (au plus restrictif, détail en PLAN §19 question 31)

- Initiatives coupées par défaut ; `discrete` quand activées ; échange à deux
  en `discrete` = rien ; jamais sur une réponse à / mention d'un autre membre,
  salon chargé, sujet sensible, message suspect, palier 4-5, mode observation.
- Redis en panne = aucune initiative ; budget dans la clé du gestionnaire de
  quotas, plafonné par l'intensité ; une limite Postgres ne peut que l'abaisser.
- Tour d'initiative : seulement lectures + blocage (pas l'épinglage, pas
  l'annonce avec mention) ; contexte du salon courant seulement, sans mémoire.
- Dispute : texte écrit par le code (lien), jamais urgent, jamais de citation ;
  le salon staff ne reçoit rien d'un salon dont il ne partage pas le public.
- Heures calmes avec leur propre fuseau (aucun fuseau serveur n'existe), UTC
  par défaut ; fuseau illisible = heures calmes.
- Seules les **demandes d'autorisation** vont au salon staff (les
  confirmations sont celles du demandeur).

## Écarts au plan / non fait

- **Réglages de personnalité** demandés par les précisions P2-08 (tendance
  aux initiatives, « prévient les modérateurs » dans `reactions.insult` /
  `reactions.dispute`) : **non faits** (budget de temps et de RAM ; il faut
  aussi leurs deux cas d'évaluation). L'intensité du serveur suffit pour
  l'instant. À reprendre.
- Pas d'étape « relancer » d'un salon muet depuis plus de 6 h (le tampon de
  contexte expire) ; pas de cas d'évaluation `--live` des initiatives (le taux
  d'incrustation est mesuré par un test hors ligne).
- Pas de réglage par salon de l'intensité (une intensité par serveur + liste
  de salons).

## Problèmes connus / suites

- Coût réel par serveur et seuils retenus : à mesurer par l'équipe (métrique
  `shades.initiatives`, `shades.cost_micros{role=gate_initiative}`).
- Icônes : le bouton du panneau principal réutilise `MODDY_SQUARE_MIN` comme
  les autres sous-écrans ; une icône dédiée « initiative / parole spontanée »
  serait plus claire (version blanche + `_dark`).
- Le bouton « Heures calmes » ouvre un Modal (exclusion documentée : les
  modals ne sont jamais persistants).
