# 2026-12-11 — Shades : résumé de la nuit (P2-10 à P2-21)

Branche `shades`, de `0ed1dd5` (P2-09) à `dd6d5cf` (P2-21), 01:00 → 04:50 CET.
Toutes les sessions ont été faites l'une après l'autre dans
`~/Desktop/Projets/moddy`. Chacune a été codée par un sous-agent (Opus 5.5) avec
une consigne commune. L'orchestrateur a ensuite relu les points sensibles,
relancé lui-même la suite complète et la mesure RAM, commité, poussé, et vérifié
que `shades` était à jour avec `origin/shades`.
Rien n'a été poussé sur `main`, aucune PR, aucun réglage de prod (Railway,
Datadog, Cloudflare) touché.

## Bilan par session

| Session | Statut | Commit | Ce que l'équipe doit faire |
|---|---|---|---|
| P2-10 Initiatives, heures calmes, salon staff | faite (code) | `b185660` | Mesurer sur un serveur de test en `discrete` (coût réel, seuils, PLAN §19 q31). Réglages de personnalité « tendance aux initiatives » / « prévient les modérateurs » non faits (manque de temps et de RAM). |
| P2-11 Déclencheurs (réveil, réplique) | faite (code) | `50ac2dd` | Régler les seuils, délais et chances par défaut (q32). Action ajoutée en plus du brief : `triggers.add_own`. |
| P2-12 Réveils programmés | faite (code) | `b806385` | Valider q33. Au déclenchement, un réveil ne fait que parler : il ne peut pas lancer d'action d'écriture (ex. « dans une heure, ferme le ticket »). `claim_due` (SKIP LOCKED) n'a pas tourné sur un vrai PostgreSQL. |
| P2-13 Abonnements aux événements | faite (code) | `80cc89d` | Valider q34. Nouvel événement de log `users.user_boost`, émis **seulement** pour un serveur dont la shade y est abonnée (correction de l'orchestrateur : hors Shades, les logs ne changent pas). |
| P2-14 Emojis, GIFs, blagues | faite (code) | `5bc74b6` | Fournir `BLAGUES_API_TOKEN`. Remplir la banque de GIF de Moddy. Jules doit valider l'hébergement des GIF (liste d'hôtes autorisés, q35). |
| P2-15 Compétences | faite (code) | `181ca84` | Enregistrer les cas d'éval avec `--live`. Calibrer les seuils de similarité. Valider q36. Créer une route bot pour que le tableau de bord écrive les compétences du serveur. |
| P2-16 Garde-fous externes, veilleur, signalement | faite (code), détecteurs coupés, mode `observe` | `f5bbbe2` | Jules choisit le fournisseur. Configurer `BEDROCK_GUARDRAIL_*` et/ou `AZURE_CONTENT_SAFETY_*`. Faire le contrôle juridique (DPA, région UE). Créer le salon `shades_reports` (`MODDY_SHADES_REPORTS_CHANNEL_ID`, `MODDY_SHADES_ONCALL_ROLE_ID`). Lancer `make eval-shades-live`, puis décider `SHADES_GUARD_MODE=active` (q37). |
| P2-17 Quotas par membre et par rôle | faite | `6811e4b` | Valider q38 (fuseau `member_quotas.timezone` en UTC par défaut, 30 échanges par jour par défaut). |
| P2-18 Clés API des serveurs | faite (code), coupée sans clé maîtresse | `f60ec78` | Définir `GUILD_AI_KEYS_MASTER_KEY` (base64 de 32 octets ; la changer rend illisibles les clés déjà stockées). Créer la route du tableau de bord. Ajouter une ligne à la politique de confidentialité (q39). |
| P2-19 Paiement à la consommation | **bloquée** (partie bot faite, interrupteur `SHADES_CREDITS_ENABLED` coupé) | `a257efb` | Le backend doit valider `docs/integration/SHADES_CREDITS.md` et faire Stripe (recharges, reçus, remboursements, tableau de bord). Décisions produit à prendre : prix, marge, minimum, expiration, TVA (q40). Ensuite définir `SHADES_CREDITS_RATE` et allumer l'interrupteur. |
| P2-20 Archivage Discord | faite (code), coupée sans webhooks | `fbfe512` | Créer les salons d'archive privés et définir `SHADES_ARCHIVE_WEBHOOK_*`. Contrôle juridique de `SHADES_ARCHIVE_RETENTION_DAYS` (180 jours, q41). |
| P2-21 Vocaux, puis images | faite pour l'étape 1 (vocaux) ; étape 2 (images) reportée | `dd6d5cf` | Jules doit donner son accord sur un budget image (q42). Mesurer le coût réel des vocaux (`shades.voice_seconds`). |

Toutes les décisions prises seules, au plus restrictif, sont dans
`PLAN.md` §19, questions 31 à 42. Chaque session a son compte rendu
`docs/sessions/2026-12-11_shades-P2-XX-*.md`, avec une section « API exposée ».

## Chiffres finaux

- **Tests** : `1 failed, 6174 passed, 2 skipped` (5754 tests passaient avant P2-10).
  Le seul échec est l'échec ancien et hors sujet
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`.
  `tests/actions/test_automod_review.py::test_the_decision_model_reads_the_message_never_the_report`
  a échoué une fois sur trois exécutions pendant P2-20 (test instable, sans rapport).
- **RAM à l'import** : **15906 Kio** sur 16384 (16362 avant P2-10).
  Ce chiffre est sous la limite parce que P2-12 a rendu les exports de
  `automod/__init__.py` paresseux (−572 Kio) : Shades n'importe plus tout
  automod via `automod.normalize`. En prod, automod est de toute façon chargé
  par son module. La marge « réelle » ajoutée par la nuit est donc
  d'environ +116 Kio. P2-11 a aussi gagné ~5 Kio avec
  `ActionSpec.description_key`, déduite de l'id.
- **Éval hors ligne** (`shades.eval.run --replay`) : OK.

## Points à relire en priorité

1. **Code partagé modifié** (hors `shades/`) :
   - `automod/__init__.py` (exports paresseux) ;
   - `actions/spec.py` (`description_key`) ;
   - `serverlogs/service.py` (point d'écoute `open(..., about=)`) ;
   - `gateway/executor.py` (`CallSpec.secret` : pas de limite dure Moddy, disjoncteur séparé pour une clé de serveur) ;
   - `bot.py` (événements de crédits, inactifs sans l'interrupteur) ;
   - `services/transcription_actions.py` (uniquement `ctx.via_shade`).
2. **Le panneau principal Shades est à 40 composants** (limite Discord) : les
   nouveaux écrans sont accrochés à des sous-écrans (Déclencheurs, Initiatives,
   Quotas, Shade du serveur). Une refonte de la navigation sera nécessaire.
3. **Icônes manquantes** (toutes à fournir en blanc + `_dark`) : prise de parole
   spontanée, réveils (horloge), événements (cloche), GIF, blague, jauge/quota,
   clé, crédits/pièces, interrupteur, et 6 icônes pour la carte de signalement
   (voir, déverrouiller, prolonger, couper, rallumer, faux positif).
4. **Ce qui n'a jamais tourné en réel** : aucun appel réseau, aucun vrai
   Discord, aucun PostgreSQL. Tout est testé avec des faux et des réponses
   enregistrées.
