# 2026-12-11 — Shades P2-20 : archivage Discord des conversations

Branche `shades`. Brief : `docs/features/shades/sessions/P2-20-archivage-discord.md`.
Modèle utilisé : **Opus 5.5 (session de nuit, sous-agent)** (le brief prévoyait Sonnet).

## Ce qui a été fait

- **Archivage avant suppression** (`shades/archive.py`, nouveau, importé à
  l'usage seulement). La boucle de rétention horaire de P1-07 devient :
  archiver, vérifier l'envoi, supprimer.
  - Tours dus : non signalés expirés, et signalés plus vieux que
    `SHADES_FLAGGED_RETENTION_DAYS`. Un tour signalé n'est donc archivé
    qu'une fois que l'équipe a eu son délai pour le traiter.
  - Les tours sont groupés par conversation, puis par type (celui du premier
    tour). On en fait des fichiers JSON compressés (`utils/compression.py`) de
    8 Mio au plus, jamais coupés au milieu d'une conversation.
  - Un fichier = un message posté par le webhook du type.
  - L'index est écrit, puis les tours sont supprimés.
  - Si l'envoi échoue, rien n'est supprimé et le passage suivant réessaie.
    Si l'index échoue, le message est retiré et les tours sont gardés.
  - Plafond de 72 h après la date où le tour est devenu dû. Au-delà, il est
    supprimé sans archive et l'équipe reçoit une alerte `shades_errors`
    (comptes seulement).
- **Table `shade_archive_index`** (`db/base.py`). Une ligne par (membre,
  conversation, message d'archive), plus une ligne repère `user_id = 0`.
  Sept méthodes ont été ajoutées à `db/repositories/shades.py` (voir « API
  exposée »).
- **Effacement** (`privacy.register_eraser("archives", ...)`, à côté de
  `memory` et `telemetry`). Pour chaque message indexé pour le membre :
  1. télécharger et décompresser le fichier ;
  2. retirer les **tours entiers** où le membre est demandeur ou participant ;
  3. recompresser et republier ;
  4. basculer **toutes** les lignes d'index de l'ancien message (en une
     transaction) ;
  5. supprimer l'ancien message.

  Un fichier vide est supprimé sans être republié. Un échec rend l'effacement
  « incomplet » (`EraseResult.complete = False`), et l'index pointe toujours
  vers le message.
- **Rétention des archives** (ajout au plus restrictif) :
  `SHADES_ARCHIVE_RETENTION_DAYS` (180 j par défaut, 0 = garder).
- `shades/retention.py` : `sweep(repo, bot=None)`. Avec un bot et au moins un
  `SHADES_ARCHIVE_WEBHOOK_*` défini, le pas « turns » archive. Sinon, la
  suppression de la partie 1 reste inchangée. `cogs/shades.py` passe le bot.

**Coupé tant que l'équipe ne fournit pas les salons** : aucun webhook défini
= archivage désactivé, la boucle supprime comme avant. Rien ne change hors des
serveurs Shades : la boucle de rétention est celle du cog Shades, et
l'eraser ne s'exécute qu'à la demande du membre.

## Fichiers

- Nouveaux :
  - `shades/archive.py` ;
  - `tests/shades/test_archive.py` (20 tests) ;
  - ce compte rendu.
- Modifiés :
  - `db/base.py`, `db/repositories/shades.py` ;
  - `shades/retention.py`, `shades/privacy.py`, `cogs/shades.py` ;
  - `tests/shades/test_privacy.py` : l'ensemble des erasers attendus inclut
    `archives`, comme `telemetry` avant lui.
- Docs :
  - `CLAUDE.md`, `PLAN.md` (§9.6, §19 q41) ;
  - `docs/infra/DATABASE.md`, `docs/infra/RAILWAY.md`,
    `docs/infra/TECHNICAL_LOGS.md` ;
  - `docs/integration/SHADES_INTEGRATION.md` ;
  - `docs/features/shades/README.md` (tableau) ;
  - brief P2-20 (§7 coché), brief P2-21 (Précisions).

## Décisions (au plus restrictif, détail en PLAN §19 question 41)

- **Tours entiers retirés** d'une archive à l'effacement, comme en base
  (P1-07). Un prompt réécrit pourrait garder une trace du membre.
- **Tours signalés** : archivés à la fin de `SHADES_FLAGGED_RETENTION_DAYS`,
  car aucun état « traité » n'existe dans le code.
- **Archives limitées dans le temps** : 180 j. La fiche ne fixait pas de
  durée ; c'est à valider juridiquement.
- **Le refus d'être lu ne touche pas les archives** : il n'efface rien en base
  non plus. Seul `erase_my_data` les atteint.
- **Type d'une conversation** = celui de son premier tour. Un type sans
  webhook (et sans `..._DEFAULT`) est supprimé sans archive.
- **Conversation trop grosse** (> 8 Mio compressée seule) : supprimée tout de
  suite avec une alerte, car elle ne serait jamais archivable et ne doit pas
  être coupée.
- **Contenu archivé** :
  - identifiants, `kind`, `outcome`, `model`, `prompt_version`,
    `flagged` / `flag_reason`, date ;
  - entrée réellement reçue, sortie, verdicts ;
  - jamais les actions, le coût ni les jetons.
- **Courses** :
  - Un verrou par message empêche que deux effacements sur un même fichier
    le republient chacun.
  - L'effacement relit l'index (5 tours au plus) jusqu'à ce qu'il soit
    propre. Le test concurrent a trouvé ce cas : un autre effacement avait
    déplacé le fichier vers un nouveau message.
  - Un tour effacé pendant l'envoi (`delete_turns` renvoie moins d'ids) est
    retiré du fichier aussitôt.
  - Les verrous sont par processus : la boucle et `/preferences` tournent
    dans le processus Moddy.
- **Transport** : `discord.Webhook` + `aiohttp`, comme `utils/tech_logger.py`,
  pas le gateway. Le gateway sert aux fournisseurs externes ; Discord n'en
  est pas un. Une session HTTP est ouverte par passage, puis fermée.
- **Estimation de taille** : zlib niveau 1 par conversation (une
  surestimation), puis compression réelle du fichier. Si le fichier dépasse
  quand même, il est coupé en deux, toujours entre deux conversations. La
  compression tourne dans `asyncio.to_thread`.
- **Lots** : au plus 200 conversations / 2000 tours par lot, 5 lots par
  passage. Une conversation peut-être coupée par la `LIMIT` est remise au
  passage suivant. Un échec arrête le passage, sans boucle serrée.

## Écarts au plan

- Ajout de `SHADES_ARCHIVE_RETENTION_DAYS` (non prévu).
- La ligne repère `user_id = 0` sert à la rétention des archives ; l'index a
  aussi `kind` et `guild_id` en plus des colonnes du brief.
- « Un fichier par type et par passage » devient « par type et par lot » (au
  plus 5 lots par passage) pour borner la RAM.

## Problèmes connus

- Si `delete_turns` échoue après un envoi et un index réussis (base tombée
  entre les deux), le passage suivant archive les mêmes tours une seconde
  fois. Les deux messages sont indexés, donc l'effacement couvre les deux.
- Si l'ancien message ne peut pas être supprimé après une republication, ses
  lignes d'index sont remises et l'effacement est « incomplet ». Un nouvel
  essai le supprime, mais peut republier une copie de plus.
- Rien n'a été testé sur un vrai webhook Discord : `wait=True`,
  `fetch_message`, le téléchargement de la pièce jointe et la limite de
  taille réelle du salon. Le SQL réel n'a pas été testé non plus (il faut
  `SHADES_TEST_DATABASE_URL`).
