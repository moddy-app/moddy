# P2-12 — Réveils programmés

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P2-01
> (et P2-10 pour les heures calmes).
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

La shade peut se programmer un **réveil ponctuel ou répétitif** (dans 20 min,
à une date et une heure, tous les matins à 9 h, tous les vendredis, chaque
année le 12 mars…) avec un **texte** qui lui dit pourquoi ; la date et l'heure
sont **stockées en base** (UTC + fuseau + règle de répétition), et une seule
boucle légère les déclenche.

## 2. Prérequis

P2-01 (droits revérifiés à chaque déclenchement, politique). P2-10 conseillée
(heures calmes, budget des initiatives).

## 3. À lire

- **Plan** : **§4.2 bis en entier** (outils, ponctuel / répétitif, texte,
  fuseau et heure d'été et cas limites, table `shade_wakeups`, format
  `recurrence`, balayage `FOR UPDATE SKIP LOCKED`, bot arrêté au moment prévu,
  au réveil, pas d'autorisation en conserve, budget et heures calmes, limites,
  pause automatique, visibilité, différence avec `/reminder`), §8.4 (le texte
  est une donnée), §12 (`wakeups`), §14 bis.
- **Guides / code** : `cogs/bump_reminder.py` (sweeper de 30 s : modèle de
  boucle), `docs/features/BUMP_REMINDER.md`, `cogs/preferences.py` (fuseau du
  membre), `docs/infra/DATABASE.md`.

## 4. Périmètre

**Inclus** : `shades/recurrence.py` (pur, `zoneinfo`, aucune nouvelle
dépendance) ; table `shade_wakeups` ; `shades/wakeups.py` (création,
balayage, déclenchement) ; actions `wakeup.schedule|update|cancel|list` ;
tour de réveil (porte normale, texte et contexte depuis) ; pauses
automatiques ; liste dans `/config` ; clé `wakeups` (`enabled`, `max_pending`).

**Exclus** : rappels personnels (`/reminder`, action de P2-02).

## 5. Travail détaillé

- Fuseau : celui du demandeur (`/preferences`) sinon celui du serveur ; la
  shade **répète l'heure comprise** en cas de doute.
- Cas limites (31 du mois, 29 février, heure inexistante au passage à l'heure
  d'été) tranchés comme dans le plan, testés.
- Balayage : une boucle (`@tasks.loop`, itérations protégées), index partiel
  `status = 'active'` sur `next_fire_at`, `FOR UPDATE SKIP LOCKED`.
- Retard : ponctuel rattrapé si < 1 h (la shade le sait), sinon manqué ;
  répétitif ne rattrape pas.
- Droits **revérifiés à chaque déclenchement** ; demandeur sans droits ou
  parti → réveil répétitif en pause, staff prévenu (salon staff si P2-10, sinon
  logs serveur).
- Réveil demandé par quelqu'un qui en a le droit : se déclenche même en heures
  calmes ; réveil posé par la shade d'elle-même : compte comme une initiative.
- Limites : délai minimum 1 min, au plus une fois par heure pour un
  répétitif, horizon 1 an pour un ponctuel, plafonds par serveur et par salon.

## 6. Tests

`recurrence.py` (tous les cas limites, heure d'été dans les deux sens, fin
par date / nombre) ; balayage concurrent (un seul déclenchement) ; retard ;
pauses automatiques ; droits revérifiés ; heures calmes selon l'auteur ;
texte modéré et traité comme donnée ; actions et `/config`.

## 7. Critères de « terminé »

- [ ] « Tous les vendredis à 18 h, lance le sondage du week-end » crée un
      réveil qui se déclenche à 18 h heure locale, été comme hiver.
- [ ] Au redémarrage du bot, pas de rafale de réveils rattrapés.
- [ ] Tests verts.

## 8. Documentation

`CLAUDE.md` ; `docs/infra/DATABASE.md` ; `docs/integration/SHADES_INTEGRATION.md`
(table et format `recurrence`, pour le dashboard) ; `PLAN.md` §4.2 bis ;
compte rendu + tableau.

## 9. Passation

Le mécanisme de « tour déclenché sans message » réutilisable par P2-13.
