# P2-20 — Archivage Discord des conversations

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et le compte rendu de P1-07.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Au lieu d'être simplement supprimées, les conversations expirées sont
**archivées dans un serveur Discord réservé à l'équipe** (fichiers compressés,
un salon par type), puis supprimées de la base ; un **index minimal** permet
d'honorer une demande d'effacement en supprimant ou réécrivant les archives
concernées.

## 2. Prérequis

Partie 1 terminée (P1-07 : rétention, effacement).

## 3. À lire

- **Plan** : **§9.6 en entier**, §9.7 (effacement : archives incluses via
  l'index), §13 (`shade_archive_index`), §15.
- **Guides / code** : `docs/features/TICKETS.md` et
  `services/ticket_transcript_service.py` (archivage compressé existant),
  `utils/compression.py`, `utils/tech_logger.py` (envoi de fichiers par
  webhook, `_MAX_FILE_CHARS`), `docs/infra/TECHNICAL_LOGS.md`,
  `shades/privacy.py`, boucle de rétention de P1-07.

## 4. Périmètre

**Inclus** : `shades/archive.py` ; table `shade_archive_index` (utilisateur,
message d'archive, salon, conversation, date) ; envoi des archives
compressées **par lot** vers des salons de l'équipe
(webhooks configurés par variables d'environnement) ; suppression en base
après confirmation de l'envoi ; extension de `erase_my_data` : supprimer ou
réécrire les messages d'archive concernés ; tours signalés archivés seulement
après traitement.

**Exclus** : notes de mémoire (règles propres, P2-06).

## 5. Travail détaillé

- La boucle de rétention de P1-07 devient : archiver → vérifier l'envoi →
  supprimer. Un échec d'envoi ne supprime rien : on réessaie au passage
  suivant de la boucle. **Plafond : 72 heures** après la date d'expiration ;
  au-delà, alerte à l'équipe (`utils/tech_logger.py`) et suppression quand
  même, sans archive (la vie privée prime sur le débogage). Le documenter.
- **Lots** : un fichier par type de conversation et par passage de la boucle,
  qui regroupe plusieurs conversations (JSON, compressé avec
  `utils/compression.py`), **8 Mio au plus** après compression ; au-delà, on
  coupe en plusieurs fichiers, jamais au milieu d'une conversation. Un
  fichier = un message dans le salon d'archives. L'index enregistre une ligne
  par (utilisateur, conversation, message d'archive).
- Contenu archivé : ce que le modèle a réellement reçu + sortie + verdicts,
  jamais plus ; membres ayant refusé d'être lus : rien d'eux n'y est (déjà vrai
  à la source).
- Réécriture d'archive : télécharger le fichier, le décompresser, retirer
  les messages de l'utilisateur dans toutes les conversations du fichier, le
  recompresser, le republier, supprimer l'ancien message, puis mettre à jour
  **toutes** les lignes d'index qui pointaient vers l'ancien message. Si le
  fichier ne contient plus rien d'utile, le supprimer sans le republier.

## 6. Tests

Archivage puis suppression ; échec d'envoi (rien supprimé) ; index rempli ;
effacement → archives supprimées ou réécrites ; limites de taille ; boucle
robuste aux erreurs.

## 7. Critères de « terminé »

- [ ] Les conversations expirées sont archivées puis supprimées de la base.
- [ ] Une demande d'effacement atteint aussi les archives.
- [ ] Tests verts.

## 8. Documentation

`docs/infra/TECHNICAL_LOGS.md` (salons d'archives), `docs/infra/RAILWAY.md`
(webhooks), `docs/infra/DATABASE.md`, `CLAUDE.md`, `PLAN.md` §9.6 ; compte
rendu + tableau.

## 9. Passation

Volume d'archives par jour ; coût de l'effacement dans les archives.

## 10. Précisions (ajoutées par P2-06)

- **Ce qui existe** (`shades/memory/`, PLAN §9 « Implémenté en P2-06 »,
  compte rendu `docs/sessions/2026-12-10_shades-P2-06-memoire-structuree.md`) :
  table `shade_memories` (colonnes de §9.2), `shade_memory_scopes`, actions
  `memory.remember` / `forget` (LOW) et `memory.list` (READ), rappel borné
  dans la part `memory_tokens` du contexte (`store.recall`), effacement branché
  sur `privacy.erase_my_data` (`register_eraser("memory")`).
- **Archives et mémoire** : les notes ne sont pas archivées (exclu par la
  fiche) ; l'effacement des archives doit s'ajouter à côté de l'eraser
  `memory` (`register_eraser("archives", ...)`), sans le remplacer.
- Une note garde `message_id` (le message d'origine) : si l'archive le
  conserve, l'export JSON du membre (`store.export`) pourrait y renvoyer ;
  ne pas exposer l'archive d'un salon privé par ce biais.

## 11. Précisions (ajoutées par P2-16)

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
- Les signalements à l'équipe (`shades/reports.py`) vivent dans Redis 30 jours
  (`shades:teamreport:{id}`, extrait ≤ 200 caractères) : pas de table à
  archiver. Les verdicts des garde-fous d'un tour sont dans
  `shade_turns.verdicts.guard` (`input` / `output` : `attack`, `providers`,
  `effect`, `applied`, `restricted`, jamais le texte).