- Le test `tests/actions/test_automod_review.py::test_the_decision_model_reads_the_message_never_the_report`
  a échoué une fois sur trois passages complets. Il passe seul et au passage
  suivant ; il est instable et sans lien avec cette session.

## Critères de « terminé » (§7)

- [x] Les conversations expirées sont archivées puis supprimées de la base :
  - `test_archive_then_delete_and_index` ;
  - `test_send_failure_deletes_nothing_and_retries_next_pass` ;
  - `test_cap_deletes_without_archive_and_alerts` ;
  - `test_sweep_archives_only_when_a_webhook_is_set`.
- [x] Une demande d'effacement atteint aussi les archives :
  - `test_erasure_rewrites_the_archive_and_moves_every_index_row` ;
  - `test_erasure_deletes_a_file_left_empty` ;
  - `test_concurrent_erasures_on_one_file_keep_nobody` ;
  - `test_erase_my_data_reaches_the_archives` ;
  - `test_erased_while_in_flight_is_taken_out_of_the_file`.
- [x] Tests verts. Suite complète : **6160 passés, 2 ignorés, 1 échec**, le
  test déjà en échec avant cette session
  (`tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`).
  Tests ajoutés : 20 (`tests/shades/test_archive.py`).
- RAM d'import : **15905 Kio** (15898 avant) sur 16384. `shades.archive`
  n'est jamais importé au démarrage :
  `test_archive_is_not_imported_by_the_light_modules`.

