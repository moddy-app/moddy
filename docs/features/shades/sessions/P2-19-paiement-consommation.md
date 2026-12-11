# P2-19 — Paiement à la consommation

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P1-01
> et P2-17.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

> **Dépendance externe** : le paiement (Stripe) est géré par le **backend**.
> Cette session ne peut être terminée qu'avec un contrat validé côté backend
> et les décisions produit de §14.5 « À valider » (tarif, marge, minimum,
> expiration, remboursement, TVA). Sans eux : faire la partie bot (débit,
> journal, plafonds) derrière un interrupteur désactivé, et lister ce qui
> manque.

## 1. Objectif

Un serveur peut **payer seulement ce qu'il consomme** : des crédits prépayés
débités au **coût réel**, après le gratuit (ou le premium), avec plafonds de
dépense, niveau de qualité, alertes, retour automatique au gratuit, et un
journal en ajout seul comme source de vérité.

## 2. Prérequis

P2-17 (réservation atomique, quotas). Contrat backend.

## 3. À lire

- **Plan** : **§14.5 en entier** (principe, facturé / non facturé, le serveur
  garde la main, réserver puis régler, qui fait quoi, à valider), §14.4
  (offre, colonne « à la consommation »), §5.3 (prix du catalogue), §5.4.
- **Guides / integration** : `docs/integration/SUBSCRIPTION_SCHEMA.md`
  (abonnements, événements publiés au bot), `docs/integration/BACKEND-INTEGRATION.md`,
  `docs/integration/REDIS_COMMUNICATION.md`, `docs/guides/NOTIFICATIONS.md`,
  `docs/guides/PREMIUM.md`.
- **Code** : `gateway/executor.py` (cycle de réservation de quota à
  réutiliser), `gateway/llm/` (coût réel), `services/invoice_notifier.py`
  (modèle de DM de facturation), `db/repositories/subscription.py`.

## 4. Périmètre

