# P2-18 — Clés API des serveurs

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et le compte rendu de P1-01.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Un serveur peut renseigner **sa propre clé** chez un fournisseur pris en
charge : ses tours l'utilisent (sans les paliers de Moddy), la clé est
chiffrée, jamais réaffichée ni journalisée, validée en continu, et la sécurité
reste toujours sur le compte de Moddy.

## 2. Prérequis

Partie 1 terminée.

## 3. À lire

- **Plan** : **§14.3 en entier**, §5.3 (catalogue : clé du serveur dans la
  résolution du modèle), §5.4 (un serveur avec sa clé n'a pas les paliers de
  Moddy), §8.9 (les garde-fous jamais sur la clé d'un serveur), §12
  (`own_key`), §13 (`guild_ai_keys`), §14.4 (offre).
- **Guides / code** : `docs/guides/PERSISTENT_VIEWS.md` (« Deliberate
  exclusions » : vues qui affichent un secret), `docs/guides/MODALS_V2.md`,
  `docs/guides/NOTIFICATIONS.md`, `db/repositories/token_secrets.py`
  (chiffrement AES-GCM existant), `gateway/llm/`, `gateway/logger.py`.

## 4. Périmètre

**Inclus** : `gateway/llm/keys.py` (chiffrement, déchiffrement à l'usage,
validation par petit appel de test) ; table `guild_ai_keys` (serveur,
fournisseur, clé chiffrée, 4 derniers caractères, état, dernière validation,
auteur) ; variable d'environnement de la clé maîtresse ; saisie par Modal V2
dans `/config` (et contrat pour le dashboard) ; résolution du catalogue avec
la clé (`own_key.enabled`) ; bascule automatique (`on_failure` :
`fallback` vers le budget gratuit, ou `pause`) + notification aux admins ;
masquage obligatoire dans tous les logs.

**Exclus** : facturation (P2-19).

## 5. Travail détaillé

- **Qui** peut saisir : le plan hésite (propriétaire ou *Gérer le serveur*) :
  choisir le plus restrictif par défaut (propriétaire) et le noter dans §19.
- Jamais dans un prompt, un log, le webhook du gateway, une trace de
  télémétrie, un message d'erreur ; seulement les 4 derniers caractères
  réaffichés.
- Modération, garde-fous et juge : toujours sur le compte de Moddy, jamais
  sur la clé du serveur (décision pour le juge, que le plan laissait ouverte :
  le noter dans `PLAN.md` §19).
- `on_failure` : réglage du serveur dans `own_key`, valeurs `fallback`
  (défaut) ou `pause`. `fallback` = retour au budget gratuit de Moddy avec ses
  paliers ; `pause` = la shade ne répond plus jusqu'à une nouvelle clé valide.
  La bascule a lieu sur une erreur d'authentification (401 / 403), une clé
  révoquée ou un crédit épuisé chez le fournisseur ; **pas** sur une erreur
  passagère (5xx, délai dépassé), qui suit les nouvelles tentatives normales
  du gateway. Une seule notification aux admins par bascule.
- Avec une clé, les quotas du serveur (P2-17) s'appliquent toujours ; les
  limites de débit côté Moddy aussi.
- Mention « données envoyées au fournisseur du serveur » dans l'écran de
  saisie (i18n).

## 6. Tests

Chiffrement aller-retour ; **masquage** (test qui cherche la clé dans tous
les logs, traces et erreurs produits pendant un tour) ; validation ;
révocation → bascule + notification ; garde-fous toujours sur Moddy ; pas de
palier avec une clé ; vue de saisie conforme aux exclusions de persistance.

## 7. Critères de « terminé »

- [ ] Un serveur saisit sa clé, ses tours l'utilisent, et la clé n'apparaît
      nulle part en clair.
- [ ] Clé invalide → `fallback` (défaut) ou `pause` selon `own_key.on_failure`,
      et une notification aux admins.
- [ ] Tests verts.

## 8. Documentation

`docs/infra/API_GATEWAY.md` (clés des serveurs) ; `docs/infra/RAILWAY.md`
(clé maîtresse) ; `docs/infra/DATABASE.md` ; `docs/integration/SHADES_INTEGRATION.md`
(saisie côté dashboard) ; `docs/guides/PERSISTENT_VIEWS.md` (exclusion
ajoutée si besoin) ; `CLAUDE.md` ; `PLAN.md` §14.3, §19 ; compte rendu + tableau.

## 9. Passation

Fournisseurs effectivement pris en charge pour les clés.

## 10. Précisions (ajoutées par P2-16)

- Garde-fous externes (`shades/guardrails.py`, importé à l'usage) :
  `await guardrails.check(bot, text, kind, *, guild_id, user_id=None, language=None,
  correlation_id=None) -> GuardVerdict | None` (None = mode `off` ou aucun
  détecteur configuré), `refusal(bot, text, kind, *, guild_id, user_id=None)
  -> "unavailable" | "guard" | None` (contrôle à l'enregistrement : panne =
  refus dans les deux modes, détection = refus en mode `active`),
  `screen(bot, texts, *, guild_id, ...) -> [bool]` (contenu tiers à garder).
  `SHADES_GUARD_MODE` = `observe` par défaut.
- Veilleur : `await shades.watch.signal(bot, name, *, guild_id, user_id=None,
  channel_id=None, detail="", weight=1)` ; signaux et seuils dans
  `watch.THRESHOLDS` (ajouter le sien là). Disjoncteur par serveur
  `shades:watch:breaker:{guild}` vérifié au début de `_turn`.
- **Jamais sur la clé d'un serveur** : `bot.gateway.guard` utilise les
  adaptateurs du compte Moddy (`bedrock_guardrails`, `azure_content_safety`)
  choisis par `gateway/guard/catalog.py` (équipe seulement). Une clé de
  serveur ne doit ni remplacer ces adaptateurs ni changer le catalogue.

## Précisions (ajoutées par P2-17)

- Les quotas du serveur (`shades/quotas.py`, clé `member_quotas`) sont
  réservés dans `services/shades_service.py::_turn` **sans regarder** le
  palier ni la clé utilisée : avec une clé du serveur, ne pas les contourner
  (PLAN §5.4 : « ses quotas continuent de s'appliquer »). Seuls les paliers
  de Moddy (`tier_state`) sont à ignorer.
