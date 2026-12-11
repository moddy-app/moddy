# P2-17 — Quotas par membre et par rôle

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P1-01
> et P1-05.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Chaque serveur décide **comment ses membres se partagent la shade** : une
limite par membre par défaut, des limites individuelles selon un rôle, des
plafonds de restriction, et des quotas partagés par rôle, vérifiés et
incrémentés **atomiquement** avant chaque tour.

## 2. Prérequis

Partie 1 terminée.

## 3. À lire

- **Plan** : **§5.4 « Quotas fixés par le serveur : par membre, par rôle, par
  groupe »** (en entier : types, unité « échange », période, règles de
  combinaison, quand un membre atteint sa limite, exceptions, technique Lua),
  §12 (`member_quotas`), §14 bis, CR-06 (détresse : toujours une réponse),
  §9.7 (demandes de confidentialité : toujours traitées).
- **Guides / code** : `docs/integration/REDIS_COMMUNICATION.md`,
  `docs/guides/DESIGN.md`, `docs/guides/PERSISTENT_VIEWS.md`,
  `shades/gate.py`, `services/shades_service.py`, scripts Lua éventuels déjà
  présents dans le dépôt (chercher `register_script` / `eval`).

## 4. Périmètre

**Inclus** : `shades/quotas.py` (règle de combinaison **pure** + script Lua
de vérification / incrément atomique) ; clé `member_quotas` (`period`,
`default_per_member`, `per_member_by_role`, `role_caps`, `role_pools`,
`exempt_roles`) et validation ; écran dédié dans `/config` (avec l'usage du
jour) ; message unique quand la limite est atteinte ; exceptions ; réponse à
« il me reste combien ? » (action `READ`).

**Exclus** : quotas de coût du gateway (inchangés) ; crédits (P2-19).

## 5. Travail détaillé

- Un **échange** = un tour où la shade répond à ce membre. Ne comptent pas :
  messages filtrés par la porte, initiatives, répliques, réveils programmés.
- Combinaison : dans **toutes** ses limites ; plusieurs limites individuelles
  → la plus généreuse ; plafond (`role_caps`, 0 = coupé) gagne toujours ;
  un échange compte dans chaque quota partagé des rôles du membre ; exemptés :
  propriétaire + rôles choisis (défaut : `commanders`).
- Compteurs `shades:q:{guild}:m:{user}:{période}` et
  `shades:q:{guild}:r:{role}:{période}`, expiration à la remise à zéro
  (minuit fuseau du serveur, ou l'heure).
- Vérification **après la porte, avant le tour complet**, O(1), aucune
  requête SQL (rôles lus sur l'objet membre, config en cache).
- Redis absent : appliquer une règle prudente documentée (ex. limite par
  défaut en mémoire bornée) ; jamais d'exception.
- S'ajoute aux limites de Moddy et aux paliers ; avec une clé du serveur
  (P2-18), les quotas du serveur s'appliquent toujours.

## 6. Tests

Règle de combinaison (tous les cas du plan, en pur) ; atomicité (deux tours
simultanés ne dépassent pas un quota partagé — test avec Redis simulé ou
réel en CI si disponible) ; remise à zéro et fuseau ; message unique ;
exceptions (détresse, confidentialité, signalement) ; exemptés ; panneau.

## 7. Critères de « terminé »

- [ ] Un serveur règle « 30 / jour par membre, @VIP 100, @Spammeur IA 0,
      @Membres 500 partagés » et c'est respecté exactement.
- [ ] Tests verts.

## 8. Documentation

`docs/integration/SHADES_INTEGRATION.md` (schéma `member_quotas`, usage du
jour pour le dashboard) ; `docs/integration/REDIS_COMMUNICATION.md` ;
`CLAUDE.md` ; `PLAN.md` §5.4 ; compte rendu + tableau.

## 9. Passation

Comment P2-19 réutilise la réservation atomique pour les crédits.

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
- Les garde-fous n'ont **aucune cible de quota** (`CallSpec.quota=[]`) : ne
  pas les compter dans les quotas par membre / rôle (jamais dégradés).
- Un signal « coût » du veilleur (consommation anormale d'un serveur ou d'un
  membre) est prévu au plan §8.7 c mais **pas branché** : le brancher ici
  (`watch.THRESHOLDS["cost"]` + `watch.signal(bot, "cost", ...)` quand un
  quota saute anormalement).
