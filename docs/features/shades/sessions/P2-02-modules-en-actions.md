# P2-02 — Modules en actions (1re vague)

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P1-08
> et P2-01.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Les premiers modules sont utilisables **à l'identique** par un humain et par
une shade : **rappels, transcription, traduction, tickets** deviennent des
actions déclarées une fois ; leurs commandes slash et boutons deviennent des
adaptateurs fins vers le runner, **sans changement de comportement** pour les
humains.

## 2. Prérequis

P2-01 (juge, politique, délégation).

## 3. À lire

- **Plan** : **§6.2** (exemple `tickets.open`), **§6.5** (méthode de
  migration, ordre), §6.4, §7.2, §8.8 (`sensitivity` des lectures).
- **Guides** : `docs/guides/ACTIONS.md`, `docs/guides/COMMANDS.md`,
  `docs/features/TICKETS.md`, `docs/features/VOICE_TRANSCRIPTION.md`,
  `docs/features/TRANSLATE_BUTTON.md`, `docs/guides/ERROR_HANDLING.md`,
  `docs/guides/PERSISTENT_VIEWS.md`.
- **Code** : `cogs/reminder.py`, `db/repositories/reminders.py` ;
  `cogs/voice_transcription.py`, `services/transcription_service.py` ;
  `cogs/translate.py`, `services/translate_button_service.py` ;
  `cogs/tickets.py`, `services/ticket_service.py`, `utils/ticket_views.py` ;
  tests existants de ces fonctionnalités.

## 4. Périmètre

**Inclus** — actions (risques indicatifs, à confirmer en lisant le code) :
- `reminders.create` / `reminders.list` / `reminders.delete` (`LOW`, pour le
  demandeur seulement) ;
- `transcription.transcribe` (`LOW`, un message vocal désigné ; respecte le
  coût et les règles du module) ;
- `translate.message` / `translate.text` (`LOW`, via le gateway DeepL) ;
- `tickets.open` (`MEDIUM`), `tickets.close`, `tickets.add_participant`,
  `tickets.claim` (risques selon effets ; `sensitivity` pour les lectures de
  tickets).
- Branchement des commandes / boutons existants sur `run_from_interaction`.
- Test « chaque commande migrée passe par le runner ».

**Exclus** : configuration des modules (P2-03) ; OCR, outils et le reste
(vagues suivantes, à planifier dans le compte rendu) ; vocaux perçus à la
demande (P2-21 : ici seulement l'action explicite).

## 5. Travail détaillé

Pour chaque module, suivre §6.5 : extraire la logique vers le service si ce
n'est pas déjà fait, écrire le modèle Pydantic des paramètres (descriptions
claires : elles deviennent la doc vue par le modèle), déclarer l'action à côté
du service, brancher le slash et les boutons, garder les vues persistantes et
les `custom_id` **inchangés** (pas de casse des boutons déjà postés).
Conserver les règles propres à chaque module (quotas de transcription,
langues de traduction, permissions des catégories de tickets, notifications).
Les textes d'i18n existants sont réutilisés ; `describe_key` ajoutées dans
les 5 locales.

## 6. Tests

Pour chaque action : droits et résultat **identiques** quelle que soit la
surface (slash vs shade) ; refus Discord jamais annoncé comme réussi ;
`sensitivity` respectée ; les tests existants des quatre fonctionnalités
passent **sans modification** (sinon justifier) ; test global de migration.

## 7. Critères de « terminé »

- [ ] « Moddy, rappelle-moi demain à 9 h d'appeler Paul », « traduis ça en
      anglais », « ouvre-moi un ticket » fonctionnent via la shade.
- [ ] Les commandes humaines se comportent exactement comme avant.
- [ ] `python3 -m pytest -q` et `tests/test_persistent_views.py` verts.

## 8. Documentation

`CLAUDE.md` (lignes des cogs / services concernés) ; docs de chaque
fonctionnalité (section « Actions ») ; `docs/guides/ACTIONS.md` (exemples
réels) ; `PLAN.md` §6.5 (avancement de la migration) ; compte rendu + tableau.

## 9. Passation

Liste des modules restants à migrer, par ordre, avec les difficultés
repérées.

## 10. Précisions (ajoutées par P2-01)

- **Ce qui existe** (P2-01, `docs/guides/ACTIONS.md` § Policy / judge /
  pending) : une action d'écriture d'une shade à `HIGH`+ passe par
  `policy.take_sensitive_slot` (5 par membre / 10 min) puis le juge isolé ;
  la confirmation dépend du mode du serveur ; un refus `member_perms` devient
  une demande d'autorisation. Rien à brancher : déclarer `risk`,
  `member_perms`, `targets` exacts suffit, le runner fait le reste.
- **Toujours confirmer** : `@action(..., always_confirm=True)` (confirmation
  quel que soit le mode du serveur ; jamais pour un humain en slash). Le
  faire pour toute action irréversible.
- **Au nom de qui** : après une approbation, le handler s'exécute avec
  `ctx.actor` = l'**approbateur** et `ctx.requested_by` = le demandeur.
  Passer `reason=runner.audit_reason(ctx)` à chaque appel Discord (« Requested
  by A, approved by B, via moddy », ids seulement).
- **Proposé sans les droits** : `registry.available_for` offre aussi au
  modèle une action que le demandeur ne peut pas faire si la délégation
  l'autorise (le runner créera la demande). La `describe_key` doit donc être
  claire même pour un membre sans droits.
- **Tests** : `tests/actions/test_judge_confirmation_delegation.py` montre
  comment scripter le juge (`FakeLLM`) et cliquer une carte ;
  `shades/eval/actions.py` + `shades/eval/cases/judge.jsonl` comment écrire un
  cas d'évaluation sur une action `HIGH` (`setup.members`, `judge_script`).
- **Slash inchangé** : un humain en slash ou bouton ne voit ni juge ni
  confirmation ; seul le chemin `shade` est contrôlé. Les modules convertis
  gardent donc exactement leur comportement actuel.
