# P2-21 — Vocaux à la demande, puis images

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P1-03
> et P2-02.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

La shade comprend les **messages vocaux quand c'est utile** (un vocal qui lui
répond, un vocal dans sa conversation, ou quand on lui demande ce que dit un
vocal), via la transcription existante, **jamais** systématiquement ; puis,
dans un second temps, elle peut **regarder une image** avec son propre budget.

## 2. Prérequis

Partie 1 terminée (P2-02 conseillée : action `transcription.transcribe`).

## 3. À lire

- **Plan** : **§4.1 ter** (ce que la shade perçoit : vocaux à la demande,
  images prévues mais pas analysées au début, vision plus tard avec son propre
  budget), §12 (`voice`), §8.4 b (transcriptions et OCR = contenu non fiable),
  §8.9 (garde-fous sur le contenu tiers si P2-16 est faite), §14.2 (coût).
- **Guides / code** : `docs/features/VOICE_TRANSCRIPTION.md`,
  `services/transcription_service.py`, `docs/features/OCR.md`,
  `services/ocr_service.py`, `gateway/clients/vision.py`,
  `gateway/clients/ai.py` (`vision`), `shades/perception.py` (drapeaux
  `has_voice`, `has_image`).

## 4. Périmètre

**Inclus — étape 1 (vocaux)** : transcription déclenchée uniquement dans les
trois cas du plan ; réglage `voice` (`on_demand` par défaut, `off`) ; quota et
coût suivis ; transcription injectée comme contenu non fiable ; jamais pour
un membre ayant refusé d'être lu.

**Inclus — étape 2 (images)**, seulement après accord de Jules sur le budget :
rôle `vision` dans le catalogue (capacité `vision` requise), budget propre par
serveur, déclenchement seulement quand une image est adressée à la shade ou
qu'on lui demande de la regarder ; OCR existant réutilisé quand il suffit
(texte dans une image) ; modération d'image.

**Exclus** : transcription ou analyse systématique.

## 5. Travail détaillé

- Le cas « vocal dans une conversation en cours » s'appuie sur le
  rattachement de P1-04 (le vocal doit être rattaché à la conversation).
- Les transcriptions et descriptions d'images sont des **données** (étiquetées,
  normalisées, garde-fous) : une image ou un vocal piégé ne donne aucun ordre.
- Coût : les vocaux et images ont leurs compteurs dans les métriques et la
  télémétrie (fonctionnalité `voice` / `vision`).

## 6. Tests

Déclenchement uniquement dans les cas prévus (vocal hors conversation non
transcrit) ; opt-out ; quota ; contenu non fiable ; étape 2 : budget,
capacité du modèle, OCR réutilisé.

## 7. Critères de « terminé »

- [ ] Un vocal en réponse à la shade est compris ; un vocal quelconque du
      serveur n'est jamais transcrit.
- [ ] Étape 2 faite ou explicitement reportée (avec la raison).
- [ ] Tests verts.

## 8. Documentation

`docs/features/VOICE_TRANSCRIPTION.md` (usage par Shades), `docs/infra/API_GATEWAY.md`
(rôle `vision`), `docs/infra/STATS.md`, `CLAUDE.md`, `PLAN.md` §4.1 ter ;
compte rendu + tableau.

## 9. Passation

Coût réel par vocal et par image ; recommandation pour la suite.

## 10. Précisions (ajoutées par P2-02)

- **Action existante** : `transcription.transcribe`
  (`services/transcription_actions.py`, `LOW`, `guild_only=False`,
  `private_content=True`, `timeout_s=120`). Paramètre `message_id` (optionnel,
  un message **du salon courant**) ; sans lui, le message auquel le demandeur
  a répondu (`ActionContext.reply_to_id`, rempli par
  `services/shades_service.py::_Tooling.build`). `ctx.extras["message"]`
  évite un `fetch_message` quand l'objet est déjà connu.
- **Résultat** : `data = {"text" ≤ 1200 car., "language", "duration_s",
  "truncated"?}` ; `native` = `TranscriptionResult` (ou `TranscriptionError`
  en cas d'échec, raison `transcription.errors.<code>`). Le service garde les
  plafonds, le throttle et les quotas du gateway.
- **Ce qui reste pour P2-21** : la perception à la demande (lire un vocal
  sans qu'on le désigne) n'existe pas ; l'OCR (`services/ocr_service.py`)
  n'est pas encore une action (le menu *Transcribe* sur une image l'appelle
  directement). `target_message(ctx, message_id)`
  (`services/translate_actions.py`) est réutilisable pour désigner une image.

## 11. Précisions (ajoutées par P2-14)

- Une modération d'image hors automod existe déjà pour les GIFs ajoutés par un
  serveur : `services/shades_gifs.py::moderate(bot, guild_id, url)` télécharge
  (8 Mo max, pas de redirection, hôtes autorisés seulement) puis appelle
  `bot.gateway.vision.safe_search(..., call_type="shades_gif_safesearch")` et
  rend `(state, likelihoods)` (`shades/gifs.py::verdict_of` : `LIKELY` ou plus
  sur adult / racy / violence / medical = refusé ; SafeSearch indisponible =
  `pending`). Seule la première image d'un GIF animé est analysée. À réutiliser
  ou à aligner sur le budget SafeSearch de l'automod (`automod_image_service`)
  si les images arrivent dans les tours.

## 12. Précisions (ajoutées par P2-16)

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
- Un **vocal transcrit** est du contenu tiers (§8.9, type `third_party`) :
  le passer par `guardrails.screen` (ou `refusal`) avant qu'il entre dans le
  contexte ; panne d'un détecteur configuré = ne pas l'utiliser.
- Les images : `GuardRequest` ne porte que du texte ; l'adaptateur
  `azure_content_safety` sait aussi analyser des images (`image:analyze`)
  mais ce n'est pas écrit.

## 13. Précisions (ajoutées par P2-20)

- Tout ce qu'un tour stocke en `input_data` / `output_data` (`shade_turns`)
  part, à expiration, dans les archives Discord de l'équipe
  (`shades/archive.py`, si `SHADES_ARCHIVE_WEBHOOK_*` est défini) : n'y mettre
  que du **texte** (transcription, description d'image), jamais les octets
  d'un vocal ou d'une image ni une URL de pièce jointe. Une conversation de
  plus de 8 Mio compressée est supprimée sans archive.
- Les auteurs dont les mots entrent dans le prompt doivent être dans
  `participants` : c'est ce que l'index d'archives (`shade_archive_index`)
  et l'effacement utilisent.

## 14. Précisions (ajoutées par P2-21, pour reprendre l'étape 2)

- Étape 1 faite (`shades/voice.py`, compte rendu
  `docs/sessions/2026-12-11_shades-P2-21-vocaux.md`). Étape 2 non commencée :
  aucun rôle `vision` dans `gateway/llm/catalog.py::KNOWN_ROLES` ni dans
  `catalog.json`, aucune analyse d'image dans le tour.
- Point d'accroche prévu : le même que les vocaux, dans
  `services/shades_service.run_turn` (`if perceived.has_image:` → module
  paresseux), avec les mêmes garde-fous (`voice.opted_out`, `voice.screened`,
  texte étiqueté seulement, anneau mis à jour sans URL ni octets).
- Plafond : copier `voice.take_quota` avec sa propre clé
  (`shades:vision:<guild>:<jour>`) et son budget, à fixer avec Jules.
- OCR à réutiliser : `services/ocr_service.py` (Google Vision, gratuité
  mensuelle) ; modération d'image : `services/shades_gifs.py::moderate`.
