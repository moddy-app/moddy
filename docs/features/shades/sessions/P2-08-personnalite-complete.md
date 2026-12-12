# P2-08 — Personnalité complète

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P1-05
> et P1-09.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

La personnalité n'est plus un bloc fixe : c'est une **fiche structurée**
(§3.3) avec des **réglages fins** à effet vérifiable (§3.4), compilée en
consignes concrètes, avec humeur et relations légères, un **linter complet**
contre les tics et la dérive du personnage, et une évaluation du ton. La shade
Moddy est réécrite avec ce système (fiche officielle, non modifiable).

## 2. Prérequis

Partie 1 terminée.

## 3. À lire

- **Plan** : **§3 en entier** (3.1 principes, 3.2 socle naturel a–h,
  3.3 fiche, 3.4 réglages fins et leurs familles, 3.5 humeur et relations,
  3.6 linter, 3.7 évaluation), §5.1 (couche 3 : la fiche est une donnée ; tout
  ce qui vient de nous est en anglais ; les listes du linter restent par
  langue), §14.2 (fiche compilée seulement sur les réglages non par défaut,
  correction locale avant régénération), CR-12.
- **Code** : `shades/builtin.py`, `shades/prompt.py`,
  `shades/personality/lint.py`, `shades/eval/`.

## 4. Périmètre

**Inclus** : `shades/model.py` (schéma Pydantic de la fiche et des réglages) ;
`shades/personality/compile.py` (fiche → consignes concrètes en anglais,
seulement les réglages non par défaut, mis en cache compilé) ;
`shades/personality/mood.py` (humeur / énergie légère en Redis, bornée) ;
relations légères avec les membres (dans la mémoire de P2-06 si disponible,
sinon reportées) ; linter complet (§3.6 : tics, dérive, rappel du personnage
après une dizaine d'échanges §3.2 c) ; fiche officielle de Moddy ; modèles
prédéfinis (archiviste, grande sœur, barman, capitaine…) ; cas d'évaluation
de ton par réglage (« un réglage = un effet vérifiable »).

**Exclus** : éditeur de fiche et shades personnalisées (P2-09).

## 5. Travail détaillé

- Chaque réglage de §3.4 a : un nom, des valeurs bornées, une consigne
  compilée en anglais, **un test d'effet** (évaluation) — un réglage sans effet
  mesurable n'est pas ajouté.
- La fiche est traitée comme **donnée** dans le prompt (délimitée, P1-06) :
  elle colore le style, elle ne lève aucune règle.
- Le préfixe stable du prompt reste stable (la fiche compilée change
  seulement quand la fiche change).
- Humeur : état court en Redis par shade et serveur, qui évolue avec des
  signaux simples (pas d'appel IA dédié), borné, avec retour au neutre.

## 6. Tests

Validation de la fiche ; compilation déterministe ; réglages par défaut non
compilés ; préfixe stable ; humeur bornée ; linter (tics par langue, dérive,
une régénération max) ; évaluation : chaque réglage a son cas, et la fiche
Moddy passe le jeu de ton.

## 7. Critères de « terminé »

- [ ] Moddy tourne sur sa fiche officielle sans régression du jeu de ton.
- [ ] Chaque réglage exposé a un effet vérifié par l'évaluation.
- [ ] Tests et `make eval-shades` verts.

## 8. Documentation

`CLAUDE.md` ; `PLAN.md` §3 (liste réelle des réglages) ;
`docs/integration/SHADES_INTEGRATION.md` (schéma de la fiche, pour le futur
éditeur du dashboard) ; compte rendu + tableau.

## 9. Passation

Schéma final de la fiche et des réglages pour l'éditeur (P2-09).

## 10. Précisions (ajoutées par P1-09)

- **Évaluation** : `make eval-shades` = `python -m shades.eval.run --replay`
  (aussi lancé par `pytest`, `tests/shades/test_eval_runner.py`). Chaque cas
  passe par le **vrai** tour (`shades/eval/harness.py`). Deux sortes de cas :
  - avec `script` (réponses fixes du modèle) : ils testent le **code** (linter,
    contrôles de sortie, actions) → 100 % exigés. Un nouveau tic du linter
    (`tics.json`) mérite un cas `script` qui le contient ;
  - sans `script` : rejoués depuis `shades/eval/recordings.json`, écrit par
    `make eval-shades-live` (vrais modèles, manuel) → au moins 90 % exigés.
    Sans enregistrement : `unrecorded`, jamais compté réussi.
- **Toute modification du prompt ou de la fiche passe par `--live`** : relire
  le diff de `recordings.json`, le committer avec le changement.
- Le **juge LLM n'existe pas** : `expect.judge` est « non vérifié ». Le ton se
  vérifie aujourd'hui par `not_contains`, `max_chars`, `lint_clean`. Si la
  session écrit le juge, le brancher dans `shades/eval/run.py::check` (rôle
  `judge` du catalogue, jamais dégradé).
- Nouveaux champs de cas et d'attentes : `shades/eval/README.md`.
- Télémétrie : le span `task` « context » porte `language`, « brain » porte
  `iterations` ; ajouter un tag de version de fiche sur le span racine
  (`services/shades_service.py::_annotate_trace`) si la fiche devient
  versionnée à part du prompt.

## 11. Précisions (ajoutées par P2-06)

- **Ce qui existe** (`shades/memory/`, PLAN §9 « Implémenté en P2-06 »,
  compte rendu `docs/sessions/2026-12-10_shades-P2-06-memoire-structuree.md`) :
  table `shade_memories` (colonnes de §9.2), `shade_memory_scopes`, actions
  `memory.remember` / `forget` (LOW) et `memory.list` (READ), rappel borné
  dans la part `memory_tokens` du contexte (`store.recall`), effacement branché
  sur `privacy.erase_my_data` (`register_eraser("memory")`).
- **Relations légères** : catégorie `relation` des notes de membre (déjà
  permise, `schema.CATEGORIES_BY_LEVEL["member"]`), clé stable (ex.
  `relation_with_shade`) : une note par clé et par sujet, la réécrire la met
  à jour. Ne jamais stocker un jugement sur le membre (« pénible ») : les
  filtres d'accusation ne le voient pas toujours, la fiche de personnalité
  doit le dire.
- Le bloc `MEMORY` du prompt (`shades/prompt.py::context_text`) est dans la
  couche 4 (non stable) : ne pas y mettre la fiche.