**Inclus** : tables `guild_credit_accounts` et `shade_usage_ledger` (ajout
seul) ; solde en Redis, **réserver puis régler** atomiquement (Lua) ; débit
après le gratuit / premium ; non facturés : modération, juge, garde-fous,
répliques, filtres locaux ; plafonds jour / mois, niveau de qualité
(économique / équilibré / maximum → catalogue), alertes 50 / 80 / 100 % et
solde bas via notifications ; retour au gratuit (jamais d'arrêt brutal) ;
reconstruction et vérification périodique du solde depuis le journal ;
écran `/config` (consommation par jour et par usage, coût moyen, solde) ;
réception des recharges publiées par le backend ; contrat écrit.

**Exclus** : tout ce qui touche au paiement lui-même (backend).

## 5. Travail détaillé

- Avant un tour : réserver le coût **maximum** (plafond de jetons du tour) ;
  après : remplacer par le coût réel ; échec du tour → libérer.
- Le journal est la vérité ; le solde Redis est un cache vérifié.
- Crédits rattachés à un serveur, achetés par un payeur, non transférables.
- Shades personnalisées avec crédits seuls : proposé « réservées au premium »
  (à confirmer).

## 6. Tests

Réservation / règlement concurrents (pas de dépassement du solde) ; ordre
gratuit → crédits ; non facturés ; plafonds et retour au gratuit ; alertes
(une fois par seuil) ; reconstruction depuis le journal ; recharge reçue ;
niveau de qualité → modèles du catalogue.

## 7. Critères de « terminé »

- [ ] Partie bot complète et testée, derrière un interrupteur.
- [ ] Contrat backend écrit et validé (sinon : session marquée `bloquée` avec
      la liste des décisions manquantes).

## 8. Documentation

**Nouveau** `docs/integration/SHADES_CREDITS.md` (contrat backend : tables,
qui écrit quelles colonnes, événements de recharge) ajouté à l'index de
`CLAUDE.md` ; `docs/infra/DATABASE.md` ; `docs/integration/SUBSCRIPTION_SCHEMA.md`
(lien) ; `PLAN.md` §14.5 ; compte rendu + tableau.

## 9. Passation

Décisions produit encore ouvertes.

## 10. Précisions (ajoutées par P2-09)

L'accès aux shades personnalisées suit `has_identity_access` (premium ou
attribut `BOT_CUSTOMIZATION`), vérifié à la création, au déploiement et à la
reconstruction du cache (`shades/custom/resolve.py` : accès perdu = Moddy et
restauration de l'identité). Si les crédits seuls doivent ouvrir les shades
personnalisées (§19 question 14), c'est ce contrôle qu'il faut étendre.

## 11. Précisions (ajoutées par P2-17)

Faits tirés du code de `shades/quotas.py` (importé au premier usage, à garder
paresseux : budget RAM).

- **Réservation atomique réutilisable** :
  `await quotas.reserve(redis, keys, limits, *, ttl, amount=1) -> (code, in_memory)`
  exécute `quotas.RESERVE_LUA` : `KEYS` = compteurs, `ARGV` = `amount`, `ttl`
  (0 = ne pas toucher l'expiration — à utiliser pour un solde de crédits qui
  ne se remet pas à zéro), puis **une limite par clé** (`-1` = compté sans
  limite). Tout est vérifié puis tout est incrémenté, ou rien ; `code` = 1
  (réservé) ou `-i` (la i-ème clé, à partir de 1, est pleine).
  `await quotas.release(redis, keys, *, amount=1, in_memory=False)` exécute
  `RELEASE_LUA` (DECRBY, jamais sous 0, garde le TTL). Miroirs Python pour les
  tests : `quotas.apply_reserve(values, keys, limits, amount)` /
  `apply_release(...)`.
- **Attention crédits** : en cas d'erreur Redis, `reserve()` retombe sur un
  magasin **en mémoire du processus** (`quotas._MEMORY`, 4096 compteurs). C'est
  voulu pour les quotas (règle prudente), **pas pour de l'argent** : pour les
  crédits, appeler `redis.eval(quotas.RESERVE_LUA, ...)` directement et
  refuser (fail-closed, comme `gateway/hardlimit.py`) si Redis ne répond pas.
  Le motif « réserver le pire cas puis régler le coût réel » est celui de
  `gateway/hardlimit.py` (`RESERVE_LUA` / `SETTLE_LUA`), plus proche d'un
  solde en micro-dollars.
- **Point d'accroche du tour** : `services/shades_service.py::_turn` appelle
  `_reserve_quota(bot, redis, perceived)` juste avant `_full_turn(...,
  quota=quota)`, puis dans un `finally` `quotas.settle(redis, quota,
  decision.get("outcome"))` (rendu si l'issue n'est pas dans
  `quotas.COUNTED = ("reply", "private")`). Une réservation de crédits se
  branche au même endroit (même `try/finally`), **après** les quotas du
  serveur : ordre plan « gratuit → crédits ».
- Les quotas du serveur ne comptent que les échanges (pas de coût) ; ils
  s'appliquent aussi avec des crédits et avec une clé du serveur.
- Clés : `shades:q:{guild}:m:{user}:{période}`, `shades:q:{guild}:r:{role}:{période}`,
  `shades:q:{guild}:t:{période}`, `shades:q:{guild}:n:{user}:{période}` (ne pas
  réutiliser le préfixe `shades:q:` pour les crédits).
- Veilleur : le signal `cost` existe (`watch.THRESHOLDS["cost"]`, 20 en 1 h,
  émis quand un membre atteint sa limite) ; une consommation anormale de
  crédits peut émettre le même signal avec `detail="credits"`.

## Précisions (ajoutées par P2-18)

- Un tour sur la **clé du serveur** ne coûte rien à Moddy : `LLMResponse.cost_micros
  == 0`, `LLMCallRecord.cost_micros == 0`, rien n'est ajouté à
  `shades:budget:*` ni à la limite dure, et `spec.metadata["own_key"] is True`
  (prix à 0 dans `api_calls`). **Ne pas débiter de crédits** pour ces appels ;
  le repérer par `metadata["own_key"]` ou `cost_micros == 0` +
  `tier_state(guild).degraded_reason == "own_key"`.
- Les rôles de sécurité (`moderation`, `judge`) restent sur Moddy même avec une
  clé : leur coût continue de compter dans le budget du serveur (choix P1-01).
- Quand la clé bascule (`on_failure="fallback"`), le serveur repasse sur le
  budget gratuit de Moddy et ses paliers : c'est là que les crédits (P2-19)
  doivent reprendre la main. `bot.gateway.llm.guild_key_paused(guild_id)` dit
  si le serveur a choisi la pause.
- Code : `gateway/llm/keys.py`, `gateway/clients/llm.py` (`_complete_own`),
  `shades/own_key.py`.
