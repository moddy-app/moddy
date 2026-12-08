# P2-13 — Abonnements aux événements Discord

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et le compte rendu de P2-12.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

La shade peut se faire réveiller **par ce qui se passe sur le serveur**
(« quand quelqu'un boost, remercie-le », « quand un post est créé dans
#aide, regarde la FAQ »), à partir du catalogue d'événements **déjà existant**
des logs serveur, avec une liste blanche, des filtres, une note obligatoire,
une chance, un cooldown et un regroupement des rafales.

## 2. Prérequis

P2-12 (tour déclenché sans message).

## 3. À lire

- **Plan** : **§4.2 ter en entier** (outils, catalogue unique = registre des
  logs serveur, liste blanche avec filtres / visibilité / résumé neutre,
  exclus d'office, réglages, au déclenchement, garde-fous), §8.8 (un événement
  `staff` n'est annoncé que dans un salon au public staff), §9.7, §12
  (`events`), §13 (`shade_event_subscriptions`).
- **Guides / code** : `docs/features/LOGS.md`, `serverlogs/registry.py`
  (clés `"<catégorie>.<événement>"`), `serverlogs/service.py`,
  `serverlogs/listeners/`, `serverlogs/renderer.py` (pour le résumé neutre).

## 4. Périmètre

**Inclus** : `shades/events.py` (liste blanche : filtres, visibilité
`public` / `staff`, résumé neutre construit par le code) ; table
`shade_event_subscriptions` ; index en mémoire bornée / Redis des abonnements
actifs par serveur et par événement (aucune requête SQL par événement) ;
point d'écoute branché **sur le flux existant des logs serveur** (pas de
nouveaux listeners dupliqués) ; actions `events.subscribe|update|unsubscribe|list` ;
chance, cooldown, `aggregate` ; interrupteur `events.on_own` (désactivé par
défaut) ; liste dans `/config`.

**Exclus** : tout événement hors liste blanche ; ce que fait déjà un module
(la shade propose le module à la place, ex. bienvenue).

## 5. Travail détaillé

- Les données d'un événement sont du **contenu tiers** (pseudos, titres) :
  normalisées, étiquetées, garde-fous.
- Confidentialité : un événement `staff` ne part que vers un salon au public
  staff (salon staff de P2-10) ; membres ayant refusé d'être lus exclus des
  résumés.
- Un abonnement posé par la shade d'elle-même compte comme une initiative.
- Plafonds par serveur ; abonnements mis en pause si le salon n'est plus
  accessible ou la shade suspendue.

## 6. Tests

Liste blanche (événement non listé refusé), filtres, visibilité et
confidentialité, résumé neutre (aucun objet Discord brut envoyé au modèle),
pseudo piégé, chance / cooldown / regroupement, index sans requête SQL,
interrupteur `on_own`, pause automatique.

## 7. Critères de « terminé »

- [ ] « Quand quelqu'un boost, remercie-le, au plus une fois par heure »
      fonctionne ; un ban n'est jamais commenté dans un salon public.
- [ ] Aucun nouveau listener Discord dupliqué ; coût nul pour les serveurs
      sans abonnement.
- [ ] Tests verts.

## 8. Documentation

`docs/features/LOGS.md` (point d'écoute Shades) ; `CLAUDE.md` ;
`docs/infra/DATABASE.md` ; `docs/integration/SHADES_INTEGRATION.md` ;
`PLAN.md` §4.2 ter ; compte rendu + tableau.

## 9. Passation

Événements les plus demandés, à ajouter ou non à la liste blanche.
