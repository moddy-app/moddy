# P2-07 — Recherche dans les messages du serveur

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P1-07
> et P1-08.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Quand elle ne sait pas, la shade **cherche** dans les messages du serveur
(« tu te souviens du tournoi de la semaine dernière ? »), avec des résultats
filtrés aux salons que le demandeur peut lire **et** dont le public inclut
celui du salon où elle répond.

## 2. Prérequis

Partie 1 terminée.

## 3. À lire

- **Plan** : **§9.5 en entier**, §8.8 (confidentialité), §8.4 b (résultats =
  contenu non fiable), §5.3 (« la recherche est un appel à Discord, pas au
  gateway »), CR-02.
- **Guides** : `docs/guides/DISCORD_PERMISSIONS.md`, `docs/guides/ACTIONS.md`,
  `docs/integration/REDIS_COMMUNICATION.md`.
- **Code** : `modules/bot_customization.py` (exemple d'appel HTTP brut de
  l'API Discord avec discord.py), `shades/confidentiality.py`,
  `shades/provenance.py`.

## 4. Périmètre

**Inclus** : action `server.search_messages` (`READ`) ; client HTTP brut de
l'endpoint *Search Guild Messages* ; filtrage des résultats ; cache court et
quota par serveur ; gestion de la réponse `202` (index pas prêt).

**Exclus** : transformation automatique des résultats en notes (possible via
P2-06, la shade le propose).

## 5. Travail détaillé

- **Vérifier d'abord** sur la documentation officielle de Discord le statut
  de l'endpoint (`GET /guilds/{guild.id}/messages/search`) : aperçu, ouvert
  aux bots ou non, limites de débit. Le plan dit que ce n'est **pas vérifié**.
  Si l'endpoint n'est pas utilisable en production : arrêter la session,
  documenter dans le compte rendu et dans §19, et proposer une alternative
  (ex. recherche limitée à l'anneau et à la mémoire).
- Paramètres : mots-clés, auteur, salon, période ; quelques résultats,
  résumés pour le modèle (pas de messages entiers).
- Filtrage : salons lisibles par **le demandeur**, puis inclusion du public
  (§8.8), salons aveugles exclus, membres ayant refusé exclus ; en initiative,
  seulement les salons visibles par `@everyone`.
- Résultats étiquetés « non fiables » (P1-06).
- Cache Redis court par requête normalisée ; quota par serveur
  (`QuotaTarget.guild(..., "shades_search")` ou équivalent).

## 6. Tests

Filtrage (demandeur sans accès, public non inclus, aveugle, opt-out,
initiative) ; `202` ; erreurs HTTP ; cache ; quota ; résultats non fiables
(un message piégé dans les résultats ne déclenche rien).

## 7. Critères de « terminé »

- [ ] La shade retrouve une info ancienne sans jamais exposer un salon
      privé.
- [ ] Statut de l'endpoint vérifié et documenté.
- [ ] Tests verts.

## 8. Documentation

`docs/guides/ACTIONS.md` ; `CLAUDE.md` ; `PLAN.md` §9.5 (statut réel de
l'endpoint) ; compte rendu + tableau.

## 9. Passation

Limites de débit constatées ; coût ; utilité réelle sur les serveurs de test.
