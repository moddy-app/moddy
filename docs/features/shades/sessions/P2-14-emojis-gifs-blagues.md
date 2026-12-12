# P2-14 — Emojis du serveur, GIFs, blagues

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P1-05
> et P2-08.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

La shade s'exprime comme un membre du serveur : elle utilise **les emojis du
serveur** (les plus utilisés), envoie parfois un **GIF** choisi par étiquette
dans une banque modérée, et raconte de **vraies blagues** dans la langue de la
conversation (sources natives par langue, adaptation par un LLM en dernier
recours).

## 2. Prérequis

Partie 1 terminée (P2-08 conseillée : fréquences réglées par la fiche).

## 3. À lire

- **Plan** : **§10.1** (emojis du serveur), **§10.2** (banque de GIFs),
  **§11** (blagues : sources, ordre de choix, règles communes, à vérifier),
  §10 (exception assumée aux règles 1 et 3), §8.4 g (aperçus de liens :
  exception pour la banque de GIFs), §12 (`gifs`, `server_emojis`, `jokes`),
  §13 (`shade_gifs`), §3.1 (jamais comme tic d'initiative).
- **Guides / code** : `docs/infra/API_GATEWAY.md` (ajout d'adaptateurs),
  `services/automod_image_service.py` (SafeSearch), `shades/render.py`,
  `shades/personality/lint.py`, `docs/infra/RAILWAY.md` (variables).

## 4. Périmètre

**Inclus**
- Emojis : comptage local des emojis du serveur les plus utilisés (depuis
  l'anneau, sans IA, compteur Redis borné), courte liste dans le contexte,
  favoris / exclus (`server_emojis`), droits du bot (animés, réservés à un
  rôle), réactions avec emojis du serveur (action `shades.react` étendue),
  linter qui mesure leur fréquence.
- GIFs : table `shade_gifs` (banque Moddy / serveur, URL stable, étiquettes en
  anglais, description, état de modération) ; action `gif.send(tag)` (le code
  choisit le GIF, sans répétition) ; ajout par les admins dans `/config`
  (SafeSearch avant usage) ; fréquence rare par défaut ; jamais en situation
  sérieuse ; hébergement stable (pas de lien CDN Discord qui expire —
  **décision d'hébergement à faire valider par Jules** si un stockage objet est
  nécessaire).
- Blagues : `services/jokes_service.py` derrière une interface de source ;
  adaptateurs `gateway/adapters/blagues.py` (Blagues API, fr,
  `BLAGUES_API_TOKEN`) et `gateway/adapters/jokeapi.py` (JokeAPI, en / de /
  es / pt / fr) ; adaptation par LLM (rôle `joke_adapt`, consigne en anglais,
  cache par blague et par langue) ; modération avant première utilisation ;
  anti-répétition par serveur ; catégories sensibles exclues par défaut
  (`jokes.allow_dark`, `jokes.allow_adult` seulement en salon NSFW) ; action
  `jokes.random(category?)`.

**Exclus** : service externe de GIFs (à évaluer plus tard).

## 5. Travail détaillé

- **Vérifier avant d'écrire les adaptateurs** : chemins exacts, limites de
  débit et conditions d'utilisation de Blagues API et JokeAPI (le plan dit ne
  pas les avoir lus en détail) ; noter le résultat dans le compte rendu.
- Les sources sont appelées rarement (cache local des blagues) ; quotas dans
  le gateway.
- La shade peut aussi inventer une blague dans le fil ; les sources servent
  quand on lui **demande** une blague.

## 6. Tests

Comptage des emojis borné ; emojis inutilisables écartés ; GIF : choix par
étiquette sans répétition, banque serveur seulement après modération,
fréquence et situations sérieuses ; blagues : ordre de choix par langue,
adaptation mise en cache, blague écartée si elle « ne marche pas », catégories
sensibles, anti-répétition ; tests de contrat des deux adaptateurs (réponses
enregistrées).

## 7. Critères de « terminé »

- [ ] « Raconte une blague » donne une vraie blague dans la langue de la
      conversation, jamais deux fois la même sur le serveur à court terme.
- [ ] La shade utilise les emojis du serveur avec mesure ; un GIF de temps en
      temps, jamais au mauvais moment.
- [ ] Tests verts.

## 8. Documentation

`docs/infra/API_GATEWAY.md` (adaptateurs blagues) ; `docs/infra/RAILWAY.md`
(`BLAGUES_API_TOKEN`) ; `docs/infra/DATABASE.md` ; `docs/integration/SHADES_INTEGRATION.md`
(banque de GIFs pour le dashboard) ; `CLAUDE.md` ; `PLAN.md` §10–§11 ;
compte rendu + tableau.

## 9. Passation

Qualité réelle des blagues par langue ; besoin éventuel d'autres sources.
