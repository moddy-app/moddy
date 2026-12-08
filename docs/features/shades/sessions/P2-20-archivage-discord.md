# P2-20 — Archivage Discord des conversations

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et le compte rendu de P1-07.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). En cas de blocage sérieux, s'arrêter et le signaler :
> la session sera reprise sur Opus.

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
compressées par conversation (ou par lot) vers des salons de l'équipe
(webhooks configurés par variables d'environnement) ; suppression en base
après confirmation de l'envoi ; extension de `erase_my_data` : supprimer ou
réécrire les messages d'archive concernés ; tours signalés archivés seulement
après traitement.

**Exclus** : notes de mémoire (règles propres, P2-06).

## 5. Travail détaillé

- La boucle de rétention de P1-07 devient : archiver → vérifier l'envoi →
  supprimer. Un échec d'envoi ne supprime rien (on réessaie), avec un plafond
  au-delà duquel on alerte l'équipe et on supprime quand même pour respecter
  la rétention (à décider et documenter : la vie privée prime).
- Contenu archivé : ce que le modèle a réellement reçu + sortie + verdicts,
  jamais plus ; membres ayant refusé d'être lus : rien d'eux n'y est (déjà vrai
  à la source).
- Réécriture d'archive : télécharger, retirer les messages de l'utilisateur,
  republier, supprimer l'ancien message, mettre l'index à jour.
- Taille des fichiers : respecter les limites Discord (découper si besoin).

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
