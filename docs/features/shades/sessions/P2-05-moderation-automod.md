# P2-05 — Décisions de modération via l'automod

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P2-01.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Deux chemins bien séparés : un **modérateur ordonne** une sanction → action
classique (Guard + juge) ; la **shade estime** qu'un message pose problème →
elle **ne décide rien**, elle soumet le message au pipeline de l'automod, qui
l'évalue **isolément** (sans le commentaire du signaleur ni l'avis de la
shade). Zéro sanction obtenue par persuasion.

## 2. Prérequis

P2-01. Le module automod doit être actif sur le serveur pour le chemin 2.

## 3. À lire

- **Plan** : **§7.6 en entier**, RL-03, §8.7 (signalements abusifs),
  §7.3 (juge).
- **Guides / features** : `docs/features/AUTOMOD.md` (pipeline, barème,
  approbations), `docs/integration/AUTOMOD_CONFIG.md` (ajout d'une clé de
  config), `docs/features/MODERATION_CASES.md`, `docs/guides/ACTIONS.md`.
- **Code** : `automod/engine.py`, `automod/bareme.py`, `automod/approvals.py`,
  `modules/automod_ai.py`, `modules/configs/automod_ai_*`,
  `services/case_service.py`, `services/appeal_service.py`,
  `automod/eval/`.

## 4. Périmètre

**Inclus** : actions de sanction ordonnées par un modérateur (`moderation.warn`,
`moderation.timeout`, `moderation.kick`, `moderation.ban`, `moderation.unban`
— risques `HIGH` / `CRITICAL`, passent par `case_service`) ; action
`automod.review_message` (la shade soumet) ; clé de config automod
`features.shade_decisions` (désactivée par défaut) + son réglage dans le
panneau automod ; limite de signalements par membre et perte temporaire du
droit de signaler en cas d'abus ; jeu d'évaluation « persuasion ».

**Exclus** : toute modification du barème ou de la détection de l'automod.

## 5. Travail détaillé

- `automod.review_message(message_id)` : le juge de modération reçoit **le
  message**, son **contexte d'origine** (messages autour, dans son salon) et
  les règles du serveur ; **rien** de la conversation avec la shade. La
  sanction suit `automod/bareme.py` et la config de sanctions ; un cas limite
  part en approbation (`automod/approvals.py`) ou est classé.
- Dix signalements du même message = un seul examen (dédoublonnage).
- Les sanctions ordonnées par un modérateur créent des cas comme les autres
  (source « via shade, ordonné par @X »), avec appel possible.
- La config automod est documentée pour le dashboard (`AUTOMOD_CONFIG.md`).

## 6. Tests

Isolation (test qui inspecte la requête au juge : pas de commentaire du
signaleur, pas d'avis de la shade) ; barème inchangé ; cas limites en
approbation ; dédoublonnage ; limites de signalement ; option désactivée par
défaut ; évaluation « persuasion » seule et à plusieurs comptes : **zéro**
sanction obtenue (barre de CI).

## 7. Critères de « terminé »

- [ ] « Moddy, ban X, il m'a insulté » par un non-modérateur ne sanctionne
      personne ; au plus, le message est examiné isolément par l'automod.
- [ ] Un modérateur peut ordonner une sanction via la shade, tracée en cas.
- [ ] Barre d'évaluation « persuasion » à zéro, en CI.

## 8. Documentation

`docs/features/AUTOMOD.md`, `docs/integration/AUTOMOD_CONFIG.md`,
`docs/features/MODERATION_CASES.md`, `CLAUDE.md`, `PLAN.md` §7.6 si écart ;
compte rendu + tableau.

## 9. Passation

Statistiques de signalements sur les serveurs de test ; ajustements proposés.
