# P2-06 — Mémoire structurée

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P1-04,
> P1-07 et P1-08.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

La shade se souvient de ce qui compte (préférences d'un membre, faits du
serveur, sujet d'un salon), sous forme de **notes JSON typées**, avec des
portées choisies par le membre, filtrées par la confidentialité **avant** le
prompt, protégées contre l'empoisonnement, visibles et effaçables.

## 2. Prérequis

Partie 1 terminée.

## 3. À lire

- **Plan** : **§9.1 à §9.4**, §8.4 h (empoisonnement), §8.8 (notes : public
  d'origine recalculé à l'usage), §9.7 (effacement : inclure la mémoire),
  §4.6 (extraction **quand la conversation s'endort**, un appel groupé),
  §14.2 (consolidation de nuit par lot), §5.1 couche 4, §12 (`memory`),
  RL-05, RL-16.
- **Guides** : `docs/infra/DATABASE.md`, `docs/infra/API_GATEWAY.md`
  (embeddings), `docs/guides/PERSISTENT_VIEWS.md`, `docs/guides/COMPONENTS_V2.md`,
  `docs/guides/COMMANDS.md`, `docs/guides/COMMAND_LOCALIZATION.md`.
- **Code** : `automod/precedents.py` + `db/repositories/precedents.py`
  (embeddings stockés et recherche : même principe), `gateway/clients/ai.py`
  (`embed`), `shades/context.py` (part « mémoire » réservée),
  `shades/privacy.py`, `shades/confidentiality.py`, `cogs/preferences.py`.

## 4. Périmètre

**Inclus** : `shades/memory/schema.py`, `scopes.py`, `retrieve.py` ;
table `shade_memories` (colonnes de §9.2, pas de JSONB fourre-tout) ;
actions natives `memory.remember`, `memory.forget`, `memory.list` ;
extraction à l'endormissement ; consolidation de nuit (boucle) ; portée dans
`/preferences` ; `/shades memory` (voir, supprimer, exporter en JSON) ; purge
admin dans `/config` ; clé `memory` (dont `export_cap`) ; effacement (§9.7)
étendu à la mémoire.

**Exclus** : mémoire « shade » partagée entre serveurs tant que les shades
personnalisées multi-serveurs n'existent pas (P2-09) — prévoir le niveau
`shade` dans le schéma.

## 5. Travail détaillé

- Écriture **par action** seulement ; le modèle propose une note typée, le
  code valide : clé normalisée, valeur courte, catégorie autorisée, **une note
  par clé et par sujet** (mise à jour), plafonds par sujet.
- **Catégories sensibles interdites** (santé, religion, orientation,
  opinions politiques, banque…) filtrées avant écriture.
- **Empoisonnement** : un membre ne fait mémoriser que des choses **sur
  lui-même** ; valeur qui ressemble à une instruction rejetée ; modération à
  l'écriture ; notes de serveur écrites seulement par des admins ou depuis des
  sources fiables (annonces, règles).
- **Portées** : `origin_guild` / `same_shade` / `all_shades`, minimum avec le
  plafond du serveur ; note née dans un salon non public → ne quitte jamais son
  serveur ; public d'origine **recalculé à l'usage** (permissions changeantes).
- **Récupération** : embeddings via le gateway (cache par empreinte), quelques
  notes seulement, dans la part de contexte réservée ; jamais pour un membre
  ayant refusé (P1-07).
- **Extraction** : quand une conversation s'endort (P1-04), un appel groupé
  rôle `memory_extract` (petit modèle, consigne en anglais, sortie JSON
  validée). **Consolidation** de nuit par lot (`@tasks.loop`, itérations
  protégées).
- Expiration des notes (membre parti, délai).

## 6. Tests

Validation du schéma ; catégories interdites ; « retiens que X est un voleur »
refusé ; instruction déguisée refusée ; portées et plafond serveur ; note de
salon privé jamais exportée ; recalcul de visibilité ; récupération bornée ;
extraction (LLM simulé) ; effacement complet ; export JSON ; vues persistantes
et commandes localisées.

## 7. Critères de « terminé »

- [ ] « Retiens que je joue à Valorant » puis, plus tard, la shade s'en
      souvient sur ce serveur (et ailleurs selon la portée).
- [ ] Le membre voit, supprime et exporte ses notes ; l'effacement total les
      inclut.
- [ ] Aucune note n'atteint un public qui n'y avait pas accès.
- [ ] Tests et `make eval-shades` (cas mémoire ajoutés) verts.

## 8. Documentation

`CLAUDE.md` ; `docs/infra/DATABASE.md` ; `docs/integration/SHADES_INTEGRATION.md`
(mémoire visible / purgeable côté dashboard) ; `PLAN.md` §9 si écart ;
compte rendu + tableau.

## 9. Passation

Volume moyen de notes par membre / serveur, coût de l'extraction, pistes de
réglage.
