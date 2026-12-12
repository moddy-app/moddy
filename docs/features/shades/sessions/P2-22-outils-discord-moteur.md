# P2-22 — Outils Discord manquants et réglages du moteur

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), [`docs/guides/ACTIONS.md`](../../../guides/ACTIONS.md),
> [`docs/guides/DISCORD_PERMISSIONS.md`](../../../guides/DISCORD_PERMISSIONS.md),
> et le compte rendu de P2-04 (actions serveur).
>
> Modèle : **Opus**. Origine : comparaison avec l'ancien bot « Soya »
> (`kymrapro-del/soya`, `ai/brain/`), qui offrait 64 outils Discord à son
> modèle. On en reprend les **besoins**, jamais le code ni ses raccourcis
> (pas d'appel d'API générique, pas de « nuke », pas de DM direct, pas de
> sanction décidée par une regex).

## 1. Objectif

Une shade sait faire les gestes de modération et de gestion courants qui lui
manquaient encore, toujours à travers le runner (Guard, politique, juge,
confirmation, audit, annulation quand elle a un sens). Et deux réglages du
moteur évitent des tours inutiles ou ratés.

## 2. Prérequis

P2-01 (juge, confirmation), P2-04 (actions serveur, `actions.undo`).

## 3. À lire

- Code : `services/server_actions.py` (déclarations, règles tenues par le
  code), `services/server_actions_impl.py` (helpers `_require`, `_above`,
  `_held_check`, `_moderated`, snapshots), `actions/registry.py`
  (`select_relevant`), `services/shades_service.py` (`_Tooling.build`),
  `shades/brain.py` (`_without_leak`), `shades/leak.py`.
- Tests : `tests/actions/server_fakes.py`, `tests/actions/test_server_actions.py`.

## 4. Périmètre

**Inclus — actions** (nouveau fichier `services/server_actions_extra.py`,
handlers dans `services/server_actions_extra_impl.py`, paramètres dans
`services/server_action_extra_params.py`, tous chargés au premier usage) :

| Action | Risque | Inverse |
|---|---|---|
| `messages.purge` (jusqu'à 100 messages de moins de 14 jours, filtre par auteur / texte, jamais les épinglés sauf demande) | HIGH | — (des messages supprimés ne reviennent pas) |
| `channels.lock` / `channels.unlock` (@everyone ne peut plus écrire, fils compris) | HIGH | l'un l'autre |
| `server.pause_invites` / `server.resume_invites` (pause native Discord des invitations, et des MP entre membres si demandé, 24 h au plus) | HIGH | l'un l'autre |
| `members.set_nickname` (pseudo modéré ; vide = retour au nom) | MEDIUM | `members.revert_nickname` |
| `voice.move` / `voice.disconnect` | MEDIUM | — |
| `threads.create` (nom modéré, depuis un message ou non) | LOW | — |
| `invites.create` (durée 24 h par défaut, 7 jours au plus) | LOW | — |
| `blocked_words.add` / `blocked_words.remove` / `blocked_words.list` (une règle AutoMod native Discord tenue par Moddy) | MEDIUM / MEDIUM / READ | l'un l'autre |

**Inclus — moteur** :
- Un message qui n'est qu'un salut, un appel par le nom, un merci ou des
  emojis n'offre **aucun outil** au modèle (`shades/bare.py`, 5 langues).
  « oui », « ok », « vas-y » ne sont **pas** des saluts : ce sont des
  réponses à une question de la shade.
- Un appel d'outil écrit **dans le texte** (JSON `{"name": …, "arguments": …}`,
  `<tool_call>`, `<function_calls>`) n'est jamais envoyé : le modèle est relancé
  une fois **avec ses outils** et une note qui lui dit de passer par l'appel
  d'outil.

**Exclu** : création d'emoji (image à télécharger et à vérifier), construction
d'un serveur entier en un lot (sera un plan multi-étapes, à part), présence
vocale de la shade.

## 5. Règles

- Permissions vérifiées **là où Discord les vérifie** (salon ou serveur).
- RL-02 : `channels.lock` ne s'applique qu'à un salon où la personne qui
  demande a elle-même `manage_roles` ; `server.pause_invites` demande
  `manage_guild` à la personne et au bot.
- Hiérarchie : `members.set_nickname`, `voice.move`, `voice.disconnect`
  passent par `targets` (la personne et le bot au-dessus de la cible ; le
  propriétaire n'est jamais visé).
- Textes écrits par la shade (pseudo, nom de fil, mots bloqués) passent par
  la modération de sortie ; les mots bloqués sont bornés (60 caractères,
  1 000 par règle, règle de Discord).
- `messages.purge` ne garde **aucun contenu** dans son snapshot (vie privée) :
  seulement le nombre de messages par auteur.

## 6. Tests

Chaque action par le runner, comme en production : déclaration (risque,
inverse, surfaces), droits où Discord les vérifie, hiérarchie, inverse,
refus Discord après un pré-contrôle réussi, textes dans les 5 langues ; le
salut sans outils ; l'appel d'outil écrit en texte relancé avec les outils.

## 7. Checklist de fin

- [ ] `pytest` complet vert, budget RAM d'import respecté
- [ ] `ACTIONS.md`, `SHADES.md`, `CLAUDE.md`, `TEST_REQUESTS.md` à jour
- [ ] Compte rendu dans `docs/sessions/` avec « API exposée »
- [ ] Tableau des sessions du README à jour
