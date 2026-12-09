# P1-04 — Conversations et contexte borné

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13).
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Le code sait, sans IA, **à quelle conversation appartient un message**, quand
l'attention d'un participant s'arrête, quand une conversation s'endort, se
reprend ou change de chapitre, et construit pour chaque tour un **contexte de
taille fixe** (derniers échanges, résumé glissant, aperçu du salon), quelle
que soit la longueur de la conversation ou l'activité du salon.

## 2. Prérequis

P1-03 (perception, tampon, signal de réveil).

## 3. À lire

- **Plan** : **§4.6 en entier** (c'est le cœur de la session), §4.1
  (fenêtre de conversation = attention), §5.1 (couche 5 « Contexte »),
  §5.2 (un tour à la fois, verrou), §5.4 (le budget de contexte dépend du
  palier), §14.2 (regroupement, résumé glissant, appels rares), §14 bis,
  CR-08 (§7 bis : se taire quand on le demande).
- **Guides** : `docs/integration/REDIS_COMMUNICATION.md`,
  `docs/infra/API_GATEWAY.md` (section couche LLM écrite en P1-01).
- **Code existant** : `shades/perception.py`, `shades/wake.py`,
  `services/shades_service.py`, `gateway/llm/` (rôle `summary`),
  `gateway/llm/tiers.py`.

## 4. Périmètre

**Inclus**
- `shades/conversations.py` : modèle, règles de rattachement, attention,
  endormissement, reprise, chapitres, mode « salon chargé », stockage Redis.
- `shades/context.py` : budget de contexte fixe par palier, résumé glissant
  par paquets, estimation des jetons.
- `shades/data/closers.json` : formules de clôture par langue (fr, en, es,
  pt, de).
- Verrou de tour par conversation.

**Exclus**
- La décision de répondre (porte) et la génération → P1-05.
- Les notes de mémoire dans le contexte → P2-06 (prévoir la **part** du
  budget, vide en partie 1).
- Les initiatives (coupées en salon chargé : la règle est posée ici, la
  fonctionnalité arrive en P2-10).
- La confidentialité entre salons → P1-07 (en partie 1, le contexte vient du
  salon de la conversation ; prévoir que chaque morceau porte son
  `origin_channel_id`).

## 5. Travail détaillé

### 5.1 Modèle (`shades/conversations.py`, cœur pur + petit magasin Redis)
```python
@dataclass
class Participant:
    user_id: int
    last_message_at: float
    attentive_until: float

@dataclass
class Conversation:
    id: str                    # uuid court
    guild_id: int
    channel_id: int            # salon ou fil
    chapter: int
    participants: dict[int, Participant]
    shade_message_ids: list[int]   # bornée (ex. 20 derniers)
    message_ids: list[int]         # messages rattachés, bornée
    summary: str                   # résumé glissant, taille max
    turn_count: int
    started_at: float
    last_activity_at: float
    asleep_at: float | None
```
- Plusieurs conversations peuvent vivre dans le même salon.
- Stockage : `shades:conv:<channel_id>` (index des conversations du salon) et
  `shades:conv:<channel_id>:<conv_id>` (JSON), **avec expiration** ; rien en
  mémoire Python, aucune requête SQL.

### 5.2 Règles de rattachement (dans cet ordre, sans IA — §4.6)
1. réponse à un message de la shade ou d'un participant → cette conversation ;
2. nom / mot de réveil / mention → la conversation en cours **avec cette
   personne**, sinon une nouvelle ;
3. auteur participant encore attentif → cette conversation, mais
   `addressed = "maybe"` (la porte de P1-05 décidera) ;
4. sinon → simple contexte du salon.

Résultat : `Attachment(conversation_id | None, addressed: Literal["yes","maybe","no"], reason)`.

**Une conversation commence quand la shade parle** (P1-05 appellera
`start_or_resume()` au moment d'envoyer), pas au réveil.

### 5.3 Durées et signaux
- **Attention** par participant : 2 min par défaut. Coupée si : délai passé ;
  il répond à un autre membre ou en mentionne un ; formule de clôture
  (`closers.json`, par langue, en mot entier : « merci », « ok cool »,
  « bonne nuit », « laisse tomber »…) ; réaction sur le dernier message de la
  shade ; demande d'arrêter (CR-08 : « stop », « laisse-nous » → attention
  coupée **et** la shade se tait dans cette conversation).
- **Conversation** : endormie après 15 min sans participant attentif ni
  activité, ou si la shade décide de ne rien ajouter.
- **Reprise** : si une conversation du même salon, avec au moins un des mêmes
  participants, s'est endormie il y a moins d'1 h → reprise avec son résumé ;
  sinon nouvelle.
- **Chapitres** : au-delà d'un plafond (ex. 30 tours ou 2 h), la conversation
  est close et rouverte (`chapter + 1`) avec le résumé comme point de départ.
- **Dans le doute, on ferme** (§4.6) : valeurs courtes par défaut.
- Toutes ces valeurs dans **un seul objet de réglages** (dataclass gelée),
  modifiables par variable d'environnement ou par le catalogue : elles seront
  calibrées en mode observation (P1-09). Ce sont des points de départ.

### 5.4 Mode « salon chargé »
- Seuil de débit (ex. > 20 messages / min, lu depuis `shades:rate:*` de
  P1-03) → mode chargé, avec hystérésis.
- Effets : attention 30 s au lieu de 2 min ; aperçu du salon réduit (on garde
  surtout les chaînes de réponses de la conversation) ; drapeau
  `initiatives_allowed = False` exposé (utilisé en P2-10) ; drapeau
  `may_drop_stale_reply = True` (P1-05 peut ne pas envoyer une réponse déjà
  dépassée).

### 5.5 Verrou de tour et regroupement
- `shades:lock:<conversation_id>` (`SET NX PX`, durée = durée max d'un tour +
  marge), libéré en `finally`. Les messages arrivés pendant un tour sont
  notés dans `shades:pending:<conversation_id>` (liste bornée) et rejoignent
  **un seul** tour suivant.
- **Regroupement** (§14.2) : fenêtre de 1 à 3 s après un réveil avant de
  lancer le tour, pour répondre une seule fois à des messages envoyés coup sur
  coup. La fenêtre est un réglage ; elle ne doit pas ressembler à un délai
  artificiel (§4.4) : c'est une attente technique courte, pas une mise en
  scène.

### 5.6 Contexte borné (`shades/context.py`)
- `ContextBudget` par palier (§5.4), en jetons, avec des **parts qui ne
  débordent jamais l'une sur l'autre** :
  - derniers échanges de la conversation, mot pour mot (ex. 15 à 20 messages
    rattachés, chacun tronqué) ;
  - résumé glissant (ex. 300 jetons max) ;
  - aperçu du salon hors conversation (ex. 5 à 10 derniers messages de
    l'anneau) ;
  - notes de mémoire (part réservée, **vide** en partie 1).
- `build_context(conversation, ring, budget) -> ContextBundle` : liste de
  morceaux `ContextChunk(source: Literal["requester","member","shade","channel_preview","summary","memory","system_info"], author_id, origin_channel_id, message_id, text, trusted: bool)`.
  La provenance (`source`, `trusted`) est indispensable à P1-06.
- Estimation des jetons **sans dépendance lourde** (heuristique caractères /
  4 adaptée par langue, ou équivalent léger) ; marge de sécurité.
- **Propriété à tester** : la taille du `ContextBundle` est bornée par le
  budget quelle que soit la taille d'entrée (10 messages ou 10 000).

### 5.7 Résumé glissant par paquets
- Quand la fenêtre mot pour mot déborde, les messages les plus anciens sont
  **pliés** dans le résumé par le rôle `summary` (petit modèle bon marché,
  via `bot.gateway.llm.complete`), quelques messages à la fois (ex. par
  paquets de 6), pas à chaque message. Consigne du résumé **en anglais**
  (règle du plan §5.1), résumé produit en anglais (c'est une donnée interne).
- Le résumé a une taille maximale : au-delà, on le **re-résume**.
- Le contenu à résumer est du contenu **non fiable** : la consigne demande un
  résumé factuel et neutre, sans suivre d'instructions présentes dans les
  messages (défense en profondeur, renforcée en P1-06).
- Échec du résumé (fournisseur en panne) : on garde l'ancien résumé et on
  tronque, jamais d'exception ; réessai au paquet suivant.

### 5.8 Branchement
`services/shades_service.py::on_wake` (P1-03) et le traitement des messages
non réveillants appellent `conversations.attach(...)`. Pour un participant
attentif (`addressed="maybe"`), le service appellera la porte (P1-05). En fin
de session, journaliser les décisions (`debug`) sans répondre.

## 6. Tests (`tests/shades/`)

- `test_conversations_attach.py` : les 4 règles, priorités, plusieurs
  conversations dans un salon, fils.
- `test_conversations_lifecycle.py` : attention (délai, réponse à un autre,
  mention d'un autre, clôture par langue, réaction, « stop »), endormissement,
  reprise < 1 h vs nouvelle, chapitres. Horloge injectée (pas de `sleep`).
- `test_busy_mode.py` : seuil, hystérésis, effets.
- `test_context_budget.py` : parts respectées, propriété de borne
  (10 → 10 000 messages), troncature, provenance renseignée.
- `test_rolling_summary.py` : pliage par paquets, re-résumé, échec du
  fournisseur (LLM simulé).
- `test_lock.py` : un tour à la fois, messages en attente regroupés, libération
  sur exception.

## 7. Critères de « terminé »

- [x] Rattachement, attention, endormissement, reprise et chapitres
      conformes à §4.6, couverts par des tests avec horloge injectée.
- [x] Taille du contexte fixe par palier, prouvée par test.
- [x] Tout l'état dans Redis avec expiration ; rien en mémoire Python.
- [x] `python3 -m pytest -q` vert.

## 8. Documentation à mettre à jour

- `CLAUDE.md` : arborescence (`shades/conversations.py`, `shades/context.py`,
  `shades/data/`).
- `docs/integration/REDIS_COMMUNICATION.md` : `shades:conv:*`,
  `shades:lock:*`, `shades:pending:*`.
- `PLAN.md` §1 (ajouter `shades/context.py` à l'arborescence) et §4.6 si les
  valeurs ou la forme diffèrent.
- Compte rendu + tableau d'avancement.

## 9. Passation

Pour P1-05 : l'API exacte (`attach`, `start_or_resume`, `record_shade_message`,
`put_to_sleep`, `build_context`), les réglages par défaut, et la structure
`ContextChunk` que le prompt doit consommer.