## API exposée

- `shades/archive.py` (lazy) :
  - `archive_due(bot, repo, *, flagged_age_days, transport=None) -> ArchiveResult` ;
    `ArchiveResult` a les champs `archived`, `files`, `failed`, `unarchived`,
    `oversize`, `overdue`, `expired_messages`, `errors`, `removed`, et
    `as_dict()` ;
  - `erase_user(bot, user_id, *, transport=None) -> {"archives_rewritten", "archives_deleted"}` :
    lève une exception si un message n'a pas pu être traité ;
  - `rewrite(repo, transport, *, message_id, kind, drop) -> "unchanged"|"rewritten"|"deleted"|"gone"` ;
  - fonctions pures : `entry(turn)`, `group(turns)`,
    `pack(kind, convs, max_bytes) -> (files, oversize)`, `strip(doc, drop)`,
    `index_rows(convs, *, message_id, channel_id, kind, archived_at=None)`,
    `turn_users(item)`, `conversation_users(conv)`, `filename(kind, codec, n)`,
    `codec_of(name)` ;
  - config : `webhook_urls()`, `enabled()`, `retention_days()` ; constantes
    `MAX_FILE_BYTES` (8 Mio), `CAP_HOURS` (72), `KINDS` ;
  - transport : interface `has(kind)`, `send(kind, name, payload) -> (message_id, channel_id)`,
    `fetch(kind, message_id) -> (filename, bytes)` (lève `GoneError`),
    `delete(kind, message_id)` (NotFound = succès). L'implémentation réelle
    est `WebhookTransport`.
- `shades/retention.py` :
  - `sweep(repo, bot=None)` ; `SweepResult.archive` (dict, hors `as_dict()`) ;
  - `archive_configured()`.
- `db/repositories/shades.py` :
  - `archivable_turns(*, flagged_age_days, conversations=200, limit=2000)` ;
  - `delete_turns(ids) -> list[int]` ;
  - `delete_overdue_turns(*, flagged_age_days, cap_hours, limit)` ;
  - `add_archive_index(rows)`, `archive_messages_for_user(user_id)`,
    `archive_index_for_message(message_id)`,
    `replace_archive_message(old_message_id, rows=())`,
    `expired_archive_messages(max_age_days, limit)`.
- Table `shade_archive_index` : `id`, `user_id` (0 = repère), `message_id`,
  `channel_id`, `kind`, `conversation_id`, `guild_id`, `archived_at`.
- Réglages :
  - `SHADES_ARCHIVE_WEBHOOK_REPLY|INITIATIVE|WAKEUP|EVENT|TRIGGER`,
    `SHADES_ARCHIVE_WEBHOOK_DEFAULT` (aucun = coupé) ;
  - `SHADES_ARCHIVE_RETENTION_DAYS` (180).
- Format de fichier : `shades-<kind>-<YYYYmmdd-HHMMSS>-<n>.json.<zstd|zlib>` ;
  le codec est lu dans l'extension.
- Pas de clé Redis.
- Pièges :
  - Ce qui entre dans `input_data` finit dans l'archive.
  - Un auteur absent de `participants` n'est pas indexé, donc pas effaçable
    dans les archives.
  - Ne jamais éditer ni reposter un message d'archive à la main.

## Passation (§9)

- **Volume par jour** : un tour fait de l'ordre de 5 à 30 Kio de JSON (prompt
  compris), soit environ 1 à 4 Kio compressé en zstd 19. À 10 000 tours par
  jour, cela fait environ 10 à 40 Mio par jour, soit au plus 5 fichiers par
  type et par passage horaire. Chiffres estimés, à mesurer.
- **Coût d'un effacement dans les archives** : pour chaque message où le
  membre apparaît, un téléchargement, une décompression, une recompression
  (zstd 19, dans un thread) et deux appels webhook. C'est environ 1 à 3 s
  par fichier de 8 Mio, et cela borne les effacements longs.

## Suites (équipe)

- Créer les salons d'archives privés, un webhook par type (ou un seul
  `..._DEFAULT`), et les mettre sur Railway.
- Valider la question 41 du PLAN §19 (durée de 180 j, tours entiers, tours
  signalés).
- Aucune icône n'est nécessaire (pas d'interface).
