# P2-15 — Compétences (skills)

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P1-05
> et P1-08.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

La shade a du **savoir-faire chargé à la demande** : un index court dans le
prompt, et une action `skills.read(name)` pour lire une compétence complète
quand la situation se présente — compétences communes écrites par l'équipe
Moddy, et compétences propres au serveur écrites par ses admins.

## 2. Prérequis

Partie 1 terminée.

## 3. À lire

- **Plan** : **§5.5 en entier**, §5.1 (couche 2 : les compétences communes
  ont le niveau des règles Moddy ; tout ce qui vient de nous est en anglais),
  §8.3 (contenu écrit par un admin = donnée, modéré), §8.8 (`audience: staff`),
  §14.2 (embeddings mis en cache), §13 (`shade_skills`).
- **Code** : `shades/prompt.py`, `shades/gate.py`, `actions/`,
  `gateway/clients/ai.py` (`embed`), `automod/precedents.py` (embeddings
  stockés).

## 4. Périmètre

**Inclus** : `shades/skills.py` (index, lecture, suggestion) ;
`shades/skills/*.md` (compétences communes **en anglais**, en-tête `name`,
`description`, `when`, `audience`, `language`) — premier lot : construire un
bon serveur, réagir à un raid, calmer une dispute, accueillir quelqu'un de
perdu, membre en détresse, organiser un événement, choisir et configurer les
modules Moddy, rédiger des règles ; synchronisation en base au démarrage ;
table `shade_skills` ; compétences du serveur dans `/config` (Modal V2,
modérées, limites de nombre et de taille) ; action `skills.read` ; suggestion
par la porte (« compétence probablement utile : *raid* ») via embeddings mis
en cache ; injection directe pour les situations critiques (raid, détresse).

**Exclus** : édition des compétences communes par les serveurs.

## 5. Travail détaillé

- Dans le prompt, seulement l'index (nom + une ligne). Le contenu complet
  n'entre que par `skills.read` ou par injection critique.
- Une compétence du serveur est une **donnée** (même statut que la fiche) :
  elle ne lève aucune règle, elle est délimitée dans le prompt.
- `audience: staff` → lisible seulement dans un salon au public staff.
- **Le bot possède la table et ses migrations** ; le dashboard passe par le
  contrat (`SHADES_INTEGRATION.md`).
- Chaque compétence commune a au moins un cas d'évaluation (la shade la lit
  et s'en sert quand il faut).

## 6. Tests

Synchronisation idempotente ; index ; lecture ; suggestion (embeddings
simulés, cache) ; injection critique ; modération et limites des compétences
du serveur ; confidentialité `audience: staff` ; cas d'évaluation.

## 7. Critères de « terminé »

- [x] Face à un raid simulé, la shade lit la compétence et propose les bonnes
      mesures. (cas `skills-fr-001`, scripté ; à enregistrer en `--live`)
- [x] Un admin ajoute une FAQ en compétence et la shade s'en sert. (cas
      `skills-fr-005` + `tests/shades/test_skills.py`)
- [x] Tests et `make eval-shades` verts.

## 8. Documentation

`CLAUDE.md` (`shades/skills.py`, `shades/skills/`) ; `docs/infra/DATABASE.md` ;
`docs/integration/SHADES_INTEGRATION.md` ; `PLAN.md` §5.5 ; compte rendu +
tableau.

## 9. Passation

Compétences les plus lues ; manques constatés.
